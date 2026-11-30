"""A reference-based master view; policy storage never edits narration or footage."""
from array import array
import copy
from fractions import Fraction
from functools import lru_cache
import json
import math
import re
import sys
import subprocess
import time
from urllib.parse import quote
import wave

from . import audio_timeline, framework_intake, material_plan, production, service

MODES = {'locked', 'replaceable', 'review'}
BLOCK_REASON = '已保存母版保留/替换标记；批量规划尚未接入这些规则，暂不能生成新组合。历史成片仍可查看和下载。'


def path(identifier):
    return production.folder(identifier) / 'master-policy.json'


def read_policy(identifier, product_id):
    target = path(identifier)
    if not target.exists():
        return None
    try:
        if target.stat().st_size > 1_048_576:
            raise ValueError('size')
        result = json.loads(target.read_text(encoding='utf-8'))
        if result['production_id'] != identifier or result['product_id'] != product_id:
            raise service.DomainError('母版标记不属于当前制作任务或产品', 409)
        if result.get('schema') != 1 or type(result['revision']) is not int or result['revision'] < 1:
            raise ValueError('revision')
        if any(not isinstance(result.get(k), str) or not re.fullmatch(r'[a-f0-9]{64}', result[k])
               for k in ('document_digest', 'audio_signature')):
            raise ValueError('binding')
        validate_slots(result['slots'])
        return result
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise service.DomainError('母版标记文件无效，不能覆盖；请先核对保存记录。', 409) from error


def validate_slots(slots):
    if not isinstance(slots, list) or not 1 <= len(slots) <= 200:
        raise service.DomainError('母版标记需包含 1 至 200 段', 422)
    seen = set()
    for slot in slots:
        if not isinstance(slot, dict):
            raise service.DomainError('母版分段格式不正确', 422)
        key, mode, note = slot.get('id'), slot.get('mode'), slot.get('note', '')
        if not isinstance(key, str) or not re.fullmatch(r'S[0-9]{3}', key) or key in seen:
            raise service.DomainError('母版分段编号缺失或重复', 422)
        if not isinstance(mode, str) or mode not in MODES or not isinstance(note, str) or len(note) > 1000:
            raise service.DomainError('母版标记或备注不正确', 422)
        seen.add(key)


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


@lru_cache(maxsize=64)
def _video_duration(source, size, mtime_ns, ctime_ns):
    # Metadata cache only, not a content-integrity cache. Any visible file change
    # gets probed again; the arguments deliberately retain the full stat identity.
    for attempt in range(2):
        try:
            result = subprocess.run([str(framework_intake.FFMPEG.with_name('ffprobe.exe')),
                                     '-v', 'error', '-select_streams', 'v:0', '-show_entries',
                                     'stream=duration,duration_ts,time_base,nb_frames,avg_frame_rate',
                                     '-of', 'json', source], capture_output=True, timeout=10,
                                    creationflags=0x08000000 if sys.platform == 'win32' else 0)
            break
        except subprocess.TimeoutExpired:
            # A cold probe can exceed the deadline. Retry only once; failed or
            # invalid media and access errors keep their existing failure path.
            if attempt: raise
    if result.returncode:
        raise ValueError('video probe failed')
    stream = json.loads(result.stdout)['streams'][0]
    try:
        value = float(Fraction(str(stream['duration_ts'])) * Fraction(stream['time_base']))
    except (KeyError, ValueError, ZeroDivisionError):
        try:
            value = float(stream['duration'])
        except (KeyError, ValueError, TypeError):
            value = float(Fraction(str(stream['nb_frames'])) / Fraction(stream['avg_frame_rate']))
    if not finite(value) or not 0 < value <= 3600:
        raise ValueError('invalid video-track duration')
    return value


def video_duration(source):
    stat = source.stat()
    return _video_duration(str(source.resolve()), stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


def reference(state):
    result = {'available': False, 'intake_id': None, 'url': None, 'duration': None,
              'container_duration': None, 'duration_basis': 'video_track',
              'sha256': None, 'message': '尚未关联可播放的原视频。'}
    intake_id = production.reference_intake_id(state)
    if not intake_id:
        return result
    try:
        original = framework_intake.read(intake_id, state['product_id'])
        source = framework_intake.folder(intake_id) / 'source.video'
        available = source.is_file()
        container = original.get('duration')
        duration = video_duration(source) if available else None
        result.update(available=available and duration is not None, intake_id=intake_id,
                      duration=duration, sha256=original.get('sha256'),
                      container_duration=container if finite(container) else None,
                      message='原片范围来自原文案时间，仅作参考；与新口播不自动等长或对齐。')
        if result['available']:
            result['url'] = '/api/browser/intake/' + intake_id + '/media?product_id=' + quote(state['product_id'], safe='')
    except service.DomainError as error:
        result['message'] = str(error)
    except (OSError, ValueError, KeyError, IndexError, TypeError, ZeroDivisionError, subprocess.TimeoutExpired):
        result['message'] = '原视频画面轨时长尚未核验，暂不计算可用画面覆盖。'
    return result


def reference_binding(value):
    return {k: value[k] for k in ('intake_id', 'sha256', 'duration')}


def peaks(audio_path, total_samples, bins=512):
    """Actual mono PCM peaks; no generated/synthetic waveform or file writes."""
    if not 0 < total_samples <= 32000 * 600:
        raise service.DomainError('母版波形只支持 10 分钟以内的真实口播', 409)
    with wave.open(str(audio_path), 'rb') as stream:
        if (stream.getnchannels(), stream.getsampwidth(), stream.getframerate(), stream.getnframes()) != (1, 2, 32000, total_samples):
            raise service.DomainError('母版波形音频格式与时轴不一致', 409)
        result, cursor = [], 0
        for i in range(min(bins, total_samples)):
            end = (i + 1) * total_samples // min(bins, total_samples)
            values = array('h', stream.readframes(end - cursor))
            if len(values) != end - cursor:
                raise service.DomainError('母版波形音频不完整', 409)
            if sys.byteorder != 'little':
                values.byteswap()
            result.append(round(max((abs(v) for v in values), default=0) / 32768, 6))
            cursor = end
        return result


def get(identifier, product_id):
    with production.LOCK:
        state = production.read(identifier, product_id)
        rows = state['document']['segments']
        if not 1 <= len(rows) <= 200:
            raise service.DomainError('母版分段数量超出支持范围', 409)
        digest = material_plan.fingerprint(state['document'])
        ref = reference(state)
        stored = read_policy(identifier, product_id)
        reasons = []
        audio = {'ready': False, 'duration': None, 'url': None, 'signature': None, 'waveform': [],
                 'sample_rate': 32000, 'total_samples': None, 'message': ''}
        project = None
        try:
            _, root, project, signature = audio_timeline.load(identifier, product_id)
            audio.update(ready=True, duration=project['total_samples'] / 32000, signature=signature,
                         total_samples=project['total_samples'],
                         url='/api/browser/production/' + identifier + '/files/voiceover.wav?product_id=' + quote(product_id, safe=''),
                         message='真实口播采样时轴；原片画面按 1 倍速参考，不代表新音画已同步。')
            audio['waveform'] = peaks(root / 'voiceover.wav', project['total_samples'])
        except (service.DomainError, OSError, EOFError, wave.Error) as error:
            # Ownership was checked before entering this graceful missing/stale-audio branch.
            audio.update(ready=False, url=None, signature=None, waveform=[], message=str(error))
            project = None
        if stored:
            if stored['document_digest'] != digest:
                reasons.append('文案或原片参考范围已变化，保存的母版标记需重新核对。')
            if not audio['ready'] or stored['audio_signature'] != audio['signature']:
                reasons.append('真实口播版本已变化或不可用，保存的母版标记需重新核对。')
            if stored.get('reference') != reference_binding(ref):
                reasons.append('原片来源或时长已变化，保存的母版标记需重新核对。')
        policy_stale = bool(reasons)
        saved_slots = {s['id']: s for s in stored['slots']} if stored else {}
        slots = []
        for i, row in enumerate(rows, 1):
            key = f'S{i:03d}'
            voice = project['slots'][i - 1] if project else None
            start, end = row.get('start'), row.get('end')
            valid_range = finite(start) and finite(end) and 0 <= start < end <= 3600
            start, end = (float(start), float(end)) if valid_range else (None, None)
            available = max(0.0, min(end, ref['duration']) - start) if valid_range and ref['available'] else 0.0
            seconds = (voice['end_sample'] - voice['start_sample']) / 32000 if voice else None
            covered = min(available, seconds) if seconds is not None else None
            mode = saved_slots.get(key, {}).get('mode', 'review')
            story = i <= 3 and any(word in (row.get('material_description', '') + row.get('edit_notes', '')) for word in ('剧情', '房东', '租客', '对话', '人物', '角色'))
            slots.append({'id': key, 'index': i, 'start': voice['start'] if voice else None,
                          'end': voice['end'] if voice else None, 'duration': seconds,
                          'start_sample': voice['start_sample'] if voice else None,
                          'end_sample': voice['end_sample'] if voice else None,
                          'speaker': next(iter(production.speaker_map({'segments': [row]}))),
                          'zh': row.get('script_zh', ''), 'th': row.get('script_th', ''),
                          'original': row.get('script_original', ''), 'requirement': row.get('material_description', ''),
                          'reference_start': start, 'reference_end': end,
                          'reference_available_duration': available, 'covered_duration': covered,
                          'gap_duration': max(0.0, seconds - available) if seconds is not None else None,
                          'excess_duration': max(0.0, available - seconds) if seconds is not None else None,
                          'playback_rate': 1, 'mode': mode, 'note': saved_slots.get(key, {}).get('note', ''),
                          'confirmed': bool(stored) and not policy_stale,
                          'suggested_mode': 'locked' if story else 'review',
                          'suggestion_reason': '开头角色/剧情段建议保留原片关系，仍需你确认。' if story else '请核对原片画面与当前口播，再决定保留或允许替换。'})
        from . import voiced_batches
        history = voiced_batches.listing(identifier, product_id)
        return {'schema': 1, 'production_id': identifier, 'product_id': product_id, 'name': state['name'],
                'document_digest': digest, 'audio_signature': audio['signature'],
                'stale': policy_stale, 'stale_reasons': reasons, 'audio': audio, 'reference': ref,
                'reference_revision': state.get('reference_revision', 0), 'slots': slots,
                'policy': {'saved': bool(stored), 'revision': stored['revision'] if stored else 0,
                           'stale': policy_stale, 'document_digest': stored['document_digest'] if stored else digest,
                           'audio_signature': stored['audio_signature'] if stored else audio['signature'],
                           'slots': copy.deepcopy(stored['slots']) if stored else [],
                           'locked_scope': '保留原片镜头、段落顺序与参考区间；不会修改原始文案或填补时长缺口。'},
                'summary': {'total_slots': len(slots), 'gap_slots': sum((s['gap_duration'] or 0) > .000001 for s in slots),
                            'gap_seconds': round(sum(s['gap_duration'] or 0 for s in slots), 6),
                            **{mode: sum(s['mode'] == mode for s in slots) for mode in sorted(MODES)},
                            'policy_saved': bool(stored), 'render_ready': False},
                'history': {'items': history['items'], 'scope': 'historical_comparison'},
                'batch_generation': {'blocked': bool(stored), 'reason': BLOCK_REASON if stored else ''},
                'render_ready': False, 'final_video': False,
                'playback_rule': '每段从原片对应范围起点按 1 倍速播放，最多覆盖本段口播；不足部分显示缺口，不循环、不变速、不复制。'}


def save(identifier, product_id, body, actor):
    with production.LOCK:
        production.read(identifier, product_id)
        validate_slots(body.get('slots'))
        if type(body.get('revision')) is not int or not 0 <= body['revision'] <= 2147483647:
            raise service.DomainError('母版保存版本不正确', 422)
        for field in ('document_digest', 'audio_signature'):
            if not isinstance(body.get(field), str) or not re.fullmatch(r'[a-f0-9]{64}', body[field]):
                raise service.DomainError('母版文案或口播绑定不正确', 422)
        current = get(identifier, product_id)
        if body['revision'] != current['policy']['revision']:
            raise service.DomainError('母版标记已在其他页面保存，请刷新后核对。', 409)
        if not current['audio']['ready'] or body['audio_signature'] != current['audio_signature'] or body['document_digest'] != current['document_digest']:
            raise service.DomainError('文案或真实口播版本已变化，请刷新母版后重新核对。', 409)
        if [s['id'] for s in body['slots']] != [s['id'] for s in current['slots']]:
            raise service.DomainError('请按当前母版顺序提交全部分段标记', 422)
        from . import master_structure
        structure = master_structure.read_structure(identifier, product_id)
        group_slots = {key for group in (structure or {}).get('picture_groups', []) for key in group['slot_ids']}
        if any(value['id'] in group_slots and value['mode'] != 'locked' for value in body['slots']):
            raise service.DomainError('连续剧情组已设为保留原片；请先调整剧情组后再修改其中画面标记。', 409)
        slots = []
        for value, current_slot in zip(body['slots'], current['slots']):
            slots.append({'id': value['id'], 'mode': value['mode'], 'note': value.get('note', '').strip(),
                          'order': current_slot['index'], 'reference_start': current_slot['reference_start'],
                          'reference_end': current_slot['reference_end']})
        record = {'schema': 1, 'production_id': identifier, 'product_id': product_id,
                  'revision': body['revision'] + 1, 'document_digest': body['document_digest'],
                  'audio_signature': body['audio_signature'], 'reference': reference_binding(current['reference']),
                  'slots': slots, 'updated': time.time(), 'actor': actor}
        service.atomic_json(path(identifier), record)
        return get(identifier, product_id)


def ensure_batch_generation_allowed(identifier, product_id):
    # Called inside the same production lock as policy saves; history stays readable.
    from . import master_structure
    master_structure.ensure_batch_generation_allowed(identifier, product_id)
    production.read(identifier, product_id)
    if read_policy(identifier, product_id) is not None:
        raise service.DomainError(BLOCK_REASON, 409)
