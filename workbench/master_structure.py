"""Versioned reference-only intervals on a separate, non-destructive master axis."""
import copy
import hashlib
import json
import math
import re
import tempfile
import time
from urllib.parse import quote
import wave

from . import audio_timeline, copy_export, material_plan, production, service

RATE = 32000
MAX_TOTAL = RATE * 600
FILES = {'master-preview.wav', 'master-zh.srt', 'master-th.srt'}
VERSION = 1
BLOCK_REASON = '母版包含保留原片或连续剧情组；批量生成器尚未验收该结构，暂不能用旧时轴生成新批次。历史成片仍可查看和下载。'


def path(identifier):
    root = production.folder(identifier)
    return service.safe_path(root / 'master-structure.json', [root])


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _reference(value):
    return {key: value.get(key) for key in ('intake_id', 'sha256', 'duration')}


def _shape(insertions):
    if not isinstance(insertions, list) or len(insertions) > 20:
        raise service.DomainError('母版最多保留 20 个独立原片片段', 422)
    seen = set()
    for item in insertions:
        if not isinstance(item, dict) or set(item) - {'id', 'after_slot', 'reference_start', 'reference_end', 'mode', 'audio_mode', 'reason'}:
            raise service.DomainError('独立原片片段格式无效', 422)
        key, after = item.get('id'), item.get('after_slot')
        start, end, reason = item.get('reference_start'), item.get('reference_end'), item.get('reason', '')
        if not isinstance(key, str) or not re.fullmatch(r'I[0-9]{3}', key) or key in seen:
            raise service.DomainError('独立原片片段编号缺失或重复', 422)
        if not isinstance(after, str) or not re.fullmatch(r'S[0-9]{3}', after):
            raise service.DomainError('原片片段插入位置无效', 422)
        if not _finite(start) or not _finite(end) or not 0 <= start < end <= 3600 or end - start > 120:
            raise service.DomainError('独立原片范围需为有效时间，单段不能超过 120 秒', 422)
        if item.get('mode') != 'locked' or item.get('audio_mode') != 'silent':
            raise service.DomainError('独立原片只支持保留画面与静音，原声请在原片中对照试听', 422)
        if not isinstance(reason, str) or len(reason) > 1000:
            raise service.DomainError('原片保留说明不能超过 1000 字', 422)
        if round((end - start) * RATE) < 1:
            raise service.DomainError('独立原片范围过短', 422)
        seen.add(key)


def _bindings(value):
    for key in ('document_digest', 'audio_signature'):
        if not isinstance(value.get(key), str) or not re.fullmatch(r'[a-f0-9]{64}', value[key]):
            raise service.DomainError('母版文案或口播绑定无效', 422)
    ref = value.get('reference')
    if (not isinstance(ref, dict) or set(ref) != {'intake_id', 'sha256', 'duration'} or
            not isinstance(ref.get('intake_id'), str) or not re.fullmatch(r'[a-f0-9]{32}', ref['intake_id']) or
            not isinstance(ref.get('sha256'), str) or not re.fullmatch(r'[a-f0-9]{64}', ref['sha256']) or
            not _finite(ref.get('duration')) or not 0 < ref['duration'] <= 3600):
        raise service.DomainError('母版原片绑定无效', 422)


def _group_shape(groups):
    if not isinstance(groups, list) or len(groups) > 20:
        raise service.DomainError('母版最多保留 20 个连续剧情组', 422)
    seen, used_slots = set(), set()
    for group in groups:
        if not isinstance(group, dict) or set(group) - {'id', 'slot_ids', 'reference_start', 'reference_end', 'mode', 'reason'}:
            raise service.DomainError('连续剧情组格式无效', 422)
        key, slots = group.get('id'), group.get('slot_ids')
        start, end, reason = group.get('reference_start'), group.get('reference_end'), group.get('reason', '')
        if not isinstance(key, str) or not re.fullmatch(r'G[0-9]{3}', key) or key in seen:
            raise service.DomainError('连续剧情组编号缺失或重复', 422)
        if (not isinstance(slots, list) or not 1 <= len(slots) <= 200 or
                any(not isinstance(slot, str) or not re.fullmatch(r'S[0-9]{3}', slot) for slot in slots) or
                len(set(slots)) != len(slots) or used_slots.intersection(slots)):
            raise service.DomainError('剧情组内口播编号无效或重复归组', 422)
        if not _finite(start) or not _finite(end) or not 0 <= start < end <= 3600 or end - start > 120:
            raise service.DomainError('连续剧情组需为有效原片范围，不能超过 120 秒', 422)
        if group.get('mode') != 'locked' or not isinstance(reason, str) or len(reason) > 1000:
            raise service.DomainError('连续剧情组只能保留原片，说明不能超过 1000 字', 422)
        seen.add(key)
        used_slots.update(slots)


def _has_structure(record):
    return bool(record and (record['insertions'] or record.get('picture_groups')))


def read(identifier, product_id):
    production.read(identifier, product_id)
    target = path(identifier)
    if not target.exists():
        return None
    try:
        if target.stat().st_size > 131072:
            raise ValueError('size')
        value = json.loads(target.read_text(encoding='utf-8'))
        if value.get('production_id') != identifier or value.get('product_id') != product_id:
            raise service.DomainError('母版结构不属于当前任务或产品', 409)
        if value.get('schema') != VERSION or type(value.get('revision')) is not int or value['revision'] < 1:
            raise ValueError('revision')
        _bindings(value)
        _shape(value['insertions'])
        _group_shape(value.get('picture_groups', []))
        return value
    except service.DomainError as error:
        if error.status == 409:
            raise
        raise service.DomainError('已保存母版结构无效，不能覆盖，请先核对记录', 409) from error
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise service.DomainError('已保存母版结构无效，不能覆盖，请先核对记录', 409) from error


def read_structure(identifier, product_id):
    return read(identifier, product_id)


def ensure_batch_generation_allowed(identifier, product_id):
    # The old batch generator cannot represent inserted reference-only intervals.
    # This guard is for generation only; listing/downloads do not call it.
    with production.LOCK:
        record = read(identifier, product_id)
        if _has_structure(record):
            raise service.DomainError(BLOCK_REASON, 409)


def _validate_ranges(insertions, base, picture_groups=None):
    picture_groups = picture_groups or []
    _shape(insertions)
    _group_shape(picture_groups)
    if not base['reference'].get('available'):
        raise service.DomainError('原视频当前不可用，不能保存独立原片范围', 409)
    slots = base['slots']
    if (insertions or picture_groups) and any(not _finite(slot.get('reference_start')) or not _finite(slot.get('reference_end'))
                          or slot['reference_end'] <= slot['reference_start'] for slot in slots):
        raise service.DomainError('部分文案的原片范围尚未核对，无法确认独立原片是否重复', 409)
    positions = {slot['id']: index for index, slot in enumerate(slots)}
    last_position, last_reference_end = -1, -1.0
    total = base['audio']['total_samples']
    for group in picture_groups:
        if any(key not in positions for key in group['slot_ids']):
            raise service.DomainError('连续剧情组的口播不属于当前框架', 422)
        indexes = [positions[key] for key in group['slot_ids']]
        if indexes != list(range(indexes[0], indexes[0] + len(indexes))) or indexes[0] <= last_position:
            raise service.DomainError('剧情组口播必须连续且按框架顺序排列', 422)
        start, end = group['reference_start'], group['reference_end']
        if start < last_reference_end - 1e-7 or end > base['reference']['duration'] + 1e-7:
            raise service.DomainError('连续剧情组原片重叠、倒序或超出画面时长', 422)
        members = [slots[index] for index in indexes]
        if start > min(s['reference_start'] for s in members) + 1e-7 or end < max(s['reference_end'] for s in members) - 1e-7:
            raise service.DomainError('连续剧情组必须完整覆盖组内原片范围', 422)
        for slot in slots:
            if slot['id'] not in group['slot_ids'] and min(end, slot['reference_end']) - max(start, slot['reference_start']) > 1e-7:
                raise service.DomainError('连续剧情组与其他文案的原片范围重叠', 422)
        if ((indexes[0] > 0 and start < slots[indexes[0] - 1]['reference_end'] - 1e-7) or
                (indexes[-1] + 1 < len(slots) and end > slots[indexes[-1] + 1]['reference_start'] + 1e-7)):
            raise service.DomainError('连续剧情组不在所选口播的原片顺序内', 422)
        picture_samples = round((end - start) * RATE)
        voice_samples = sum(s['end_sample'] - s['start_sample'] for s in members)
        if voice_samples > picture_samples:
            raise service.DomainError('剧情组口播长于连续画面；不能自动定格、循环或截断口播，请先调整', 422)
        total += picture_samples - voice_samples
        last_position, last_reference_end = indexes[-1], end
    last_position, last_reference_end = -1, -1.0
    for item in insertions:
        start, end = item['reference_start'], item['reference_end']
        if item['after_slot'] not in positions:
            raise service.DomainError('独立原片的插入位置不属于当前框架', 422)
        position = positions[item['after_slot']]
        if position < last_position or start < last_reference_end - 1e-7:
            raise service.DomainError('独立原片必须按框架顺序排列，不能重叠或倒序', 422)
        if end > base['reference']['duration'] + 1e-7:
            raise service.DomainError('独立原片范围超过原视频画面时长', 422)
        for group in picture_groups:
            if min(end, group['reference_end']) - max(start, group['reference_start']) > 1e-7:
                raise service.DomainError('独立原片与连续剧情组重叠，不能重复保留', 422)
            if item['after_slot'] in group['slot_ids'][:-1]:
                raise service.DomainError('不能在连续剧情组内部插入其他原片', 422)
        for slot in slots:
            a, b = slot.get('reference_start'), slot.get('reference_end')
            if _finite(a) and _finite(b) and min(end, b) - max(start, a) > 1e-7:
                raise service.DomainError('独立原片范围与已有文案画面重叠，请重新核对', 422)
        previous = slots[position].get('reference_end')
        following = slots[position + 1].get('reference_start') if position + 1 < len(slots) else None
        if (_finite(previous) and start < previous - 1e-7) or (_finite(following) and end > following + 1e-7):
            raise service.DomainError('独立原片不在所选两段之间，请核对插入顺序', 422)
        total += round((end - start) * RATE)
        if total > MAX_TOTAL:
            raise service.DomainError('加入独立原片后母版超过 10 分钟', 422)
        last_position, last_reference_end = position, end
    if total > MAX_TOTAL:
        raise service.DomainError('加入连续剧情组后母版超过 10 分钟', 422)


def _base(identifier, product_id, value=None):
    state = production.read(identifier, product_id)
    if value is None:
        from . import master_workspace
        value = master_workspace.get(identifier, product_id)
    if value.get('production_id') != identifier or value.get('product_id') != product_id:
        raise service.DomainError('母版不属于当前任务或产品', 409)
    if value.get('document_digest') != material_plan.fingerprint(state['document']):
        raise service.DomainError('文案版本已变化，请刷新母版', 409)
    if value.get('audio', {}).get('ready'):
        _, _, audio, signature = audio_timeline.load(identifier, product_id)
        if signature != value.get('audio_signature') or audio['total_samples'] != value['audio']['total_samples']:
            raise service.DomainError('口播版本已变化，请刷新母版', 409)
    return value


def _stale(record, base):
    reasons = []
    if record['document_digest'] != base['document_digest']:
        reasons.append('文案或分段范围已变化，请重新核对独立原片。')
    if not base['audio'].get('ready') or record['audio_signature'] != base.get('audio_signature'):
        reasons.append('口播版本已变化或不可用，独立原片时轴需重新核对。')
    if not base['reference'].get('available') or record['reference'] != _reference(base['reference']):
        reasons.append('原视频来源或时长已变化，独立原片范围需重新核对。')
    if not reasons:
        try:
            _validate_ranges(record['insertions'], base, record.get('picture_groups', []))
        except service.DomainError as error:
            reasons.append(str(error))
    return reasons


def _signature(base, insertions, picture_groups=None):
    parts = [VERSION, base['production_id'], base['product_id'], base['document_digest'],
             base['audio_signature'], _reference(base['reference']), insertions]
    if picture_groups:
        parts.extend(['continuous-picture-groups-v1', picture_groups])
    return hashlib.sha256(service.json_text(parts).encode()).hexdigest()


def _timeline(base, insertions, picture_groups=None):
    picture_groups = picture_groups or []
    groups, membership, group_offsets = {}, {}, {}
    for item in insertions:
        groups.setdefault(item['after_slot'], []).append(item)
    for group in picture_groups:
        for key in group['slot_ids']:
            membership[key] = group
        group_offsets[group['id']] = 0
    used_ids = {item['id'] for item in insertions}
    result, cursor, projected = [], 0, {}
    for slot in base['slots']:
        count = slot['end_sample'] - slot['start_sample']
        group = membership.get(slot['id'])
        if group:
            source_start = group['reference_start'] + group_offsets[group['id']] / RATE
            source_end = min(group['reference_end'], source_start + count / RATE)
            available = count / RATE
            group_offsets[group['id']] += count
        else:
            source_start, source_end = slot.get('reference_start'), slot.get('reference_end')
            available = max(0, min(source_end, base['reference'].get('duration') or 0) - source_start) if _finite(source_start) and _finite(source_end) else 0
        voice = {'kind': 'voice', 'id': slot['id'], 'start': cursor / RATE, 'end': (cursor + count) / RATE,
                 'start_sample': cursor, 'end_sample': cursor + count,
                 'voice_start': slot['start'], 'voice_end': slot['end'],
                 'voice_start_sample': slot['start_sample'], 'voice_end_sample': slot['end_sample'],
                 'reference_start': slot.get('reference_start'), 'reference_end': slot.get('reference_end'),
                 'master_reference_start': source_start, 'master_reference_end': source_end,
                 'master_covered_duration': min(count / RATE, available),
                 'master_gap_duration': max(0, count / RATE - available),
                 'master_excess_duration': max(0, available - count / RATE),
                 'picture_group_id': group['id'] if group else None, 'master_group_id': group['id'] if group else None,
                 'speaker': slot.get('speaker', ''), 'zh': slot.get('zh', ''), 'th': slot.get('th', ''),
                 'mode': 'locked' if group else slot.get('mode', 'review'), 'policy_mode': slot.get('mode', 'review'),
                 'audio_mode': 'narration', 'after_slot': None}
        result.append(voice)
        projected[slot['id']] = voice
        cursor += count
        tails = []
        if group and slot['id'] == group['slot_ids'][-1]:
            remaining = round((group['reference_end'] - group['reference_start']) * RATE) - group_offsets[group['id']]
            if remaining:
                key = next(f'I{number:03d}' for number in range(1, 1000) if f'I{number:03d}' not in used_ids)
                used_ids.add(key)
                tails.append({'id': key, 'after_slot': slot['id'], 'reference_start': source_end,
                              'reference_end': group['reference_end'], 'mode': 'locked', 'audio_mode': 'silent',
                              'reason': group.get('reason', ''), 'picture_group_id': group['id'], 'group_tail': True,
                              'master_group_id': group['id'],
                              'duration_samples': remaining})
        for item in tails + groups.get(slot['id'], []):
            count = item.get('duration_samples', round((item['reference_end'] - item['reference_start']) * RATE))
            result.append(dict(item, kind='reference_only', label='保留原片无台词画面',
                               start=cursor / RATE, end=(cursor + count) / RATE,
                               start_sample=cursor, end_sample=cursor + count,
                               voice_start=None, voice_end=None, voice_start_sample=None,
                               voice_end_sample=None, speaker='', zh='', th='',
                               master_reference_start=item['reference_start'], master_reference_end=item['reference_end'],
                               master_covered_duration=count / RATE, master_gap_duration=0, master_excess_duration=0))
            cursor += count
    return result, projected, cursor


def _cache_directory(identifier, signature):
    root = production.folder(identifier)
    return service.safe_path(root / 'master-structure-cache' / signature[:24], [root])


def _url(identifier, product_id, signature, name):
    return ('/api/browser/production/' + identifier + '/master/structure/' + signature +
            '/files/' + name + '?product_id=' + quote(product_id, safe=''))


def _cached(directory, signature):
    try:
        manifest = service.safe_path(directory / 'manifest.json', [directory])
        if manifest.stat().st_size > 65536:
            return None
        value = json.loads(manifest.read_text(encoding='utf-8'))
        if value['signature'] != signature or set(value['hashes']) != FILES:
            return None
        if any(service.file_hash(service.safe_path(directory / name, [directory])) != value['hashes'][name] for name in FILES):
            return None
        if audio_timeline.samples(directory / 'master-preview.wav') != value['total_samples']:
            return None
        return value
    except (OSError, KeyError, TypeError, ValueError, service.DomainError):
        return None


def _bundle(identifier, product_id, base, timeline, total, signature):
    directory = _cache_directory(identifier, signature)
    cached = _cached(directory, signature)
    if cached:
        return cached
    _, root, project, current_signature = audio_timeline.load(identifier, product_id)
    if current_signature != base['audio_signature']:
        raise service.DomainError('口播版本已变化，未生成新的母版试听', 409)
    if not 0 < total <= MAX_TOTAL:
        raise service.DomainError('母版时长超过可处理范围', 422)
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='build-', dir=directory) as temporary:
        work = service.safe_path(temporary, [directory])
        target = work / 'master-preview.wav'
        with wave.open(str(root / 'voiceover.wav'), 'rb') as source, wave.open(str(target), 'wb') as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(RATE)
            for item in timeline:
                count = item['end_sample'] - item['start_sample']
                if item['kind'] == 'reference_only':
                    out.writeframes(b'\0' * (count * 2))
                else:
                    source.setpos(item['voice_start_sample'])
                    pcm = source.readframes(count)
                    if len(pcm) != count * 2:
                        raise service.DomainError('原口播分段不完整，未生成母版试听', 409)
                    out.writeframes(pcm)
        if audio_timeline.samples(target) != total:
            raise service.DomainError('母版试听采样时轴校验失败', 409)
        for language in ('zh', 'th'):
            cues = []
            for item in timeline:
                if item['kind'] != 'voice':
                    continue
                cues.append(str(len(cues) + 1) + '\r\n' + copy_export.timestamp(item['start']) + ' --> ' +
                            copy_export.timestamp(item['end']) + '\r\n' + copy_export.lines(item[language]))
            (work / ('master-' + language + '.srt')).write_bytes(('\r\n\r\n'.join(cues) + '\r\n\r\n').encode('utf-8'))
        if audio_timeline.load(identifier, product_id)[3] != current_signature:
            raise service.DomainError('处理期间口播版本已变化，母版试听未应用', 409)
        value = {'schema': VERSION, 'signature': signature, 'total_samples': total,
                 'source_audio_sha256': project['audio_sha256'],
                 'hashes': {name: service.file_hash(work / name) for name in FILES}}
        for name in FILES:
            (work / name).replace(service.safe_path(directory / name, [production.folder(identifier)]))
        service.atomic_json(directory / 'manifest.json', value)
    return value


def enrich(identifier, product_id, base_master):
    """Add the master axis without changing original audio/slots or decisions."""
    with production.LOCK:
        base = _base(identifier, product_id, base_master)
        result = copy.deepcopy(base)
        record = read(identifier, product_id)
        reasons = _stale(record, base) if record else []
        insertions = record['insertions'] if record and not reasons else []
        picture_groups = record.get('picture_groups', []) if record and not reasons else []
        structure = {'saved': bool(record), 'revision': record['revision'] if record else 0,
                     'stale': bool(reasons), 'stale_reasons': reasons,
                     'document_digest': base['document_digest'], 'audio_signature': base.get('audio_signature'),
                     'reference': _reference(base['reference']),
                     'insertions': copy.deepcopy(record['insertions']) if record else [],
                     'picture_groups': copy.deepcopy(record.get('picture_groups', [])) if record else [],
                     'signature': None}
        result.update(master_structure=structure, master_duration=None, timeline=[],
                      master_audio={'ready': False, 'duration': None, 'url': None, 'waveform': [],
                                    'total_samples': None, 'sample_rate': RATE, 'signature': None,
                                    'message': '; '.join(reasons) if reasons else base['audio'].get('message', '')})
        if _has_structure(record):
            result['batch_generation'] = {'blocked': True, 'reason': BLOCK_REASON}
        if reasons or not base['audio'].get('ready'):
            for slot in result['slots']:
                slot.update(master_start=None, master_end=None, master_start_sample=None, master_end_sample=None,
                            master_reference_start=None, master_reference_end=None, master_covered_duration=None,
                            master_gap_duration=None, master_excess_duration=None, picture_group_id=None, master_mode=None)
                slot.update(master_group_id=None, policy_mode=slot.get('mode', 'review'))
            return result
        timeline, projected, total = _timeline(base, insertions, picture_groups)
        result.update(master_duration=total / RATE, timeline=timeline)
        for slot in result['slots']:
            item = projected[slot['id']]
            slot.update(master_start=item['start'], master_end=item['end'],
                        master_start_sample=item['start_sample'], master_end_sample=item['end_sample'],
                        master_mode=item['mode'], policy_mode=item['policy_mode'], mode=item['mode'])
            for field in ('master_reference_start', 'master_reference_end', 'master_covered_duration',
                          'master_gap_duration', 'master_excess_duration', 'picture_group_id', 'master_group_id'):
                slot[field] = item[field]
        result['master_summary'] = {'duration': total / RATE, 'voice_duration': base['audio']['duration'],
                                    'reference_only_duration': sum(item['end_sample'] - item['start_sample'] for item in timeline if item['kind'] == 'reference_only') / RATE,
                                    'picture_groups': len(picture_groups),
                                    'gap_slots': sum(slot['master_gap_duration'] > 1e-7 for slot in result['slots']),
                                    'gap_seconds': sum(slot['master_gap_duration'] for slot in result['slots'])}
        for group in structure['picture_groups']:
            members = [item for item in timeline if item.get('picture_group_id') == group['id']]
            group.update(master_start=members[0]['start'], master_end=members[-1]['end'],
                         voice_duration=sum(item['end_sample'] - item['start_sample'] for item in members if item['kind'] == 'voice') / RATE,
                         silent_duration=sum(item['end_sample'] - item['start_sample'] for item in members if item['kind'] == 'reference_only') / RATE,
                         tail_id=next((item['id'] for item in members if item['kind'] == 'reference_only'), None))
        if not _has_structure(record):
            result['master_audio'] = copy.deepcopy(base['audio'])
            result['master_audio'].update(signature=base['audio_signature'], subtitle_urls={},
                                         message='母版尚未插入独立原片，当前使用原口播时轴。')
            return result
        signature = _signature(base, insertions, picture_groups)
        _bundle(identifier, product_id, base, timeline, total, signature)
        from . import master_workspace
        result['master_audio'] = {'ready': True, 'duration': total / RATE,
            'url': _url(identifier, product_id, signature, 'master-preview.wav'),
            'waveform': master_workspace.peaks(_cache_directory(identifier, signature) / 'master-preview.wav', total),
            'total_samples': total, 'sample_rate': RATE, 'signature': signature,
            'subtitle_urls': {lang: _url(identifier, product_id, signature, 'master-' + lang + '.srt') for lang in ('zh', 'th')},
            'message': '连续剧情组原速保留完整画面，口播保持原样；无台词余量为静音，原口播及字幕文件保持不变，尚未加入BGM。' if picture_groups else '独立原片在母版轴占用真实时长，其声音为静音；原口播及字幕文件保持不变，尚未加入BGM。'}
        structure['signature'] = signature
        result['batch_generation'] = {'blocked': True, 'reason': BLOCK_REASON}
        return result


def save(identifier, product_id, body, actor, base_master=None):
    with production.LOCK:
        production.read(identifier, product_id)
        required = {'revision', 'document_digest', 'audio_signature', 'reference', 'insertions'}
        if not isinstance(body, dict) or not required.issubset(body) or set(body) - required - {'picture_groups'}:
            raise service.DomainError('母版结构保存请求格式无效', 422)
        if type(body['revision']) is not int or not 0 <= body['revision'] <= 2147483647:
            raise service.DomainError('母版结构版本无效', 422)
        _bindings(body)
        _shape(body['insertions'])
        _group_shape(body.get('picture_groups', []))
        existing = read(identifier, product_id)
        if body['revision'] != (existing['revision'] if existing else 0):
            raise service.DomainError('母版结构已在其他页面保存，请刷新核对', 409)
        # An older caller omitting the newly introduced field must not silently
        # erase a confirmed group. Explicit [] is the request to remove groups.
        group_input = body.get('picture_groups', existing.get('picture_groups', []) if existing else [])
        base = _base(identifier, product_id, base_master)
        if (not base['audio'].get('ready') or body['document_digest'] != base['document_digest'] or
                body['audio_signature'] != base.get('audio_signature') or body['reference'] != _reference(base['reference'])):
            raise service.DomainError('文案、口播或原片版本已变化，请刷新母版后重新保存', 409)
        _validate_ranges(body['insertions'], base, group_input)
        insertions = [dict(item, reason=item.get('reason', '').strip()) for item in body['insertions']]
        picture_groups = [dict(group, reason=group.get('reason', '').strip()) for group in group_input]
        # Validate/build the complete derived bundle before publishing a new
        # structure revision. Rendering failure cannot partially save a decision.
        if insertions or picture_groups:
            timeline, _, total = _timeline(base, insertions, picture_groups)
            _bundle(identifier, product_id, base, timeline, total, _signature(base, insertions, picture_groups))
        value = {'schema': VERSION, 'production_id': identifier, 'product_id': product_id,
                 'revision': body['revision'] + 1, 'document_digest': body['document_digest'],
                 'audio_signature': body['audio_signature'], 'reference': body['reference'],
                 'insertions': insertions, 'picture_groups': picture_groups, 'actor': actor, 'updated': time.time()}
        service.atomic_json(path(identifier), value)
        return enrich(identifier, product_id, base)


def artifact(identifier, product_id, signature, name):
    if name not in FILES or not isinstance(signature, str) or not re.fullmatch(r'[a-f0-9]{64}', signature):
        raise service.DomainError('母版试听文件名称无效', 404)
    with production.LOCK:
        base = _base(identifier, product_id)
        record = read(identifier, product_id)
        if not _has_structure(record) or _stale(record, base) or _signature(base, record['insertions'], record.get('picture_groups', [])) != signature:
            raise service.DomainError('母版试听已过期，请刷新后使用当前版本', 409)
        directory = _cache_directory(identifier, signature)
        if not _cached(directory, signature):
            raise service.DomainError('母版试听缓存缺失或变化，请刷新母版重新生成', 409)
        return service.safe_path(directory / name, [production.folder(identifier)])
