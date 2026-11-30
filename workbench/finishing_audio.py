"""Local, sample-exact multi-bed music and explicitly accepted light sound cues.

This module never generates speech or changes source narration. Built-in cues are
transparent synthesized tones, not sounds purporting to prove a cleaning effect.
"""
import copy
import hashlib
import json
import math
import re
import shutil
import threading
import uuid
import wave
from pathlib import Path
from urllib.parse import quote

from . import production, service, voice_balance, finishing_timing

RATE = 32000
VERSION = 'local-finishing-audio-v1'
_LOCK = threading.RLock()
EFFECTS = {
    'transition_soft': {'name': '轻转场', 'duration': .22,
        'expression': '0.20*exp(-14*t)*sin(2*PI*(620*t-450*t*t))'},
    'notice_soft': {'name': '轻提示', 'duration': .30,
        'expression': '0.18*exp(-10*t)*sin(2*PI*880*t)'},
    'complete_soft': {'name': '轻完成提示', 'duration': .45,
        'expression': '0.14*exp(-7*t)*(sin(2*PI*660*t)+0.45*sin(2*PI*880*t))'},
}
BGM_DEFAULTS = {'enabled': True, 'source_start': 0, 'gain_db': -12,
                'ducking': True, 'fade_in': .3, 'fade_out': .5}
BGM_FIELDS = {'id', 'enabled', 'asset_id', 'start', 'end', 'source_start',
              'gain_db', 'ducking', 'fade_in', 'fade_out', 'source_sha256', 'timing_binding'}
EFFECT_FIELDS = {'id', 'enabled', 'asset_id', 'start', 'gain_db', 'source_sha256'}


def _finishing():
    # The parent owns persistence/catalog and delegates its new audio operations.
    from . import finishing
    return finishing


def _hash(value):
    return hashlib.sha256(service.json_text(value).encode('utf-8')).hexdigest()


def _finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def _id(value):
    return isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,40}', value)


def _sha(value):
    return isinstance(value, str) and re.fullmatch(r'[a-f0-9]{64}', value)


def _wav_samples(path):
    try:
        with wave.open(str(path), 'rb') as stream:
            if (stream.getnchannels(), stream.getsampwidth(), stream.getframerate()) != (1, 2, RATE):
                raise ValueError('format')
            count = stream.getnframes()
            if count <= 0 or len(stream.readframes(count)) != count * 2:
                raise ValueError('length')
            return count
    except (OSError, ValueError, EOFError, wave.Error) as error:
        raise service.DomainError('音频源格式或采样长度不完整', 409) from error


def _effect(asset_id):
    if not isinstance(asset_id, str) or asset_id not in EFFECTS:
        raise service.DomainError('仅支持列表中的本地提示音', 422)
    with _LOCK:
        root = service.settings()['data'] / 'finishing-effects' / VERSION
        target = root / (asset_id + '.wav')
        manifest = root / (asset_id + '.json')
        definition = EFFECTS[asset_id]
        expected_samples = round(definition['duration'] * RATE)
        if target.exists() or manifest.exists():
            try:
                metadata = json.loads(manifest.read_text(encoding='utf-8'))
                if (metadata['version'] != VERSION or metadata['asset_id'] != asset_id or
                        metadata['definition'] != definition or metadata['sha256'] != service.file_hash(target) or
                        _wav_samples(target) != expected_samples):
                    raise ValueError('integrity')
            except (OSError, ValueError, KeyError, TypeError) as error:
                raise service.DomainError('本地提示音文件变化，请先修复，不能静默替换已保存声音', 409) from error
            return target
        root.mkdir(parents=True, exist_ok=True)
        temporary = root / (asset_id + '-' + uuid.uuid4().hex + '.wav')
        f = _finishing()
        f._execute([f._ffmpeg(), '-hide_banner', '-loglevel', 'error', '-nostdin', '-y',
            '-f', 'lavfi', '-i', f'aevalsrc={definition["expression"]}:s={RATE}:d={definition["duration"]}',
            '-af', f'afade=t=in:d=0.008,afade=t=out:st={definition["duration"]-.06}:d=0.06,atrim=end_sample={expected_samples}',
            '-c:a', 'pcm_s16le', '-ar', str(RATE), '-ac', '1', temporary])
        if _wav_samples(temporary) != expected_samples:
            raise service.DomainError('提示音合成采样数不一致', 409)
        temporary.replace(target)
        service.atomic_json(manifest, {'version': VERSION, 'asset_id': asset_id,
            'definition': definition, 'sha256': service.file_hash(target), 'samples': expected_samples,
            'origin': 'local deterministic mathematical tone; no downloaded audio'})
        return target


def effect_audio(identifier, product_id, asset_id):
    production.read(identifier, product_id)
    return _effect(asset_id)


def catalog(identifier, product_id):
    production.read(identifier, product_id)
    items = []
    for key, value in EFFECTS.items():
        path = _effect(key)
        items.append({'id': key, 'name': value['name'], 'duration': value['duration'],
            'sha256': service.file_hash(path),
            'url': f'/api/browser/production/{quote(identifier)}/finishing/effects/{key}/audio?product_id={quote(product_id)}'})
    return {'items': items, 'warnings': ['这些是本地合成的轻提示音，不是清洁动作原声；建议默认不采用。']}


def suggestions(identifier, product_id, master=None):
    state = production.read(identifier, product_id)
    if master is None:
        master = _finishing()._master(identifier, product_id)[0]
    if master.get('production_id') != identifier or master.get('product_id') != product_id:
        raise service.DomainError('母版不属于当前产品', 409)
    slots = {row['id']: row for row in master.get('slots', [])}
    indexed = {row['id']: row for row in master.get('timeline', []) if row.get('kind') == 'voice'}
    groups = {key for group in master.get('master_structure', {}).get('picture_groups', [])
              for key in group.get('slot_ids', [])}
    result, used = [], set()
    roles = [('transition_soft', ('产品介绍', '产品引入'), '进入产品介绍，可用一次轻转场。'),
             ('notice_soft', ('优惠', '促单', '价格'), '进入优惠信息，可用一次轻提示。'),
             ('complete_soft', ('结尾', '美好', '效果证明'), '展示完成结果，可试听一次轻完成提示。')]
    for index, script in enumerate(state.get('document', {}).get('segments', []), 1):
        key = f'S{index:03}'
        row, timing = slots.get(key, {}), indexed.get(key)
        # Locked drama and unclassified fragments never receive speculative cues.
        if (not timing or key in groups or row.get('mode') == 'locked' or
                row.get('master_group_id') or row.get('picture_group_id')):
            continue
        category = str(script.get('role', ''))
        if any(word in category for word in ('剧情', '对白', '对话')):
            continue
        start = timing.get('start_sample', 0) / RATE
        end = timing.get('end_sample', 0) / RATE
        for asset_id, words, reason in roles:
            if asset_id not in used and any(word in category for word in words) and end-start >= EFFECTS[asset_id]['duration']:
                result.append({'id': 'E-' + key, 'slot_id': key, 'asset_id': asset_id,
                    'start': start, 'gain_db': -18, 'enabled': False, 'reason': reason,
                    'basis': '已保存段落类别；未进行新的视觉或语音判断'})
                used.add(asset_id)
                break
    return result[:3]


def _source(kind, item):
    return _finishing()._music(item['asset_id']) if kind == 'bgm' else _effect(item['asset_id'])


def _verify_source(kind, item, verify, require_hash=False):
    expected = item.get('source_sha256')
    if expected is not None and not _sha(expected):
        raise service.DomainError('声音来源校验值无效', 422)
    if require_hash and not expected:
        raise service.DomainError('声音来源缺少保存时的校验值，请重新保存', 409)
    if verify:
        source = _source(kind, item)
        actual = service.file_hash(source)
        if expected and expected != actual:
            raise service.DomainError('声音源文件已变化，请重新选择并试听后保存', 409)
        item['source_sha256'] = actual
        if kind == 'bgm':
            count = round(item['end'] * RATE) - round(item['start'] * RATE)
            if round(item['source_start'] * RATE) + count > round(_finishing()._duration(source) * RATE):
                raise service.DomainError('配乐源片段不足，不能自动循环或补静音', 422)
    return item


def validate(legacy_bgm, bgm_segments, effects, slots, duration, verify_sources=True):
    """None keeps legacy music; an explicit empty list disables all music beds."""
    if not _finite(duration) or not 0 < duration <= 600:
        raise service.DomainError('母版时长无效', 422)
    total = round(duration * RATE)
    if bgm_segments is not None and (not isinstance(bgm_segments, list) or len(bgm_segments) > 24):
        raise service.DomainError('分段配乐最多24段', 422)
    if effects is None:
        effects = []
    if not isinstance(effects, list) or len(effects) > 24:
        raise service.DomainError('提示音最多24个，请保持克制', 422)
    music, cues, seen = [], [], set()
    music_input = bgm_segments or []
    if bgm_segments is None and isinstance(legacy_bgm, dict) and legacy_bgm.get('enabled'):
        music_input = [dict(legacy_bgm, id='legacy-bgm')]
    for source in music_input:
        if not isinstance(source, dict) or set(source) - BGM_FIELDS:
            raise service.DomainError('分段配乐字段无效', 422)
        item = BGM_DEFAULTS | copy.deepcopy(source)
        if 'timing_binding' in item:
            finishing_timing.shape(item['timing_binding'])
        if not _id(item.get('id')) or item['id'] in seen:
            raise service.DomainError('配乐分段编号无效或重复', 422)
        seen.add(item['id'])
        if type(item['enabled']) is not bool or type(item['ducking']) is not bool:
            raise service.DomainError('配乐开关格式无效', 422)
        if not isinstance(item.get('asset_id'), str) or (item['asset_id'] and not re.fullmatch('[a-f0-9]{32}', item['asset_id'])):
            raise service.DomainError('配乐编号无效', 422)
        if any(not _finite(item.get(k)) for k in ('start', 'end', 'source_start', 'gain_db', 'fade_in', 'fade_out')):
            raise service.DomainError('配乐参数必须为有限数值', 422)
        if (not -36 <= item['gain_db'] <= 0 or min(item['start'], item['end'], item['source_start']) < 0 or
                not 0 <= item['fade_in'] <= 5 or not 0 <= item['fade_out'] <= 5):
            raise service.DomainError('配乐区间、音量或淡入淡出无效', 422)
        if item['enabled']:
            a, b = round(item['start'] * RATE), round(item['end'] * RATE)
            if not item['asset_id'] or not 0 <= a < b <= total:
                raise service.DomainError('配乐区间超出母版或不足一个采样', 422)
            item.update(start=a / RATE, end=b / RATE, source_start=round(item['source_start'] * RATE) / RATE)
            if item['fade_in'] + item['fade_out'] > item['end'] - item['start'] + 1e-7:
                raise service.DomainError('淡入淡出不能超过配乐区间', 422)
            _verify_source('bgm', item, verify_sources)
        music.append(item)
    active = sorted((r for r in music if r['enabled']), key=lambda r: r['start'])
    if any(a['end'] > b['start'] for a, b in zip(active, active[1:])):
        raise service.DomainError('配乐区间不能重叠，请调整进出点', 422)
    seen = set()
    for source in effects:
        if not isinstance(source, dict) or set(source) - EFFECT_FIELDS:
            raise service.DomainError('提示音字段无效', 422)
        item = {'enabled': False, 'gain_db': -18} | copy.deepcopy(source)
        if not _id(item.get('id')) or item['id'] in seen:
            raise service.DomainError('提示音编号无效或重复', 422)
        seen.add(item['id'])
        if type(item['enabled']) is not bool or not isinstance(item.get('asset_id'), str) or item['asset_id'] not in EFFECTS:
            raise service.DomainError('提示音开关或声音类型无效', 422)
        if not _finite(item.get('start')) or item['start'] < 0 or not _finite(item['gain_db']) or not -36 <= item['gain_db'] <= -6:
            raise service.DomainError('提示音位置或音量无效', 422)
        if item['enabled']:
            sample = round(item['start'] * RATE)
            if sample + round(EFFECTS[item['asset_id']]['duration'] * RATE) > total:
                raise service.DomainError('提示音超出母版，不能截断或静默丢弃', 422)
            item['start'] = sample / RATE
            _verify_source('effect', item, verify_sources)
        cues.append(item)
    return {'bgm_segments': music if bgm_segments is not None else None, 'effects': cues}


def _intent(config):
    value = {'bgm_segments': copy.deepcopy(config.get('bgm_segments')), 'effects': copy.deepcopy(config.get('effects', []))}
    if 'voice_balance' in config:
        value.update({k: copy.deepcopy(config.get(k)) for k in
                      ('voice_balance', 'voice_balance_source_sha256', 'voice_balance_segments')})
    if value['bgm_segments'] is None:
        value.update(bgm=copy.deepcopy(config.get('bgm', {})), bgm_sha256=config.get('bgm_sha256'))
    return value


def _active(config):
    music = config.get('bgm_segments')
    if music is None:
        legacy = config.get('bgm', {})
        music = [dict(legacy, id='legacy-bgm', source_sha256=config.get('bgm_sha256'))] if legacy.get('enabled') else []
    return [('bgm', row) for row in music if row.get('enabled')] + [
        ('effect', row) for row in config.get('effects', []) if row.get('enabled')]


def stale_reasons(config, duration):
    try:
        validate(config.get('bgm', {}), config.get('bgm_segments'), config.get('effects', []), [], duration, verify_sources=False)
        for kind, item in _active(config):
            _verify_source(kind, copy.deepcopy(item), True, require_hash=True)
    except (service.DomainError, OSError) as error:
        return [str(error) if isinstance(error, service.DomainError) else '声音源文件不可读取']
    return []


def freeze(root, config):
    """Freeze every active source and an intent manifest; never drop bad clips."""
    root = Path(root)
    total = config.get('binding', {}).get('total_samples')
    if type(total) is not int or not 0 < total <= RATE * 600:
        raise service.DomainError('冻结声音缺少真实母版采样时轴', 409)
    finishing_timing.prepare(config.get('bgm_segments'), config.get('production_id'), config.get('product_id'),
                             config.get('slots', []), allow_requests=False)
    reasons = stale_reasons(config, total / RATE)
    if reasons:
        raise service.DomainError('声音设置需重新核对：' + '；'.join(reasons), 409)
    clips, hashes = [], {}
    for index, (kind, item) in enumerate(_active(config)):
        source = _source(kind, item)
        expected = item['source_sha256']
        name = f'audio-source-{index:03}' + source.suffix.lower()
        target = service.safe_path(root / name, [root])
        if not target.exists():
            shutil.copyfile(source, target)
        if service.file_hash(target) != expected or service.file_hash(source) != expected:
            raise service.DomainError('冻结声音时文件变化，不能使用旧片段', 409)
        clip = copy.deepcopy(item) | {'kind': kind, 'file': name, 'sha256': expected}
        if kind == 'effect':
            clip.update(end=item['start'] + EFFECTS[item['asset_id']]['duration'], source_start=0,
                        ducking=False, fade_in=0, fade_out=0)
            clip['origin'] = {'generator': VERSION, 'type': 'local_mathematical_tone',
                              'definition': copy.deepcopy(EFFECTS[item['asset_id']])}
        clips.append(clip)
        hashes[name] = expected
    manifest = {'version': VERSION, 'total_samples': total, 'intent_hash': _hash(_intent(config)), 'clips': clips}
    service.atomic_json(root / 'audio-manifest.json', manifest)
    hashes['audio-manifest.json'] = service.file_hash(root / 'audio-manifest.json')
    return {'audio_manifest': manifest, 'audio_manifest_sha256': hashes['audio-manifest.json']}, hashes


def mix_audio(root, frozen, total_samples, ffmpeg, execute=None):
    """Reuse FFmpeg filters, preserving exact master sample length and sources."""
    root = Path(root)
    run = execute or _finishing()._execute
    original, output = root / 'voiceover.wav', root / 'mixed-audio.wav'
    original_hash = service.file_hash(original)
    if _wav_samples(original) != total_samples:
        raise service.DomainError('口播与母版采样长度不一致', 409)
    manifest = frozen.get('audio_manifest', {})
    if (manifest.get('version') != VERSION or manifest.get('total_samples') != total_samples or
            manifest.get('intent_hash') != _hash(_intent(frozen)) or
            service.file_hash(root / 'audio-manifest.json') != frozen.get('audio_manifest_sha256') or
            json.loads((root / 'audio-manifest.json').read_text(encoding='utf-8')) != manifest):
        raise service.DomainError('冻结声音配置或来源清单已变化', 409)
    active = _active(frozen)
    clips = manifest.get('clips')
    if not isinstance(clips, list) or len(clips) != len(active) or [
            (r.get('kind'), r.get('id'), r.get('source_sha256')) for r in clips] != [
            (kind, r['id'], r['source_sha256']) for kind, r in active]:
        raise service.DomainError('冻结清单遗漏声音片段，已停止混音', 409)
    source = voice_balance.prepare(root, frozen, total_samples, ffmpeg)
    if not clips:
        shutil.copyfile(source, output)
        return output
    cut_paths = []
    for index, clip in enumerate(clips):
        if not re.fullmatch(r'audio-source-[0-9]{3}\.[a-z0-9]+', clip.get('file', '')):
            raise service.DomainError('冻结声音文件名无效', 409)
        path = service.safe_path(root / clip['file'], [root])
        if service.file_hash(path) != clip['sha256']:
            raise service.DomainError('冻结声音文件已变化', 409)
        start, end = round(clip['start'] * RATE), round(clip['end'] * RATE)
        count = end-start
        if not 0 <= start < end <= total_samples:
            raise service.DomainError('冻结声音区间超出母版', 409)
        first = round(clip['source_start'] * RATE)
        cut = root / f'audio-cut-{index:03}.wav'
        run([str(ffmpeg), '-hide_banner', '-loglevel', 'error', '-nostdin', '-y', '-i', str(path),
             '-af', f'aresample={RATE},aformat=channel_layouts=mono,atrim=start_sample={first}:end_sample={first+count},asetpts=N/SR/TB',
             '-c:a', 'pcm_s16le', '-ar', str(RATE), '-ac', '1', str(cut)])
        if _wav_samples(cut) != count or service.file_hash(path) != clip['sha256']:
            raise service.DomainError('声音实际片段不足或变化，不能补静音或漏片段', 409)
        cut_paths.append(cut)
    ducks = sum(bool(clip['ducking']) for clip in clips)
    chain = f'[0:a]loudnorm=I=-16:TP=-1.5:LRA=11,aresample={RATE},apad,atrim=end_sample={total_samples},asetpts=N/SR/TB'
    chain += f',asplit={ducks+1}[voice]' + ''.join(f'[key{i}]' for i in range(ducks)) + ';' if ducks else '[voice];'
    duck_index = 0
    for index, clip in enumerate(clips):
        span = (round(clip['end'] * RATE)-round(clip['start'] * RATE)) / RATE
        count = round(span * RATE)
        chain += f'[{index+1}:a]'
        if clip['kind'] == 'bgm':
            chain += f'loudnorm=I=-23:TP=-3:LRA=9,aresample={RATE},'
        chain += f'volume={clip["gain_db"]}dB'
        if clip['fade_in']:
            chain += f',afade=t=in:st=0:d={clip["fade_in"]}'
        if clip['fade_out']:
            chain += f',afade=t=out:st={max(0, span-clip["fade_out"]):.8f}:d={clip["fade_out"]}'
        chain += f',apad,atrim=end_sample={count},adelay={round(clip["start"]*RATE)}S:all=1,apad,atrim=end_sample={total_samples}[bed{index}];'
        if clip['ducking']:
            chain += f'[bed{index}][key{duck_index}]sidechaincompress=threshold=0.025:ratio=8:attack=20:release=280[mix{index}];'
            duck_index += 1
        else:
            chain += f'[bed{index}]anull[mix{index}];'
    chain += '[voice]' + ''.join(f'[mix{i}]' for i in range(len(clips)))
    chain += (f'amix=inputs={len(clips)+1}:duration=first:normalize=0:dropout_transition=0,'
              f'alimiter=limit=0.891:level=0:latency=1,aresample={RATE},apad,atrim=end_sample={total_samples},asetpts=N/SR/TB[out]')
    args = [str(ffmpeg), '-hide_banner', '-loglevel', 'error', '-nostdin', '-y', '-i', str(source)]
    for path in cut_paths:
        args += ['-i', str(path)]
    args += ['-filter_complex', chain, '-map', '[out]', '-c:a', 'pcm_s16le', '-ar', str(RATE), '-ac', '1', str(output)]
    run(args)
    if _wav_samples(output) != total_samples or service.file_hash(original) != original_hash:
        raise service.DomainError('混音采样不一致或原口播变化', 409)
    return output
