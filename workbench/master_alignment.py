"""Whole-master narration and reference-picture alignment.

Planning is read-mostly: it reuses the bounded per-slot silence analyser and
creates immutable auditions. Applying a plan publishes one new audio bundle and
one source-picture mapping in a single recoverable transaction.  It never loops,
duplicates or freezes reference footage.
"""
from array import array
import copy
import hashlib
import json
import math
import re
import shutil
import sys
import time
import uuid
import wave
import zipfile

from . import (audio_timeline, copy_export, master_audio, master_picture,
               master_structure, master_workspace, minimax_audio, production,
               service, workflow_timing)

RATE = 32000
VERSION = 'anchored-master-alignment-v2'
MIN_PICTURE_RATE = .8
AUTO_VOICE_RATE = 1.25
LAST_FRAME_TOLERANCE_SECONDS = 1 / 24 + .001


def _timed(identifier, product_id, stage, callback):
    try:
        state = production.read(identifier, product_id)
        intake_id = production.reference_intake_id(state)
    except service.DomainError:
        return callback()
    operation = None
    if intake_id:
        try:
            operation = workflow_timing.begin(intake_id, product_id, stage, actor='master_alignment')
            workflow_timing.running(intake_id, product_id, operation)
        except (service.DomainError, OSError):
            operation = None
    try:
        result = callback()
    except Exception as error:
        if operation:
            try: workflow_timing.finish(intake_id, product_id, operation, status='failed', detail=str(error))
            except (service.DomainError, OSError): pass
        raise
    if operation:
        try: workflow_timing.finish(intake_id, product_id, operation)
        except (service.DomainError, OSError): pass
    return result
MAX_VOICE_RATE = 1.5
HISTORY_NAME = 'master-alignment-history.json'
PLAN_NAME = 'master-alignment-plan.json'
APPLIED_NAME = 'master-alignment.json'
SNAPSHOT_NAMES = ('state.json', 'master-policy.json', 'master-structure.json',
                  'master-picture-plan.json', APPLIED_NAME)


def _hash(value):
    return hashlib.sha256(service.json_text(value).encode('utf-8')).hexdigest()


def _root(identifier):
    return production.folder(identifier)


def _file(identifier, name):
    return service.safe_path(_root(identifier) / name, [_root(identifier)])


def _read_json(path, maximum=2_097_152):
    try:
        if path.stat().st_size > maximum:
            raise ValueError('size')
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise service.DomainError('母版自动对齐记录缺失或已损坏，请重新分析。', 409) from error


def _fingerprints(identifier):
    root = _root(identifier)
    return {name: service.file_hash(root / name) if (root / name).is_file() else None
            for name in SNAPSHOT_NAMES}


def _candidate_samples(analysis):
    return sum(row['cut_end_sample'] - row['cut_start_sample']
               for row in analysis['candidates'])


def _ceil_rate(value):
    return min(MAX_VOICE_RATE, max(1.0, math.ceil((value - 1e-9) * 20) / 20))


def _windows(slots, reference_duration):
    """Keep source order and speech onsets; inter-line action stays before speech."""
    result, cursor = [], 0.0
    for index, slot in enumerate(slots):
        start, end = slot.get('reference_start'), slot.get('reference_end')
        last = index == len(slots) - 1
        end_limit = reference_duration + (LAST_FRAME_TOLERANCE_SECONDS if last else .001)
        if (not isinstance(start, (int, float)) or not isinstance(end, (int, float))
                or not math.isfinite(start) or not math.isfinite(end)
                or start < cursor - 1e-6 or start >= reference_duration
                or end <= start or end > end_limit):
            raise service.DomainError('原句时码缺失、重叠或超出原片，请先核对该段画面锚点。', 409)
        start, end = float(start), min(float(end), reference_duration)
        stop = reference_duration if index == len(slots) - 1 else end
        result.append({'source_start': cursor, 'source_end': stop,
                       'speech_source_start': float(start), 'speech_source_end': float(end)})
        cursor = stop
    return result


def _finite_option(options, key, default, low, high):
    value = options.get(key, default)
    if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
        raise service.DomainError('对齐参数 ' + key + ' 超出允许范围。', 422)
    return float(value)


def _layout(window, audio_duration, picture_speed=1.0, offset=0.0):
    """Silence before speech is independent of silence after it; never hide gaps."""
    source_duration = window['source_end'] - window['source_start']
    lead = (window['speech_source_start'] - window['source_start']) / picture_speed + offset
    if lead < -1 / RATE:
        raise service.DomainError('口播起点不能提前到本段画面之前。', 422)
    lead_samples = max(0, round(lead * RATE))
    # Round coverage down so render never requests even a partial extra frame.
    covered = source_duration / picture_speed
    speech_limit = (window['speech_source_end'] - window['source_start']) / picture_speed
    audio_end = lead_samples / RATE + audio_duration
    trailing_samples = max(0, round(covered * RATE) - lead_samples - round(audio_duration * RATE))
    duration = (lead_samples + round(audio_duration * RATE) + trailing_samples) / RATE
    return {'leading_padding_seconds': lead_samples / RATE,
            'trailing_padding_seconds': trailing_samples / RATE,
            'padding_seconds': (lead_samples + trailing_samples) / RATE,
            'covered_duration': covered, 'duration': duration,
            'gap_seconds': max(0.0, duration - covered),
            'speech_overrun_seconds': max(0.0, audio_end - speech_limit)}


def _active_picture_plan(identifier, product_id, base):
    plan = master_picture.get(identifier, product_id, base)
    # get() presents segments, not the persisted clips. Stale selections keep
    # their assigned IDs even when their playable segments are withheld.
    active = (plan.get('assigned_slots') or plan.get('group_media') or
              any(row.get('segments') or row.get('clips') for row in plan.get('slots', [])))
    if active:
        raise service.DomainError('当前已有人工或替换画面安排；原片整条对齐与原生工程导出暂不支持该画面方案，现有安排已保留。', 409)
    return plan


def _structure_base(identifier, product_id):
    base = master_workspace.get(identifier, product_id)
    current = master_structure.enrich(identifier, product_id, base)
    if current.get('stale') or current['master_structure'].get('stale'):
        raise service.DomainError('母版文案、口播或原片绑定已变化，请先刷新后再自动对齐。', 409)
    if not current['audio'].get('ready') or not current['reference'].get('available'):
        raise service.DomainError('自动对齐需要当前口播和完整原片都已就绪。', 409)
    if current['master_structure'].get('insertions') or current['master_structure'].get('picture_groups'):
        raise service.DomainError('当前已有人工母版结构；为保护已确认剧情，本次不会覆盖，请先另存后再自动对齐。', 409)
    return current


def _base(identifier, product_id):
    current = _structure_base(identifier, product_id)
    _active_picture_plan(identifier, product_id, current)
    return current


def _original_row(identifier, product_id, slot, window):
    _, _, path, count, _ = master_audio._source(identifier, product_id, slot['id'])
    row = dict(window, id=slot['id'], speaker=slot.get('speaker', ''), language='th', source_duration=window['source_end'] - window['source_start'],
               original_audio_duration=count / RATE, trimmed_audio_duration=count / RATE,
               preview_id=None, preview_sha256=service.file_hash(path), preview_samples=count,
               preview_duration=count / RATE, voice_speed=1.0, picture_speed=1.0,
               audio_offset_seconds=0.0, candidate_ids=[], removed_seconds=0.0,
               status='pending', mode='original', review_status='pending', auditioned=False,
               requires_audition=False, boundary_shift_seconds=0.0,
               message='尚未处理；保留原片开口锚点和原口播。')
    row.update(_layout(window, count / RATE))
    return row


def _plan_row(identifier, product_id, slot, window, mode, options, previous=None):
    analysis = master_audio.get(identifier, product_id, slot['id'])
    candidates = options.get('candidate_ids', [row['id'] for row in analysis['candidates']])
    if (not isinstance(candidates, list) or len(candidates) != len(set(candidates))
            or any(key not in {row['id'] for row in analysis['candidates']} for key in candidates)):
        raise service.DomainError('气口候选已变化，请重新分析本段。', 409)
    removed = sum(row['cut_end_sample'] - row['cut_start_sample']
                  for row in analysis['candidates'] if row['id'] in candidates)
    trimmed = (analysis['source_samples'] - removed) / RATE
    offset = _finite_option(options, 'audio_offset_seconds', 0.0, -2, 2)
    available = window['speech_source_end'] - window['speech_source_start']
    if mode == 'silence':
        # This control changes only silence selection. Existing manual timing
        # and speeds survive; an untouched row remains at 1x.
        requested = (previous or {}).get('voice_speed', 1.0)
        picture = (previous or {}).get('picture_speed', 1.0)
        offset = (previous or {}).get('audio_offset_seconds', 0.0)
    else:
        requested = _finite_option(options, 'voice_speed', _ceil_rate(trimmed / max(available - offset, 1 / RATE)), 1, MAX_VOICE_RATE)
        picture = _finite_option(options, 'picture_speed', 1.0, MIN_PICTURE_RATE, 1)
    preview = master_audio.preview(identifier, product_id, slot['id'], {
        'source_signature': analysis['source_signature'], 'candidate_ids': candidates,
        'speed': requested}, max_speed=MAX_VOICE_RATE)
    if mode != 'silence' and 'picture_speed' not in options:
        # Voice acceleration has already been attempted. Slow footage only
        # for the remaining difference, respecting the hard floor even red.
        picture = max(MIN_PICTURE_RATE, min(1.0, available / max(preview['duration'] + offset, 1 / RATE)))
    layout = _layout(window, preview['duration'], picture, offset)
    blocked = max(layout['gap_seconds'], layout['speech_overrun_seconds']) > 1 / RATE
    status = 'red' if blocked else ('yellow' if requested > AUTO_VOICE_RATE or picture < .999999 else 'green')
    row = dict(window, id=slot['id'], speaker=slot.get('speaker', ''), language='th', source_duration=window['source_end'] - window['source_start'],
               original_audio_duration=analysis['source_duration'], trimmed_audio_duration=trimmed,
               preview_id=preview['preview_id'], preview_sha256=preview['audio_sha256'],
               preview_duration=preview['duration'], preview_samples=preview['total_samples'],
               voice_speed=requested, picture_speed=picture, audio_offset_seconds=offset,
               removed_seconds=preview['removed_samples'] / RATE,
               candidate_ids=preview['options']['candidate_ids'], status=status, mode=mode,
               review_status='pending', auditioned=False, requires_audition=requested > AUTO_VOICE_RATE,
               boundary_shift_seconds=0.0,
               message=('达到1.5倍口播、0.8倍画面限制仍有未解决差值，请逐段核对。' if blocked else
                        '请试听确认起句、停顿和动作对应；高于1.25倍须明确确认后采用。'))
    row.update(layout)
    return row


def _compatible(value, base, identifier, product_id):
    return bool(value and value.get('version') == VERSION
                and value.get('production_id') == identifier and value.get('product_id') == product_id
                and value.get('source_signature') == base.get('audio_signature')
                and value.get('document_digest') == base.get('document_digest')
                and value.get('reference') == master_workspace.reference_binding(base['reference']))


def _reflow(value):
    cursor = 0
    for row in value['slots']:
        count = row['preview_samples'] + round(row['padding_seconds'] * RATE)
        lead = round(row['leading_padding_seconds'] * RATE)
        row.update(start=cursor / RATE, end=(cursor + count) / RATE, duration=count / RATE,
                   start_sample=cursor, end_sample=cursor + count,
                   speech_start_sample=cursor + lead,
                   speech_end_sample=cursor + lead + row['preview_samples'],
                   speech_start=(cursor + lead) / RATE,
                   speech_end=(cursor + lead + row['preview_samples']) / RATE)
        cursor += count
    rows = value['slots']
    counts = {name: sum(row['status'] == name for row in rows) for name in ('green', 'yellow', 'red', 'pending')}
    confirmed = sum(row.get('review_status') == 'confirmed' for row in rows)
    value['summary'] = dict(total=len(rows), **counts, confirmed=confirmed,
        source_duration=value['reference']['duration'], before_audio_duration=value['before_audio_duration'],
        removed_seconds=sum(row['removed_seconds'] for row in rows),
        padding_seconds=sum(row['padding_seconds'] for row in rows),
        gap_seconds=sum(row['gap_seconds'] for row in rows),
        speech_overrun_seconds=sum(row['speech_overrun_seconds'] for row in rows), after_duration=cursor / RATE)
    value['status'] = 'ready' if confirmed == len(rows) and not counts['red'] and not counts['pending'] else 'blocked' if counts['red'] else 'review'
    value['blocker'] = next(({'slot_id': row['id'], 'message': row['message']} for row in rows if row['status'] == 'red'), None)
    return value


def _history_value(identifier):
    path = _file(identifier, HISTORY_NAME)
    return _read_json(path) if path.is_file() else {'events': [], 'cursor': 0}


def _history_flags(identifier):
    value = _history_value(identifier)
    return {'can_undo': value['cursor'] > 0, 'can_redo': value['cursor'] < len(value['events'])}


def _publish_plan(identifier, previous, value, previous_history, updated_history):
    """Publish plan plus cursor; on a failed second write restore only our writes."""
    plan_path, history_path = _file(identifier, PLAN_NAME), _file(identifier, HISTORY_NAME)
    directory = _root(identifier) / 'alignment-plan-transactions' / uuid.uuid4().hex
    directory.mkdir(parents=True)
    journal = {'status': 'prepared', 'before': {PLAN_NAME: previous, HISTORY_NAME: previous_history},
               'after': {PLAN_NAME: value, HISTORY_NAME: updated_history}}
    service.atomic_json(directory / 'operation.json', journal)
    try:
        if value is None: plan_path.unlink(missing_ok=True)
        else: service.atomic_json(plan_path, value)
        service.atomic_json(history_path, updated_history)
        journal['status'] = 'committed'
        service.atomic_json(directory / 'operation.json', journal)
    except Exception:
        actual = _read_json(plan_path) if plan_path.is_file() else None
        if _hash(actual) == _hash(value):
            if previous is None: plan_path.unlink(missing_ok=True)
            else: service.atomic_json(plan_path, previous)
        # atomic_json may have completed before a surrounding failure; keep
        # both files on the same side while refusing to clobber another edit.
        actual_history = _read_json(history_path) if history_path.is_file() else None
        if actual_history is not None and _hash(actual_history) == _hash(updated_history):
            service.atomic_json(history_path, previous_history)
        journal['status'] = 'rolled_back'
        service.atomic_json(directory / 'operation.json', journal)
        raise


def _recover_plan_transaction(directory, journal):
    root = directory.parent.parent
    # Validate the complete set before recovering either file. Unknown changes
    # mean a user/another writer has intervened and must remain untouched.
    for name in (PLAN_NAME, HISTORY_NAME):
        target = root / name
        current = _read_json(target) if target.is_file() else (None if name == PLAN_NAME else {'events': [], 'cursor': 0})
        if _hash(current) not in {_hash(journal['before'][name]), _hash(journal['after'][name])}:
            raise service.DomainError('对齐历史恢复发现其他修改，已保留当前内容。', 409)
    for name in (PLAN_NAME, HISTORY_NAME):
        target, value = root / name, journal['before'][name]
        if value is None: target.unlink(missing_ok=True)
        else: service.atomic_json(target, value)
    journal['status'] = 'rolled_back'
    service.atomic_json(directory / 'operation.json', journal)


def _save_plan(identifier, value, actor='local', kind='plan', slot_id=None):
    """A history entry is one coherent plan edit; cached media remain immutable."""
    previous = _read_json(_file(identifier, PLAN_NAME)) if _file(identifier, PLAN_NAME).is_file() else None
    history_value = _history_value(identifier)
    previous_history = copy.deepcopy(history_value)
    recorded_before = previous
    # New source identity starts a new undo chain, never revives stale audio.
    if previous and (previous.get('version') != VERSION or previous.get('source_signature') != value['source_signature']):
        history_value = {'events': [], 'cursor': 0}
        recorded_before = None
    events = history_value['events'][:history_value['cursor']]
    if (kind == 'confirm' and events and events[-1].get('kind') == 'audition'
            and events[-1].get('slot_id') == slot_id and events[-1]['after_hash'] == _hash(previous)):
        earlier = _root(identifier) / 'alignment-plan-history' / events[-1]['id'] / 'before.json'
        recorded_before = _read_json(earlier)
        if _hash(recorded_before) != events[-1]['before_hash']:
            raise service.DomainError('试听历史校验失败，请刷新后重试。', 409)
        events = events[:-1]
    operation_id = uuid.uuid4().hex
    directory = _root(identifier) / 'alignment-plan-history' / operation_id
    directory.mkdir(parents=True)
    service.atomic_json(directory / 'before.json', recorded_before)
    service.atomic_json(directory / 'after.json', value)
    event = {'id': operation_id, 'kind': kind, 'slot_id': slot_id, 'actor': actor, 'created': time.time(),
             'before_hash': _hash(recorded_before), 'after_hash': _hash(value)}
    events += [event]
    _publish_plan(identifier, previous, value, previous_history, {'events': events, 'cursor': len(events)})


def plan(identifier, product_id, slot_id=None, mode='align', options=None, expected_plan_id=None):
    return _timed(identifier, product_id, 'process',
                  lambda: _plan_impl(identifier, product_id, slot_id, mode, options, expected_plan_id))


def _plan_impl(identifier, product_id, slot_id=None, mode='align', options=None, expected_plan_id=None):
    """Prepare only requested rows, retaining confirmed neighbours and source onsets."""
    if mode not in ('align', 'silence') or (options is not None and not isinstance(options, dict)):
        raise service.DomainError('对齐操作无效。', 422)
    options = options or {}
    if set(options) - {'voice_speed', 'picture_speed', 'audio_offset_seconds', 'candidate_ids'}:
        raise service.DomainError('存在不支持的对齐参数。', 422)
    with master_audio.LOCK, production.LOCK:
        base = _base(identifier, product_id)
        applied = read(identifier, product_id)
        if applied and applied.get('audio_signature') == base['audio_signature']:
            raise service.DomainError('请先撤销已应用的整条对齐，再调整原始口播，避免重复加速。', 409)
        slots = base['slots']
        if slot_id is not None and slot_id not in {row['id'] for row in slots}:
            raise service.DomainError('对齐片段不属于当前母版。', 404)
        windows = _windows(slots, float(base['reference']['duration']))
        old = _read_json(_file(identifier, PLAN_NAME)) if _file(identifier, PLAN_NAME).is_file() else None
        current_edit_id = old.get('plan_id') if old and old.get('version') == VERSION else None
        if expected_plan_id is not None and current_edit_id != (expected_plan_id or None):
            raise service.DomainError('对齐方案已被其他页面修改，请刷新后重新操作。', 409)
        old_rows = {row['id']: row for row in old['slots']} if _compatible(old, base, identifier, product_id) else {}
        planned = []
        for slot, window in zip(slots, windows):
            previous = old_rows.get(slot['id'])
            selected = slot_id == slot['id'] or (slot_id is None and (previous or {}).get('review_status') != 'confirmed')
            if selected:
                row = _plan_row(identifier, product_id, slot, window, mode, options, previous)
            else:
                row = copy.deepcopy(previous) if previous else _original_row(identifier, product_id, slot, window)
            planned.append(row)
        value = {'schema': 2, 'version': VERSION, 'production_id': identifier, 'product_id': product_id,
                 'source_signature': base['audio_signature'], 'document_digest': base['document_digest'],
                 'reference': master_workspace.reference_binding(base['reference']),
                 'before_audio_duration': base['audio']['duration'], 'created': time.time(), 'slots': planned}
        _reflow(value)
        value['plan_id'] = _hash(value)
        value['preview_url'] = ('/api/browser/production/' + identifier + '/master/alignment/plans/'
                                + value['plan_id'] + '/preview.wav?product_id=' + product_id)
        path = _build_plan_preview(identifier, product_id, value)
        value['preview_sha256'] = service.file_hash(path)
        value['waveform'] = _waveform(path)
        _save_plan(identifier, value)
        return value


def _waveform(path, bins=1600):
    # Streaming peaks keep long previews bounded and represent real padded PCM.
    with wave.open(str(path), 'rb') as stream:
        count = stream.getnframes()
        size = max(1, math.ceil(count / bins))
        result = []
        while True:
            pcm = stream.readframes(size)
            if not pcm: break
            values = array('h', pcm)
            if sys.byteorder != 'little': values.byteswap()
            result.append(round(max(abs(item) for item in values) / 32768, 6))
        return result


def review(identifier, product_id, plan_id, slot_id, action, actor):
    if action not in ('audition', 'confirm'):
        raise service.DomainError('对齐验收操作无效。', 422)
    with master_audio.LOCK, production.LOCK:
        value = _read_plan(identifier, product_id, plan_id, allow_blocked=True)
        if not _compatible(value, _base(identifier, product_id), identifier, product_id):
            raise service.DomainError('口播、文案或原片已变化，请重新分析。', 409)
        row = next((row for row in value['slots'] if row['id'] == slot_id), None)
        if not row or row['status'] in ('pending', 'red'):
            raise service.DomainError('本段尚有未解决差值或未处理，不能确认。', 409)
        source = _row_source(identifier, product_id, row)
        if service.file_hash(source) != row['preview_sha256']:
            raise service.DomainError('本段试听音频已变化，请重新分析。', 409)
        binding = _hash({key: row[key] for key in ('preview_id', 'preview_sha256', 'voice_speed',
                                                  'picture_speed', 'audio_offset_seconds', 'candidate_ids')})
        if action == 'audition':
            row.update(auditioned=True, audition_binding=binding, audition_actor=actor)
        elif not row.get('auditioned') or row.get('audition_binding') != binding:
            raise service.DomainError('请先完整试听当前参数，再确认本段。', 409)
        else:
            row.update(review_status='confirmed', confirmed_at=time.time(), confirmed_actor=actor)
        _reflow(value)
        _save_plan(identifier, value, actor, action, slot_id)
        return {'plan': value, 'history': _history_flags(identifier)}


def review_batch(identifier, product_id, plan_id, slot_ids, auditioned_slot_ids, actor):
    """Explicitly accept a heard selection in one reversible, validated write.

    Client playback receipts have the same trust boundary as review(action='audition').
    Never infer that an unplayed member of a selection has been auditioned.
    """
    if (not slot_ids or len(slot_ids) > 500 or len(set(slot_ids)) != len(slot_ids)
            or len(set(auditioned_slot_ids)) != len(auditioned_slot_ids)
            or not set(auditioned_slot_ids) <= set(slot_ids)):
        raise service.DomainError('批量确认片段选择无效。', 422)
    with master_audio.LOCK, production.LOCK:
        value = _read_plan(identifier, product_id, plan_id, allow_blocked=True)
        if not _compatible(value, _base(identifier, product_id), identifier, product_id):
            raise service.DomainError('口播、文案或原片已变化，请重新分析。', 409)
        rows = {row['id']: row for row in value['slots']}
        checked = []
        for slot_id in slot_ids:
            row = rows.get(slot_id)
            if not row or row['status'] in ('pending', 'red') or row.get('gap_seconds', 0) > .03:
                raise service.DomainError(f'{slot_id} 尚有未解决差值或未处理，不能批量确认。', 409)
            source = _row_source(identifier, product_id, row)
            if service.file_hash(source) != row['preview_sha256']:
                raise service.DomainError(f'{slot_id} 试听音频已变化，请重新分析。', 409)
            binding = _hash({key: row[key] for key in ('preview_id', 'preview_sha256', 'voice_speed',
                                                      'picture_speed', 'audio_offset_seconds', 'candidate_ids')})
            if slot_id not in auditioned_slot_ids and (not row.get('auditioned') or row.get('audition_binding') != binding):
                raise service.DomainError(f'{slot_id} 请先完整试听当前参数，再确认。', 409)
            checked.append((row, binding))
        # Validation of every member precedes any persistent change.
        for row, binding in checked:
            row.update(auditioned=True, audition_binding=binding, audition_actor=actor,
                       review_status='confirmed', confirmed_at=time.time(), confirmed_actor=actor)
        _reflow(value)
        _save_plan(identifier, value, actor, 'confirm_batch', list(slot_ids))
        return {'plan': value, 'history': _history_flags(identifier)}


def history(identifier, product_id, direction, actor, expected_plan_id=None):
    if direction not in ('undo', 'redo'):
        raise service.DomainError('撤销/恢复操作无效。', 422)
    with master_audio.LOCK, production.LOCK:
        base = _base(identifier, product_id)
        current = _read_json(_file(identifier, PLAN_NAME)) if _file(identifier, PLAN_NAME).is_file() else None
        if expected_plan_id is not None and (current or {}).get('plan_id') != expected_plan_id:
            raise service.DomainError('对齐方案已变化，请刷新后撤销/恢复。', 409)
        record = _history_value(identifier)
        index = record['cursor'] - 1 if direction == 'undo' else record['cursor']
        if not 0 <= index < len(record['events']):
            raise service.DomainError('没有可撤销/恢复的对齐操作。', 409)
        event = record['events'][index]
        expected_hash = event['after_hash'] if direction == 'undo' else event['before_hash']
        if _hash(current) != expected_hash:
            raise service.DomainError('当前方案已有其他修改，已停止撤销/恢复。', 409)
        directory = service.safe_path(_root(identifier) / 'alignment-plan-history' / event['id'], [_root(identifier)])
        target = _read_json(directory / ('before.json' if direction == 'undo' else 'after.json'))
        target_hash = event['before_hash'] if direction == 'undo' else event['after_hash']
        if _hash(target) != target_hash or (target and not _compatible(target, base, identifier, product_id)):
            raise service.DomainError('历史方案与当前音轨不匹配，已停止恢复。', 409)
        previous_record = copy.deepcopy(record)
        record['cursor'] += -1 if direction == 'undo' else 1
        _publish_plan(identifier, current, target, previous_record, record)
        return {'plan': target, 'history': _history_flags(identifier)}


def _row_source(identifier, product_id, row):
    if row.get('candidate_adoption_preview'):
        from . import candidate_adoption
        return candidate_adoption.preview_source(identifier, product_id, row)
    if row.get('preview_id'):
        return master_audio.artifact(identifier, product_id, row['id'], row['preview_id'])
    return master_audio._source(identifier, product_id, row['id'])[2]


def _read_plan(identifier, product_id, plan_id=None, allow_blocked=False):
    value = _read_json(_file(identifier, PLAN_NAME))
    if value.get('version') != VERSION:
        raise service.DomainError('旧对齐方案未保留起句锚点，请重新分析本段。', 409)
    if value.get('production_id') != identifier or value.get('product_id') != product_id:
        raise service.DomainError('自动对齐方案不属于当前产品。', 409)
    if plan_id is not None and value.get('plan_id') != plan_id:
        raise service.DomainError('自动对齐方案已更新，请刷新后再应用。', 409)
    if not allow_blocked and (value.get('status') != 'ready' or value['summary'].get('red')
                             or any(row.get('review_status') != 'confirmed' for row in value['slots'])):
        raise service.DomainError('请先逐段试听确认并解决全部差值，再应用整条母版。', 409)
    if any(not MIN_PICTURE_RATE <= row.get('picture_speed', 0) <= 1
           or not 1 <= row.get('voice_speed', 0) <= MAX_VOICE_RATE for row in value['slots']):
        raise service.DomainError('对齐速度超出允许范围，请重新分析。', 409)
    return value


def _write_wav(path, pcm):
    with wave.open(str(path), 'wb') as stream:
        stream.setnchannels(1); stream.setsampwidth(2); stream.setframerate(RATE); stream.writeframes(pcm)


def _copy_with_padding(source, destination, padding_samples, leading_samples=0):
    with wave.open(str(source), 'rb') as stream:
        if (stream.getnchannels(), stream.getsampwidth(), stream.getframerate()) != (1, 2, RATE):
            raise service.DomainError('处理后口播格式不正确。', 409)
        pcm = stream.readframes(stream.getnframes())
    _write_wav(destination, b'\x00\x00' * leading_samples + pcm + b'\x00\x00' * padding_samples)


def _plan_directory(identifier, plan_id):
    if not isinstance(plan_id, str) or not re.fullmatch(r'[a-f0-9]{64}', plan_id):
        raise service.DomainError('自动对齐方案编号无效。', 422)
    return service.safe_path(_root(identifier) / 'alignment-previews' / plan_id[:24], [_root(identifier)])


def _build_plan_preview(identifier, product_id, plan_value):
    directory = _plan_directory(identifier, plan_value['plan_id'])
    target = directory / 'preview.wav'
    if target.is_file():
        try:
            expected = sum(row['preview_samples'] + round(row['padding_seconds'] * RATE) for row in plan_value['slots'])
            if audio_timeline.samples(target) == expected:
                return target
        except service.DomainError:
            pass
    directory.mkdir(parents=True, exist_ok=True)
    paths = []
    for item in plan_value['slots']:
        source = _row_source(identifier, product_id, item)
        if service.file_hash(source) != item['preview_sha256']:
            raise service.DomainError('分段音频已变化，请重新分析。', 409)
        path = directory / (item['id'] + '.wav')
        _copy_with_padding(source, path, max(0, round(item['trailing_padding_seconds'] * RATE)),
                           max(0, round(item['leading_padding_seconds'] * RATE)))
        paths.append(path)
    minimax_audio.combine(paths, target)
    if audio_timeline.samples(target) != sum(audio_timeline.samples(path) for path in paths):
        raise service.DomainError('整片对齐试听生成不完整。', 409)
    return target


def artifact(identifier, product_id, plan_id):
    value = _read_plan(identifier, product_id, plan_id, allow_blocked=True)
    target = _plan_directory(identifier, plan_id) / 'preview.wav'
    if not target.is_file():
        target = _build_plan_preview(identifier, product_id, value)
    expected = sum(row['preview_samples'] + round(row['padding_seconds'] * RATE) for row in value['slots'])
    if audio_timeline.samples(target) != expected:
        raise service.DomainError('整片对齐试听已变化，请重新分析。', 409)
    if value.get('preview_sha256') and service.file_hash(target) != value['preview_sha256']:
        raise service.DomainError('整片对齐试听内容已变化，请重新分析。', 409)
    return target


def _bundle(state, current_root, project, plan_value, destination):
    destination.mkdir(parents=True, exist_ok=False)
    paths, slots = [], []
    indexed = {row['id']: row for row in plan_value['slots']}
    for original in project['slots']:
        item = indexed[original['id']]
        source = _row_source(state['id'], state['product_id'], item)
        if service.file_hash(source) != item['preview_sha256']:
            raise service.DomainError('整条方案的处理后口播已变化，请重新分析。', 409)
        target = destination / (original['id'] + '.wav')
        _copy_with_padding(source, target, max(0, round(item['trailing_padding_seconds'] * RATE)),
                           max(0, round(item['leading_padding_seconds'] * RATE)))
        paths.append(target)
    times = minimax_audio.combine(paths, destination / 'voiceover.wav')
    for original, path, (start, end) in zip(project['slots'], paths, times):
        slot = copy.deepcopy(original)
        item = indexed[original['id']]
        slot.update(voice=path.name, start=start, end=end,
                    speech_start=item['speech_start'], speech_end=item['speech_end'],
                    speech_start_sample=item['speech_start_sample'], speech_end_sample=item['speech_end_sample'])
        slots.append(slot)
    for language in ('zh', 'th'):
        cues = [f'{number}\r\n{copy_export.timestamp(slot["speech_start"])} --> {copy_export.timestamp(slot["speech_end"])}\r\n'
                + copy_export.lines(slot[language]) for number, slot in enumerate(slots, 1)]
        (destination / (language + '.srt')).write_bytes(('\r\n\r\n'.join(cues) + '\r\n\r\n').encode('utf-8'))
    result = {'kind': 'batch-render-input', 'framework': state['saved'], 'audio': 'voiceover.wav',
              'subtitles': {'zh': 'zh.srt', 'th': 'th.srt'}, 'slots': slots,
              'render_ready': False, 'capcut_project_generated': False,
              'blockers': ['整条母版已完成机械音画对齐，仍需播放验收语义、动作和听感。']}
    audio_timeline.seal(state, destination, result, 'whole_master_alignment')
    service.atomic_json(destination / 'production-project.json', result)
    with zipfile.ZipFile(destination / 'production-package.zip', 'w', zipfile.ZIP_DEFLATED) as archive:
        for path in [*paths, *(destination / name for name in ('voiceover.wav', 'zh.srt', 'th.srt', 'production-project.json'))]:
            archive.write(path, path.name)
    return result, _hash(result)


def _restore_files(directory, operation):
    root = directory.parent.parent
    actual = {name: service.file_hash(root / name) if (root / name).is_file() else None for name in SNAPSHOT_NAMES}
    for name in SNAPSHOT_NAMES:
        if actual[name] not in (operation['before_hashes'][name], operation.get('after_hashes', {}).get(name)):
            raise service.DomainError('自动对齐后已有其他修改，已停止恢复以保护新内容。', 409)
        before = operation['before_hashes'][name]
        if before is not None and service.file_hash(directory / 'before' / name) != before:
            raise service.DomainError('自动对齐恢复备份校验失败。', 409)
    for name in SNAPSHOT_NAMES:
        target = root / name
        before = operation['before_hashes'][name]
        if before is None:
            if target.exists(): target.unlink()
        else:
            source = directory / 'before' / name
            temporary = target.with_name(target.name + '.' + uuid.uuid4().hex + '.rollback')
            shutil.copyfile(source, temporary); temporary.replace(target)
    operation['status'] = 'rolled_back'
    service.atomic_json(directory / 'operation.json', operation)


def apply(identifier, product_id, plan_id, actor):
    return _timed(identifier, product_id, 'alignment',
                  lambda: _apply_impl(identifier, product_id, plan_id, actor))


def _apply_impl(identifier, product_id, plan_id, actor):
    if not isinstance(plan_id, str) or not re.fullmatch(r'[a-f0-9]{64}', plan_id):
        raise service.DomainError('自动对齐方案编号无效。', 422)
    with master_audio.LOCK, production.LOCK:
        plan_value = _read_plan(identifier, product_id, plan_id)
        base = _base(identifier, product_id)
        if not _compatible(plan_value, base, identifier, product_id):
            raise service.DomainError('文案、原片或口播已变化，请重新分析。', 409)
        state, current_root, project, signature = audio_timeline.load(identifier, product_id)
        if signature != plan_value['source_signature'] or base['document_digest'] != plan_value['document_digest']:
            raise service.DomainError('口播或文案已变化，请重新执行整条分析。', 409)
        operation_id, bundle_id = uuid.uuid4().hex, uuid.uuid4().hex
        directory = _root(identifier) / 'alignment-edits' / operation_id
        directory.mkdir(parents=True)
        before_hashes = _fingerprints(identifier)
        for name, fingerprint in before_hashes.items():
            if fingerprint:
                (directory / 'before').mkdir(exist_ok=True)
                shutil.copyfile(_root(identifier) / name, directory / 'before' / name)
        destination = _root(identifier) / 'audio-bundles' / bundle_id
        new_project, new_signature = _bundle(state, current_root, project, plan_value, destination)
        now = time.time()
        applied_slots, cursor = [], 0
        for item, audio_slot in zip(plan_value['slots'], new_project['slots']):
            duration = (audio_slot['end_sample'] - audio_slot['start_sample']) / RATE
            applied_slots.append(copy.deepcopy(item) | {'start': cursor / RATE,
                'end': (cursor + audio_slot['end_sample'] - audio_slot['start_sample']) / RATE,
                'duration': duration})
            cursor += audio_slot['end_sample'] - audio_slot['start_sample']
        alignment = {'schema': 1, 'version': VERSION, 'production_id': identifier,
                     'product_id': product_id, 'operation_id': operation_id, 'plan_id': plan_id,
                     'document_digest': plan_value['document_digest'], 'audio_signature': new_signature,
                     'source_audio_signature': signature, 'reference': plan_value['reference'],
                     'slots': applied_slots, 'created': now, 'actor': actor,
                     'summary': copy.deepcopy(plan_value['summary']) | {'after_duration': cursor / RATE,
                         'gap_slots': 0, 'gap_seconds': 0, 'applied': True}}
        records = {APPLIED_NAME: alignment}
        state = copy.deepcopy(state)
        state.update(audio_bundle=bundle_id, voice_revision=state.get('voice_revision', 0) + 1,
                     stage='audio_ready', message='整条口播已减去安全气口并与原片逐段对齐；请播放整片验收。')
        state.pop('audio_edit_reviews', None)
        records['state.json'] = state
        if before_hashes['master-policy.json']:
            policy = _read_json(_root(identifier) / 'master-policy.json')
            policy.update(audio_signature=new_signature, revision=policy['revision'] + 1, updated=now, actor=actor)
            records['master-policy.json'] = policy
        if before_hashes['master-structure.json']:
            structure = _read_json(_root(identifier) / 'master-structure.json')
            structure.update(audio_signature=new_signature, revision=structure['revision'] + 1, updated=now, actor=actor)
            records['master-structure.json'] = structure
        if before_hashes['master-picture-plan.json']:
            picture = _read_json(_root(identifier) / 'master-picture-plan.json')
            if any(row.get('clips') for row in picture.get('slots', [])):
                raise service.DomainError('画面方案在分析后发生变化，本次自动对齐未应用。', 409)
            picture['bindings'].update(audio_signature=new_signature, master_signature=new_signature)
            picture.update(revision=picture['revision'] + 1, updated=now, actor=actor)
            unsigned = {key: value for key, value in picture.items() if key != 'signature'}
            picture['signature'] = _hash(unsigned)
            records['master-picture-plan.json'] = picture
        after_hashes = {name: _hash(records[name]) if name in records else before_hashes[name]
                        for name in SNAPSHOT_NAMES}
        operation = {'schema': 1, 'id': operation_id, 'production_id': identifier,
                     'product_id': product_id, 'kind': 'whole_master_alignment', 'status': 'prepared',
                     'created': now, 'actor': actor, 'plan_id': plan_id,
                     'plan_hash': _hash(plan_value),
                     'before_signature': signature, 'after_signature': new_signature,
                     'before_hashes': before_hashes, 'after_hashes': after_hashes,
                     'result': {'operation_id': operation_id, 'audio_signature': new_signature,
                                'plan_id': plan_id, 'summary': alignment['summary']}}
        if _fingerprints(identifier) != before_hashes or audio_timeline.load(identifier, product_id)[3] != signature:
            raise service.DomainError('应用期间母版发生变化，本次自动对齐未提交。', 409)
        service.atomic_json(directory / 'operation.json', operation)
        try:
            for name in SNAPSHOT_NAMES:
                if name in records:
                    service.atomic_json(_root(identifier) / name, records[name])
            (directory / 'after').mkdir(exist_ok=True)
            for name in SNAPSHOT_NAMES:
                if (_root(identifier) / name).is_file():
                    shutil.copyfile(_root(identifier) / name, directory / 'after' / name)
            _, _, loaded, verified_signature = audio_timeline.load(identifier, product_id)
            if verified_signature != new_signature or loaded['total_samples'] != cursor:
                raise service.DomainError('整条对齐音轨校验失败，已恢复原版本。', 409)
            confirmed = read(identifier, product_id)
            if not confirmed or confirmed['audio_signature'] != new_signature:
                raise service.DomainError('整条画面对齐映射校验失败，已恢复原版本。', 409)
            operation['status'] = 'committed'
            service.atomic_json(directory / 'operation.json', operation)
        except Exception:
            _restore_files(directory, operation)
            raise
        return operation['result']


def read(identifier, product_id):
    production.read(identifier, product_id)
    target = _file(identifier, APPLIED_NAME)
    if not target.is_file():
        return None
    value = _read_json(target)
    if value.get('production_id') != identifier or value.get('product_id') != product_id:
        raise service.DomainError('母版自动对齐记录不属于当前产品。', 409)
    return value


def status(identifier, product_id):
    applied = read(identifier, product_id)
    plan_value = None
    if _file(identifier, PLAN_NAME).is_file():
        try:
            candidate = _read_json(_file(identifier, PLAN_NAME))
            if candidate.get('version') == VERSION: plan_value = candidate
        except service.DomainError: pass
    redo_id = None
    for path in sorted((_root(identifier) / 'alignment-edits').glob('*/operation.json'), reverse=True):
        try:
            operation = _read_json(path)
            if (operation.get('status') == 'rolled_back' and operation.get('restore_actor')
                    and operation.get('before_hashes') == _fingerprints(identifier)
                    and operation.get('plan_hash') == _hash(plan_value)
                    and (path.parent / 'after').is_dir()):
                redo_id = operation['id']; break
        except service.DomainError: continue
    return {'applied': applied, 'plan': plan_value, 'history': _history_flags(identifier),
            'redo_operation_id': redo_id,
            'confirmed_adjustments': [{'slot_id': row['id'], 'voice_speed': row['voice_speed'],
                'picture_speed': row['picture_speed'], 'audio_offset_seconds': row['audio_offset_seconds'],
                'candidate_ids': row['candidate_ids'], 'removed_seconds': row['removed_seconds'],
                'speaker': row.get('speaker', ''), 'language': row.get('language', 'th')}
                for row in (plan_value or {}).get('slots', [])
                if row.get('review_status') == 'confirmed']}


def enrich(identifier, product_id, base):
    value = read(identifier, product_id)
    current = status(identifier, product_id)
    base['alignment'] = current | {'applied': False}
    if not value:
        return base
    reasons = []
    if value.get('document_digest') != base.get('document_digest'): reasons.append('文案已变化')
    if value.get('audio_signature') != base.get('audio_signature'): reasons.append('口播已变化')
    if value.get('reference') != master_workspace.reference_binding(base['reference']): reasons.append('原片已变化')
    base['alignment'].update(applied=not reasons, stale=bool(reasons), stale_reasons=reasons,
                             operation_id=value.get('operation_id'), summary=value.get('summary', {}),
                             slots=copy.deepcopy(value.get('slots', [])))
    if reasons:
        return base
    indexed = {row['id']: row for row in value['slots']}
    for slot in [*base['slots'], *base.get('timeline', [])]:
        if slot['id'] not in indexed: continue
        item = indexed[slot['id']]
        slot.update(master_reference_start=item['source_start'], master_reference_end=item['source_end'],
                    master_covered_duration=min(item['duration'], item.get('covered_duration', item['duration'])),
                    master_gap_duration=item.get('gap_seconds', 0),
                    master_excess_duration=0, picture_playback_rate=item['picture_speed'],
                    alignment=copy.deepcopy(item))
        for key in ('speech_start_sample', 'speech_end_sample', 'speech_start', 'speech_end'):
            if key in item: slot[key] = item[key]
    base['master_summary'].update(duration=base['master_audio']['duration'], gap_slots=0, gap_seconds=0,
                                  aligned_slots=len(value['slots']))
    base['alignment']['applied'] = True
    base['playback_rule'] = '按已逐段试听确认的方案播放：口播最高1.5倍，原片画面最低0.8倍，保留原片开口锚点和无台词动作。'
    return base


def restore(identifier, product_id, operation_id, actor):
    if not isinstance(operation_id, str) or not re.fullmatch(r'[a-f0-9]{32}', operation_id):
        raise service.DomainError('自动对齐操作记录编号无效。', 422)
    with master_audio.LOCK, production.LOCK:
        directory = service.safe_path(_root(identifier) / 'alignment-edits' / operation_id, [_root(identifier)])
        operation = _read_json(directory / 'operation.json')
        if (operation.get('production_id'), operation.get('product_id'), operation.get('id')) != (identifier, product_id, operation_id):
            raise service.DomainError('自动对齐操作记录不属于当前产品。', 409)
        if operation.get('status') != 'committed':
            raise service.DomainError('该自动对齐记录不能恢复。', 409)
        if _fingerprints(identifier) != operation.get('after_hashes'):
            raise service.DomainError('应用后已有其他修改，已停止撤销以保护当前内容。', 409)
        _restore_files(directory, operation)
        operation['restore_actor'] = actor; operation['restored'] = time.time()
        service.atomic_json(directory / 'operation.json', operation)
        return {'operation_id': operation_id, 'restored': True}


def redo(identifier, product_id, operation_id, actor):
    if not isinstance(operation_id, str) or not re.fullmatch(r'[a-f0-9]{32}', operation_id):
        raise service.DomainError('自动对齐操作记录编号无效。', 422)
    with master_audio.LOCK, production.LOCK:
        directory = service.safe_path(_root(identifier) / 'alignment-edits' / operation_id, [_root(identifier)])
        operation = _read_json(directory / 'operation.json')
        if ((operation.get('production_id'), operation.get('product_id'), operation.get('id')) !=
                (identifier, product_id, operation_id) or operation.get('status') != 'rolled_back'
                or not operation.get('restore_actor')):
            raise service.DomainError('该操作没有可恢复的已撤销版本。', 409)
        if _fingerprints(identifier) != operation.get('before_hashes'):
            raise service.DomainError('撤销后已有其他修改，已停止恢复以保护新内容。', 409)
        current_plan = _read_json(_file(identifier, PLAN_NAME)) if _file(identifier, PLAN_NAME).is_file() else None
        if operation.get('plan_hash') != _hash(current_plan):
            raise service.DomainError('撤销后已修改对齐方案，不能恢复旧的整条应用。', 409)
        # Verify every file before writing any of them.
        for name, fingerprint in operation['after_hashes'].items():
            if fingerprint is not None and service.file_hash(directory / 'after' / name) != fingerprint:
                raise service.DomainError('恢复备份校验失败。', 409)
        operation['status'] = 'prepared'
        service.atomic_json(directory / 'operation.json', operation)
        try:
            for name, fingerprint in operation['after_hashes'].items():
                target = _root(identifier) / name
                if fingerprint is None:
                    target.unlink(missing_ok=True)
                else:
                    temporary = target.with_name(target.name + '.' + uuid.uuid4().hex + '.redo')
                    shutil.copyfile(directory / 'after' / name, temporary); temporary.replace(target)
            if _fingerprints(identifier) != operation['after_hashes']:
                raise service.DomainError('恢复结果校验失败。', 409)
            audio_timeline.load(identifier, product_id)
            operation.update(status='committed', redo_actor=actor, redone=time.time())
            service.atomic_json(directory / 'operation.json', operation)
        except Exception:
            _restore_files(directory, operation)
            raise
        return operation['result'] | {'redone': True}


def recover():
    with production.LOCK:
        for path in production.root().glob('*/alignment-plan-transactions/*/operation.json'):
            try:
                value = json.loads(path.read_text(encoding='utf-8'))
                if value.get('status') == 'prepared': _recover_plan_transaction(path.parent, value)
            except (OSError, ValueError, KeyError, TypeError, service.DomainError):
                continue
        for path in production.root().glob('*/alignment-edits/*/operation.json'):
            try:
                value = json.loads(path.read_text(encoding='utf-8'))
                if value.get('status') == 'prepared': _restore_files(path.parent, value)
            except (OSError, ValueError, KeyError, TypeError):
                continue
