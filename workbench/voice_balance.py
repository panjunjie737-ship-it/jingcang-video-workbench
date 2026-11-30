"""Versioned, opt-in narration leveling; original PCM and timing stay intact."""
import copy
import hashlib
import json
import math
import os
import re
import subprocess
import tempfile
import wave
from pathlib import Path

from . import service

RATE = 32000
VERSION = 'per-slot-loudnorm-v1'
PARAMETERS = {'I': -18, 'TP': -1.5, 'LRA': 11}
MANIFEST = 'voice-balance-manifest.json'
RESULT = 'voice-balance-result.json'
OUTPUT = 'voice-balanced.wav'


def validate(value):
    if (not isinstance(value, dict) or set(value) - {'enabled', 'method'} or
            type(value.get('enabled')) is not bool or value.get('method', VERSION) != VERSION):
        raise service.DomainError('分段音量均衡开关或算法版本无效', 422)
    return {'enabled': value['enabled'], 'method': VERSION}


def enabled(value):
    return isinstance(value, dict) and value.get('enabled') is True


def segments(slots, total):
    if type(total) is not int or not 0 < total <= RATE * 600 or not isinstance(slots, list) or not 1 <= len(slots) <= 200:
        raise service.DomainError('分段音量均衡缺少真实口播时轴', 409)
    result, previous, seen = [], 0, set()
    for row in slots:
        if not isinstance(row, dict):
            raise service.DomainError('分段音量均衡口播段无效', 409)
        key = row.get('id', row.get('slot_id'))
        if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', key) or key in seen:
            raise service.DomainError('分段音量均衡口播编号缺失或重复', 409)
        bounds = []
        for edge in ('start', 'end'):
            n = row.get(edge + '_sample')
            if n is None:
                seconds = row.get(edge)
                if type(seconds) not in (int, float) or not math.isfinite(seconds):
                    raise service.DomainError('分段音量均衡采样边界无效', 409)
                n = round(seconds * RATE)
                if abs(n / RATE - seconds) > 1e-7:
                    raise service.DomainError('分段音量均衡边界不在真实采样点', 409)
            if type(n) is not int:
                raise service.DomainError('分段音量均衡采样边界无效', 409)
            bounds.append(n)
        a, b = bounds
        if not previous <= a < b <= total:
            raise service.DomainError('分段音量均衡段落重叠、倒序或越界', 409)
        result.append({'slot_id': key, 'start_sample': a, 'end_sample': b})
        previous = b
        seen.add(key)
    return result


def _pcm(path):
    try:
        with wave.open(str(path), 'rb') as stream:
            if (stream.getframerate(), stream.getnchannels(), stream.getsampwidth()) != (RATE, 1, 2):
                raise ValueError('format')
            count = stream.getnframes()
            data = stream.readframes(count)
            if not 0 < count <= RATE * 600 or len(data) != count * 2:
                raise ValueError('samples')
            return data
    except (OSError, EOFError, ValueError, wave.Error) as error:
        raise service.DomainError('均衡口播文件不存在、损坏或采样格式不正确', 409) from error


def _write(path, pcm):
    with wave.open(str(path), 'wb') as stream:
        stream.setparams((1, 2, RATE, 0, 'NONE', 'not compressed'))
        stream.writeframes(pcm)


def source_hash(path, total):
    if len(_pcm(path)) != total * 2:
        raise service.DomainError('均衡口播与母版采样长度不一致', 409)
    try:
        return service.file_hash(path)
    except OSError as error:
        raise service.DomainError('均衡口播源当前不可读取', 409) from error


def _hash(value):
    return hashlib.sha256(service.json_text(value).encode('utf-8')).hexdigest()


def _run(args):
    try:
        return subprocess.run([str(x) for x in args], check=True, capture_output=True, timeout=180,
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except (OSError, subprocess.SubprocessError) as error:
        raise service.DomainError('本地分段音量均衡未完成；原口播保留，请检查音频后重试', 422) from error


def _stats(output):
    try:
        text = output.stderr.decode('utf-8', errors='replace')
        matches = re.findall(r'\{\s*"input_i".*?\}', text, re.S)
        value = json.loads(matches[-1])
        numbers = {key: float(value[key]) for key in ('input_i', 'input_tp', 'input_lra', 'input_thresh', 'target_offset')}
        if (not all(math.isfinite(n) for n in numbers.values()) or
                not -100 <= numbers['input_i'] <= 5 or not -100 <= numbers['input_tp'] <= 5 or
                not 0 <= numbers['input_lra'] <= 100 or not -120 <= numbers['input_thresh'] <= 5 or
                not -100 <= numbers['target_offset'] <= 100):
            raise ValueError('measurement')
        return numbers | {'normalization_type': value.get('normalization_type')}
    except (AttributeError, IndexError, KeyError, TypeError, ValueError) as error:
        raise service.DomainError('口播段响度测量无效或没有可测语音，不能补零或略过此段', 422) from error


def _measure(path, ffmpeg):
    return _stats(_run([ffmpeg, '-hide_banner', '-nostdin', '-i', path, '-af',
                       'loudnorm=I=-18:TP=-1.5:LRA=11:print_format=json', '-f', 'null', '-']))


def _intent(config):
    return {key: copy.deepcopy(config.get(key)) for key in
            ('voice_balance', 'voice_balance_source_sha256', 'voice_balance_segments', 'binding')}


def freeze(root, config, slots, ffmpeg):
    """Freeze authoritative ranges, then prepare a hash-checked derived file."""
    setting = validate(config['voice_balance'])
    if not setting['enabled']:
        return {}, {}
    root = Path(root)
    for name in (MANIFEST, RESULT, OUTPUT):
        service.safe_path(root / name, [root])
    total = config.get('binding', {}).get('total_samples')
    ranges = segments(slots, total)
    if ranges != config.get('voice_balance_segments'):
        raise service.DomainError('均衡口播时轴与保存的母版不一致', 409)
    source = service.safe_path(root / 'voiceover.wav', [root])
    data = _pcm(source)
    expected = config.get('voice_balance_source_sha256')
    if not isinstance(expected, str) or not re.fullmatch(r'[a-f0-9]{64}', expected) or service.file_hash(source) != expected:
        raise service.DomainError('均衡口播来源已变化，请重新保存设置', 409)
    if len(data) != total * 2:
        raise service.DomainError('均衡口播与母版采样长度不一致', 409)
    entries = [row | {'pcm_sha256': hashlib.sha256(data[row['start_sample']*2:row['end_sample']*2]).hexdigest()} for row in ranges]
    manifest = {'version': VERSION, 'parameters': PARAMETERS, 'intent_hash': _hash(_intent(config)),
                'source_sha256': expected, 'total_samples': total, 'segments': entries}
    service.atomic_json(root / MANIFEST, manifest)
    fields = {'voice_balance_manifest': manifest, 'voice_balance_manifest_sha256': service.file_hash(root / MANIFEST)}
    prepare(root, config | fields, total, ffmpeg)
    return fields, {name: service.file_hash(root / name) for name in (MANIFEST, RESULT, OUTPUT)}


def prepare(root, frozen, total, ffmpeg):
    """Return original or cached balanced input; never mutate narration sources."""
    root = Path(root)
    for name in (MANIFEST, RESULT, OUTPUT):
        service.safe_path(root / name, [root])
    source = service.safe_path(root / 'voiceover.wav', [root])
    if 'voice_balance' not in frozen or frozen['voice_balance'] is None:
        return source
    setting = validate(frozen['voice_balance'])
    if not setting['enabled']:
        return source
    data = _pcm(source)
    manifest = frozen.get('voice_balance_manifest')
    try:
        if (not isinstance(manifest, dict) or manifest.get('version') != VERSION or manifest.get('parameters') != PARAMETERS or
                manifest.get('intent_hash') != _hash(_intent(frozen)) or manifest.get('total_samples') != total or
                len(data) != total * 2 or manifest.get('source_sha256') != service.file_hash(source) or
                service.file_hash(root / MANIFEST) != frozen.get('voice_balance_manifest_sha256') or
                json.loads((root / MANIFEST).read_text(encoding='utf-8')) != manifest):
            raise ValueError('manifest')
        ranges = segments(manifest['segments'], total)
        if ranges != frozen.get('voice_balance_segments'):
            raise ValueError('ranges')
        for row in manifest['segments']:
            if hashlib.sha256(data[row['start_sample']*2:row['end_sample']*2]).hexdigest() != row['pcm_sha256']:
                raise ValueError('pcm')
    except (OSError, KeyError, TypeError, ValueError) as error:
        raise service.DomainError('冻结的均衡参数、段落或原口播已变化，不能使用旧结果', 409) from error
    binding = _hash(manifest)
    output, record_path = root / OUTPUT, root / RESULT
    if output.exists() and record_path.exists():
        try:
            record = json.loads(record_path.read_text(encoding='utf-8'))
            if (record.get('binding') == binding and record.get('sha256') == service.file_hash(output) and
                    record.get('total_samples') == total and len(_pcm(output)) == total * 2):
                return output
        except (OSError, ValueError, service.DomainError):
            pass  # A broken derived cache can be rebuilt only from validated sources.
    # The temporary directory is rooted in this versioned export; failures leave
    # no ready result. No segment ever uses apad/atrim to disguise missing speech.
    with tempfile.TemporaryDirectory(prefix='.voice-balance-', dir=root) as temp:
        stage = Path(temp)
        joined, reports = bytearray(data), []
        for index, row in enumerate(manifest['segments']):
            a, b = row['start_sample'], row['end_sample']
            clip, normalized = stage / f'{index:03}-source.wav', stage / f'{index:03}-balanced.wav'
            _write(clip, data[a*2:b*2])
            first = _measure(clip, ffmpeg)
            chain = ('loudnorm=I=-18:TP=-1.5:LRA=11:'
                     f'measured_I={first["input_i"]}:measured_TP={first["input_tp"]}:'
                     f'measured_LRA={first["input_lra"]}:measured_thresh={first["input_thresh"]}:'
                     f'offset={first["target_offset"]}:linear=true:print_format=json,aresample={RATE}')
            second = _stats(_run([ffmpeg, '-hide_banner', '-nostdin', '-y', '-i', clip, '-af', chain,
                                  '-c:a', 'pcm_s16le', '-ar', RATE, '-ac', 1, normalized]))
            processed = _pcm(normalized)
            if len(processed) != (b-a)*2:
                raise service.DomainError('均衡改变了口播段采样长度，已停止；不会补静音或截掉语音', 422)
            measured = _measure(normalized, ffmpeg)
            joined[a*2:b*2] = processed
            reports.append(row | {'samples': b-a, 'output_pcm_sha256': hashlib.sha256(processed).hexdigest(),
                                  'first_pass': first, 'second_pass': second, 'measured_output': measured})
        staged = stage / OUTPUT
        _write(staged, joined)
        if len(_pcm(staged)) != total*2 or service.file_hash(source) != manifest['source_sha256']:
            raise service.DomainError('均衡过程中原口播变化或采样不完整，未保存结果', 409)
        report = {'version': VERSION, 'parameters': PARAMETERS, 'binding': binding,
                  'source_sha256': manifest['source_sha256'], 'total_samples': total,
                  'sha256': service.file_hash(staged), 'segments': reports,
                  'non_voice_samples_preserved': total-sum(s['end_sample']-s['start_sample'] for s in ranges)}
        os.replace(staged, output)
        service.atomic_json(record_path, report)
    return output
