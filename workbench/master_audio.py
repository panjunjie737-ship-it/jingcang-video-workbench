"""Non-destructive, single-slot silence/tempo audition. Never commits a voice track.

Silence candidates are acoustic suggestions, not semantic sentence boundaries or
certified breaths. Existing Chinese/Thai text stays as one complete script row.
"""
from array import array
import hashlib
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import quote
import wave

from . import audio_timeline, framework_intake, production, service

RATE = 32000
MAX_SAMPLES = RATE * 120
MAX_CANDIDATES = 24
MAX_PREVIEWS = 48
VERSION = 'silence-audition-v2'
LOCK = threading.RLock()
WARNING = '仅检测低音量静音候选，不等于已识别语义或呼吸；先对照原声试听。预览不会修改口播、字幕、母版或批次。'


def _digest(value):
    return hashlib.sha256(service.json_text(value).encode('utf-8')).hexdigest()


def _source(identifier, product_id, slot_id):
    if not isinstance(slot_id, str) or not re.fullmatch(r'S[0-9]{3}', slot_id):
        raise service.DomainError('口播分段编号无效', 422)
    with production.LOCK:
        production.read(identifier, product_id)
        state, root, project, signature = audio_timeline.load(identifier, product_id)
        slot = next((s for s in project['slots'] if s['id'] == slot_id), None)
        if not slot:
            raise service.DomainError('口播分段不属于当前任务', 404)
        path = service.safe_path(root / slot['voice'], [root])
        count = audio_timeline.samples(path)
        if not 1 <= count <= MAX_SAMPLES:
            raise service.DomainError('单段试听仅支持 120 秒以内口播', 422)
        if service.file_hash(path) != slot['voice_sha256']:
            raise service.DomainError('原口播已变化，请刷新后再试听', 409)
        return state, slot, path, count, signature


def _directory(identifier, signature, slot_id):
    root = production.folder(identifier)
    # Resolve each output beneath the production folder, including symlinks.
    # Short directory keys avoid Windows MAX_PATH; full identities are always
    # verified in manifests and remain in the API response.
    return service.safe_path(root / 'audio-previews' / signature[:16] / slot_id, [root])


def _url(identifier, product_id, slot_id, preview_id):
    return ('/api/browser/production/' + identifier + '/master/audio/' + slot_id +
            '/previews/' + preview_id + '/audio.wav?product_id=' + quote(product_id, safe=''))


def _pcm(path):
    with wave.open(str(path), 'rb') as stream:
        return stream.readframes(stream.getnframes())


def _write_wav(path, pcm):
    with wave.open(str(path), 'wb') as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(RATE)
        stream.writeframes(pcm)


def _peaks(pcm, bins=192):
    values = array('h', pcm)
    if sys.byteorder != 'little':
        values.byteswap()
    size = len(values)
    bins = min(bins, size)
    return [round(max(abs(n) for n in values[i * size // bins:(i + 1) * size // bins]) / 32768, 6)
            for i in range(bins)]


def _run(arguments, timeout=30):
    try:
        result = subprocess.run([str(framework_intake.FFMPEG), '-nostdin', *map(str, arguments)],
                                capture_output=True, timeout=timeout,
                                creationflags=0x08000000 if sys.platform == 'win32' else 0)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise service.DomainError('口播试听处理未完成；请检查本机 FFmpeg 后重试', 503) from error
    if result.returncode:
        raise service.DomainError('口播试听处理失败；原音轨保持不变', 422)
    return result.stderr.decode('utf-8', errors='replace')


def _candidate(signature, slot_id, start_sample, end_sample, count):
    # Keep 120 ms adjoining speech at file edges; internal pauses retain
    # 150 ms at each edge (300 ms total). These are conservative acoustic
    # safeguards, not a claim that word or breath boundaries were recognized.
    leading, trailing = start_sample == 0, end_sample == count
    if leading and trailing:
        cut_start, cut_end, edge = 3840, end_sample - 3840, 'whole_silence'
    elif leading:
        cut_start, cut_end, edge = 0, end_sample - 3840, 'leading'
    elif trailing:
        cut_start, cut_end, edge = start_sample + 3840, count, 'trailing'
    else:
        cut_start, cut_end, edge = start_sample + 4800, end_sample - 4800, 'internal'
    return {'id': _digest([VERSION, signature, slot_id, start_sample, end_sample])[:24],
            'start_sample': start_sample, 'end_sample': end_sample,
            'cut_start_sample': cut_start, 'cut_end_sample': cut_end,
            'start': start_sample / RATE, 'end': end_sample / RATE,
            'cut_start': cut_start / RATE, 'cut_end': cut_end / RATE,
            'removable_seconds': (cut_end - cut_start) / RATE,
            'kind': 'low_volume_silence', 'edge': edge, 'reviewed': False}


def _detect(path, count, signature, slot_id):
    log = _run(['-hide_banner', '-i', path, '-af', 'silencedetect=noise=-45dB:d=0.25', '-f', 'null', '-'])
    intervals, opened = [], None
    for kind, raw in re.findall(r'silence_(start|end):\s*([0-9]+(?:\.[0-9]+)?)', log):
        value = min(count, max(0, round(float(raw) * RATE)))
        if kind == 'start':
            opened = value
        elif opened is not None:
            if value - opened >= round(.25 * RATE):
                intervals.append((opened, value))
            opened = None
    if opened is not None and count - opened >= round(.25 * RATE):
        intervals.append((opened, count))
    # Detect at most 24 to bound processing time. Selection is always explicit.
    candidates = [_candidate(signature, slot_id, start, end, count) for start, end in intervals]
    # Some 250–300 ms internal pauses are detected but have nothing safely
    # removable after padding. Do not offer zero/negative or tiny cuts.
    candidates = [c for c in candidates if c['cut_end_sample'] - c['cut_start_sample'] >= 1280]
    return candidates[:MAX_CANDIDATES], len(candidates) > MAX_CANDIDATES


def _analysis(identifier, product_id, slot_id, signature, path, count):
    target = _directory(identifier, signature, slot_id) / 'analysis.json'
    binding = {'version': VERSION, 'production_id': identifier, 'product_id': product_id,
               'slot_id': slot_id, 'source_signature': signature, 'source_sha256': service.file_hash(path),
               'source_samples': count}
    try:
        if target.stat().st_size > 131072:
            raise ValueError('size')
        stored = json.loads(target.read_text(encoding='utf-8'))
        candidates = stored['candidates']
        if any(stored[k] != v for k, v in binding.items()) or not isinstance(candidates, list) or len(candidates) > MAX_CANDIDATES:
            raise ValueError('binding')
        cursor = 0
        for c in candidates:
            start, end = c['start_sample'], c['end_sample']
            if type(start) is not int or type(end) is not int or not cursor <= start < end <= count or end - start < round(.25 * RATE):
                raise ValueError('range')
            if c != _candidate(signature, slot_id, start, end, count) or c['cut_end_sample'] - c['cut_start_sample'] < 1280:
                raise ValueError('candidate')
            cursor = end
        return stored
    except (OSError, ValueError, TypeError, KeyError):
        candidates, limited = _detect(path, count, signature, slot_id)
        result = binding | {'candidates': candidates, 'detection_limited': limited}
        service.atomic_json(target, result)
        return result


def get(identifier, product_id, slot_id):
    """Cache a bounded acoustic analysis. It does not modify production state."""
    with LOCK:
        _, slot, path, count, signature = _source(identifier, product_id, slot_id)
        analysis = _analysis(identifier, product_id, slot_id, signature, path, count)
        return {'schema': 1, 'production_id': identifier, 'product_id': product_id, 'slot_id': slot_id,
                'source_signature': signature, 'source_duration': count / RATE, 'source_samples': count,
                'sample_rate': RATE, 'source_url': _url(identifier, product_id, slot_id, 'source'),
                'speaker': slot.get('speaker', ''), 'zh': slot['zh'], 'th': slot['th'],
                'text_scope': 'whole_script_row', 'semantic_segments': [],
                'waveform': _peaks(_pcm(path)), 'candidates': analysis['candidates'],
                'detection_limited': analysis['detection_limited'], 'warning': WARNING,
                'speed_min': .8, 'speed_max': 1.25, 'default_speed': 1,
                'preview_only': True, 'committed': False}


def _validate_body(body, max_speed=1.25):
    if not isinstance(body, dict) or set(body) - {'source_signature', 'candidate_ids', 'speed'}:
        raise service.DomainError('试听请求格式不正确', 422)
    signature, selected, speed = body.get('source_signature'), body.get('candidate_ids', []), body.get('speed', 1)
    if not isinstance(signature, str) or not re.fullmatch(r'[a-f0-9]{64}', signature):
        raise service.DomainError('请刷新当前口播版本后试听', 422)
    if (not isinstance(selected, list) or len(selected) > MAX_CANDIDATES or
            any(not isinstance(c, str) or not re.fullmatch(r'[a-f0-9]{24}', c) for c in selected) or
            len(selected) != len(set(selected))):
        raise service.DomainError('静音候选编号不正确或重复', 422)
    if isinstance(speed, bool) or not isinstance(speed, (int, float)) or not math.isfinite(speed) or not .8 <= speed <= max_speed:
        raise service.DomainError(f'实际试听语速需在 0.8 至 {max_speed:g} 倍之间', 422)
    return signature, selected, round(float(speed), 6)


def _kept_ranges(count, candidates):
    kept, cursor = [], 0
    for c in sorted(candidates, key=lambda c: c['cut_start_sample']):
        start, end = c['cut_start_sample'], c['cut_end_sample']
        if start > cursor:
            kept.append((cursor, start))
        cursor = end
    if cursor < count:
        kept.append((cursor, count))
    if sum(end - start for start, end in kept) < RATE // 10:
        raise service.DomainError('保留口播太短，请减少气口处理范围', 422)
    return kept


def _render(path, output, spans, speed, work):
    pcm = _pcm(path)
    pieces, mapping, cursor = [], [], 0
    deadline = time.monotonic() + 60
    for i, (start, end) in enumerate(spans):
        piece = pcm[start * 2:end * 2]
        if speed != 1:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise service.DomainError('单段试听处理超时，请减少气口选择后重试', 503)
            raw, converted = work / f'part-{i:02d}.wav', work / f'tempo-{i:02d}.wav'
            _write_wav(raw, piece)
            _run(['-v', 'error', '-y', '-i', raw, '-af', f'atempo={speed}',
                  '-ac', '1', '-ar', str(RATE), '-c:a', 'pcm_s16le', converted], timeout=min(30, remaining))
            # At tempo changes, measure each region's true output sample count.
            audio_timeline.samples(converted)
            piece = _pcm(converted)
        produced = len(piece) // 2
        if produced <= 0:
            raise service.DomainError('处理后片段为空，请减少气口处理或恢复原速', 422)
        mapping.append({'source_start_sample': start, 'source_end_sample': end,
                        'preview_start_sample': cursor, 'preview_end_sample': cursor + produced,
                        'source_start': start / RATE, 'source_end': end / RATE,
                        'preview_start': cursor / RATE, 'preview_end': (cursor + produced) / RATE})
        pieces.append(piece)
        cursor += produced
    _write_wav(output, b''.join(pieces))
    return mapping, cursor


def _manifest(directory):
    try:
        target = service.safe_path(directory / 'preview.json', [directory])
        if target.stat().st_size > 131072:
            raise ValueError('size')
        value = json.loads(target.read_text(encoding='utf-8'))
        audio = service.safe_path(directory / 'audio.wav', [directory])
        if (type(value['total_samples']) is not int or not 0 < value['total_samples'] <= MAX_SAMPLES * 2 or
                audio_timeline.samples(audio) != value['total_samples'] or service.file_hash(audio) != value['audio_sha256']):
            raise ValueError('file')
        return value
    except (OSError, ValueError, TypeError, KeyError, service.DomainError) as error:
        raise service.DomainError('试听文件缺失或变化，请重新生成单段试听', 409) from error


def preview(identifier, product_id, slot_id, body, *, max_speed=1.25):
    # Only the reviewed alignment flow opts into the higher audition limit.
    if max_speed not in (1.25, 1.5):
        raise service.DomainError("试听语速上限无效", 422)
    signature, selected, speed = _validate_body(body, max_speed)
    with LOCK:
        _, slot, source, count, current = _source(identifier, product_id, slot_id)
        if signature != current:
            raise service.DomainError('口播版本已变化，请刷新后重新选择气口', 409)
        analysis = _analysis(identifier, product_id, slot_id, current, source, count)
        available = {c['id']: c for c in analysis['candidates']}
        if any(key not in available for key in selected):
            raise service.DomainError('静音候选已过期或不属于本段，请刷新后选择', 409)
        candidates = sorted((available[key] for key in selected), key=lambda c: c['start_sample'])
        options = {'candidate_ids': [c['id'] for c in candidates], 'speed': speed}
        preview_id = _digest([VERSION, identifier, product_id, slot_id, current, options])
        root = _directory(identifier, current, slot_id)
        directory = service.safe_path(root / preview_id[:24], [production.folder(identifier)])
        if (directory / 'preview.json').is_file():
            try:
                cached = _manifest(directory)
                if cached['preview_id'] == preview_id and cached['source_signature'] == current and cached['options'] == options:
                    return cached | {'cache_hit': True}
            except (service.DomainError, KeyError):
                pass
        completed = sum(1 for p in root.iterdir() if re.fullmatch(r'[a-f0-9]{24}', p.name)
                        and p.is_dir() and (p / 'preview.json').is_file())
        if not (directory / 'preview.json').is_file() and completed >= MAX_PREVIEWS:
            raise service.DomainError('本段已保留 48 个试听版本，请清理本段试听缓存后再生成；原声仍可播放', 429)
        try:
            if shutil.disk_usage(root).free < max(64 * 1024 * 1024, count * 12):
                raise service.DomainError('本机磁盘空间不足，暂不能生成试听；原音轨保持不变', 507)
        except OSError as error:
            raise service.DomainError('暂时无法检查试听缓存磁盘，请稍后重试', 503) from error
        directory.mkdir(parents=True, exist_ok=True)
        spans = _kept_ranges(count, candidates)
        # TemporaryDirectory cleans only a freshly created directory inside this
        # verified production preview cache. Original/bundle files are never targets.
        with tempfile.TemporaryDirectory(prefix='work-', dir=directory) as temporary:
            work = service.safe_path(temporary, [directory])
            generated = work / 'audio.wav'
            if speed == 1 and not candidates:
                shutil.copyfile(source, generated)
                mapping = [{'source_start_sample': 0, 'source_end_sample': count,
                            'preview_start_sample': 0, 'preview_end_sample': count,
                            'source_start': 0, 'source_end': count / RATE,
                            'preview_start': 0, 'preview_end': count / RATE}]
                total = count
            else:
                mapping, total = _render(source, generated, spans, speed, work)
            if audio_timeline.samples(generated) != total:
                raise service.DomainError('试听音频时轴校验失败；原音轨保持不变', 409)
            if _source(identifier, product_id, slot_id)[4] != current:
                raise service.DomainError('处理期间口播版本已变化，本次试听未应用', 409)
            value = {'schema': 1, 'production_id': identifier, 'product_id': product_id, 'slot_id': slot_id,
                     'preview_id': preview_id, 'preview_url': _url(identifier, product_id, slot_id, preview_id),
                     'source_url': _url(identifier, product_id, slot_id, 'source'),
                     'source_signature': current, 'source_sha256': analysis['source_sha256'],
                     'source_duration': count / RATE, 'source_samples': count, 'total_samples': total,
                     'duration': total / RATE, 'duration_delta': total / RATE - count / RATE,
                     'removed_samples': sum(c['cut_end_sample'] - c['cut_start_sample'] for c in candidates),
                     'sample_rate': RATE, 'speaker': slot.get('speaker', ''), 'zh': slot['zh'], 'th': slot['th'],
                     'text_scope': 'whole_script_row', 'semantic_segments': [], 'options': options,
                     'edit_map': mapping, 'removed_intervals': candidates,
                     'mapping_scope': 'retained_audio_regions_not_word_alignment',
                     'waveform': _peaks(_pcm(generated)), 'audio_sha256': service.file_hash(generated),
                     'warning': WARNING, 'pitch_preserved': True, 'preview_only': True,
                     'committed': False, 'cache_hit': False}
            destination = service.safe_path(directory / 'audio.wav', [production.folder(identifier)])
            generated.replace(destination)
            service.atomic_json(directory / 'preview.json', value)
        return value


def artifact(identifier, product_id, slot_id, preview_id, name='audio.wav'):
    if name != 'audio.wav' or (preview_id != 'source' and
            (not isinstance(preview_id, str) or not re.fullmatch(r'[a-f0-9]{64}', preview_id))):
        raise service.DomainError('试听文件名称无效', 404)
    with LOCK:
        _, _, source, _, signature = _source(identifier, product_id, slot_id)
        if preview_id == 'source':
            return source
        directory = service.safe_path(_directory(identifier, signature, slot_id) / preview_id[:24],
                                      [production.folder(identifier)])
        value = _manifest(directory)
        if any(value.get(key) != expected for key, expected in
               [('production_id', identifier), ('product_id', product_id), ('slot_id', slot_id),
                ('source_signature', signature), ('preview_id', preview_id)]):
            raise service.DomainError('试听已过期或不属于当前制作任务', 409)
        return service.safe_path(directory / 'audio.wav', [production.folder(identifier)])
