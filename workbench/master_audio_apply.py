"""Adopt one owned audition as an immutable voice version, with crash rollback.

The voice bundle is immutable. Only four small production pointer/plan files are
published under production.LOCK. A prepared journal rolls an interrupted publish
back on startup; recovery refuses to overwrite unrelated edits.
"""
import copy
import hashlib
import json
import re
import shutil
import time
import uuid
import zipfile

from . import (audio_timeline, copy_export, master_audio, master_picture,
               master_structure, master_workspace, minimax_audio, production, service)

VERSION = 'single-voice-adoption-v1'
NAMES = ('state.json', 'master-policy.json', 'master-structure.json', 'master-picture-plan.json')


def _hash(value):
    return hashlib.sha256(service.json_text(value).encode('utf-8')).hexdigest()


def _hex(value, length=64):
    return isinstance(value, str) and re.fullmatch('[a-f0-9]{' + str(length) + '}', value)


def _folder(identifier, operation_id):
    if not _hex(operation_id, 32):
        raise service.DomainError('口播调整记录编号无效', 422)
    root = production.folder(identifier)
    return service.safe_path(root / 'audio-edits' / operation_id, [root])


def _read(identifier, product_id, operation_id):
    production.read(identifier, product_id)
    try:
        value = json.loads((_folder(identifier, operation_id) / 'operation.json').read_text(encoding='utf-8'))
        if (value['production_id'], value['product_id'], value['id']) != (identifier, product_id, operation_id):
            raise ValueError('ownership')
        return value
    except (OSError, KeyError, ValueError, TypeError) as error:
        raise service.DomainError('口播调整记录不存在或不属于当前产品', 409) from error


def _fingerprints(root):
    return {name: service.file_hash(root / name) if (root / name).is_file() else None for name in NAMES}


def _validate(body, *, restore=False, commit=False):
    expected = {'source_signature', 'operation_id' if restore else 'preview_id'}
    if commit:
        expected.add('impact_signature')
    if not isinstance(body, dict) or set(body) != expected:
        raise service.DomainError('口播采用请求字段无效', 422)
    for key in expected:
        if not _hex(body[key], 32 if key == 'operation_id' else 64):
            raise service.DomainError('请刷新口播版本及影响说明后操作', 422)


def _context(identifier, product_id, slot_id, body, *, restore=False):
    state, root, project, signature = audio_timeline.load(identifier, product_id)
    if body['source_signature'] != signature:
        raise service.DomainError('口播版本已变化，请刷新后重新查看影响', 409)
    slot = next((s for s in project['slots'] if s['id'] == slot_id), None)
    if slot is None:
        raise service.DomainError('口播分段不属于当前任务', 404)
    before = service.safe_path(root / slot['voice'], [root])
    if restore:
        previous = _read(identifier, product_id, body['operation_id'])
        if (previous['status'] != 'committed' or previous['slot_id'] != slot_id or
                slot['voice_sha256'] != previous['after_voice_sha256'] or
                previous.get('audio_identity') != audio_timeline.identity(state)):
            raise service.DomainError('本段已有后续修改，不能用旧记录覆盖，请重新核对', 409)
        replacement = _folder(identifier, previous['id']) / 'before.wav'
        if not replacement.is_file() or service.file_hash(replacement) != previous['before_voice_sha256']:
            raise service.DomainError('原版本音频缺失或变化，不能恢复', 409)
        source_id = previous['id']
    else:
        replacement = master_audio.artifact(identifier, product_id, slot_id, body['preview_id'])
        manifest = master_audio._manifest(replacement.parent)
        if manifest.get('options', {}).get('speed', 1) > 1.25:
            raise service.DomainError('超过1.25倍的口播请在逐段音画对齐中完整试听、确认后采用', 409)
        if (manifest.get('source_sha256') != slot['voice_sha256'] or
                manifest.get('preview_id') != master_audio._digest([master_audio.VERSION, identifier,
                    product_id, slot_id, signature, manifest.get('options')])):
            raise service.DomainError('试听来源或选项证据已变化，请重新试听', 409)
        source_id = body['preview_id']
    count, old_count = audio_timeline.samples(replacement), slot['end_sample'] - slot['start_sample']
    if not 3200 <= count <= 120 * 32000:
        raise service.DomainError('采用后本段时长需为0.1至120秒', 422)
    if service.file_hash(replacement) == slot['voice_sha256']:
        raise service.DomainError('试听与当前口播完全相同，无需重复采用', 409)
    base = master_workspace.get(identifier, product_id)
    current = master_structure.enrich(identifier, product_id, base)
    if current.get('stale') or current['master_structure'].get('stale') or not current['master_audio']['ready']:
        raise service.DomainError('母版已有过期内容，请先核对后再采用口播', 409)
    picture = master_picture.get(identifier, product_id, current)
    if picture.get('stale'):
        raise service.DomainError('画面计划已有过期内容，请先核对后再采用口播', 409)
    structure = master_structure.read(identifier, product_id)
    insertions = copy.deepcopy((structure or {}).get('insertions', []))
    groups = copy.deepcopy((structure or {}).get('picture_groups', []))
    projected = copy.deepcopy(base)
    cursor = 0
    for row in projected['slots']:
        length = count if row['id'] == slot_id else row['end_sample'] - row['start_sample']
        row.update(start_sample=cursor, end_sample=cursor + length,
                   start=cursor / 32000, end=(cursor + length) / 32000, duration=length / 32000)
        cursor += length
    projected['audio'].update(total_samples=cursor, duration=cursor / 32000)
    if cursor > 600 * 32000:
        raise service.DomainError('采用后整条口播超过10分钟', 422)
    if insertions or groups:
        master_structure._validate_ranges(insertions, projected, groups)
    timeline, indexed, total = master_structure._timeline(projected, insertions, groups)
    if total > 600 * 32000:
        raise service.DomainError('采用后母版超过10分钟', 422)
    group = next((g for g in groups if slot_id in g['slot_ids']), None)
    review_slots = list(group['slot_ids']) if group else [slot_id]
    locked = bool(group) or next(s for s in base['slots'] if s['id'] == slot_id)['mode'] == 'locked'
    shifted = [s['id'] for s in current['timeline'] if s['kind'] == 'voice' and
               (s['start_sample'], s['end_sample']) !=
               (indexed[s['id']]['start_sample'], indexed[s['id']]['end_sample'])]
    snapshots = _fingerprints(production.folder(identifier))
    impact_signature = _hash([VERSION, identifier, product_id, slot_id,
                              'restore' if restore else 'apply', source_id, snapshots,
                              service.file_hash(replacement), timeline])
    result = {'impact_signature': impact_signature, 'source_signature': signature,
              'slot_id': slot_id, 'before_duration': old_count / 32000, 'after_duration': count / 32000,
              'delta_seconds': (count - old_count) / 32000,
              'before_master_duration': current['master_audio']['total_samples'] / 32000,
              'after_master_duration': total / 32000, 'affected_slots': shifted,
              'review_slots': review_slots, 'needs_review': True, 'locked_picture': locked,
              'after_voice_sha256': service.file_hash(replacement),
              'message': ('保留完整剧情画面，只重算组内口播、字幕和静默余量；采用后需试听核对本剧情组。'
                          if locked else '仅采用本段口播；旧画面选择保留为待核对备份，本段需重新配画，其他段选区保持。'),
              'warnings': ['当前字幕仍按整段文案计时，不代表已完成泰文逐词或语义断句。',
                           '旧导出保留为历史，依赖旧音轨的批次及声音包装需重新检查。']}
    return result, (state, root, project, signature, before, replacement, projected, timeline,
                    indexed, total, structure, snapshots)


def impact(identifier, product_id, slot_id, body):
    _validate(body)
    with master_audio.LOCK, production.LOCK:
        return _context(identifier, product_id, slot_id, body)[0]


def restore_impact(identifier, product_id, slot_id, body):
    _validate(body, restore=True)
    with master_audio.LOCK, production.LOCK:
        return _context(identifier, product_id, slot_id, body, restore=True)[0]


def _bundle(state, root, project, slot_id, replacement, replacement_hash, destination):
    destination.mkdir(parents=True, exist_ok=False)
    paths, slots = [], []
    for slot in project['slots']:
        path = destination / (slot['id'] + '.wav')
        source = replacement if slot['id'] == slot_id else service.safe_path(root / slot['voice'], [root])
        shutil.copyfile(source, path)
        expected = replacement_hash if slot['id'] == slot_id else slot['voice_sha256']
        if service.file_hash(path) != expected or service.file_hash(source) != expected:
            raise service.DomainError('复制单段口播时内容发生变化', 409)
        paths.append(path)
    times = minimax_audio.combine(paths, destination / 'voiceover.wav')
    for original, path, (start, end) in zip(project['slots'], paths, times):
        slot = copy.deepcopy(original)
        slot.update(voice=path.name, start=start, end=end)
        slots.append(slot)
    for language in ('zh', 'th'):
        cues = [f'{i}\r\n{copy_export.timestamp(s["start"])} --> {copy_export.timestamp(s["end"])}\r\n'
                + copy_export.lines(s[language]) for i, s in enumerate(slots, 1)]
        (destination / (language + '.srt')).write_bytes(('\r\n\r\n'.join(cues) + '\r\n\r\n').encode('utf-8'))
    result = {'kind': 'batch-render-input', 'framework': state['saved'], 'audio': 'voiceover.wav',
              'subtitles': {'zh': 'zh.srt', 'th': 'th.srt'}, 'slots': slots, 'render_ready': False,
              'capcut_project_generated': False, 'blockers': ['单段声音已调整，需重新核对受影响音画。']}
    audio_timeline.seal(state, destination, result, 'adopted_single_segment')
    service.atomic_json(destination / 'production-project.json', result)
    with zipfile.ZipFile(destination / 'production-package.zip', 'w', zipfile.ZIP_DEFLATED) as archive:
        for path in [*paths, *(destination / n for n in ('voiceover.wav', 'zh.srt', 'th.srt', 'production-project.json'))]:
            archive.write(path, path.name)
    return result, _hash(result)


def _restore_files(directory, operation):
    root = directory.parent.parent
    # Verify every target before restoring any. An unrelated write is never lost.
    actual = _fingerprints(root)
    for name in NAMES:
        if actual[name] not in (operation['before_hashes'][name], operation['after_hashes'].get(name)):
            raise service.DomainError('口播事务之后有其他修改，已停止自动恢复以保护新内容', 409)
        if operation['before_hashes'][name] and service.file_hash(directory / 'before' / name) != operation['before_hashes'][name]:
            raise service.DomainError('口播恢复备份校验失败', 409)
    for name in NAMES:
        target = service.safe_path(root / name, [root])
        if operation['before_hashes'][name] is None:
            if target.exists():
                target.unlink()
        else:
            source = directory / 'before' / name
            if service.file_hash(source) != operation['before_hashes'][name]:
                raise service.DomainError('口播恢复备份校验失败', 409)
            temporary = target.with_name(name + '.' + uuid.uuid4().hex + '.rollback')
            shutil.copyfile(source, temporary)
            temporary.replace(target)
    operation['status'] = 'rolled_back'
    service.atomic_json(directory / 'operation.json', operation)


def _publish(identifier, product_id, slot_id, body, actor, *, restore=False):
    _validate(body, restore=restore, commit=True)
    if not isinstance(actor, str) or not 1 <= len(actor) <= 200:
        raise service.DomainError('口播调整操作人无效', 422)
    with master_audio.LOCK, production.LOCK:
        requested = {k: v for k, v in body.items() if k != 'impact_signature'}
        # A failed attempt can be retried without deleting its history. Only a
        # committed identical request is idempotent; each attempt has its own ID.
        for prior_path in (production.folder(identifier) / 'audio-edits').glob('*/operation.json'):
            prior = _read(identifier, product_id, prior_path.parent.name)
            if (prior.get('request') == body and prior['status'] == 'committed' and
                    prior['slot_id'] == slot_id and prior['kind'] == ('restore' if restore else 'apply')):
                if audio_timeline.load(identifier, product_id)[3] != prior['after_signature']:
                    raise service.DomainError('该操作已完成，但口播又有新修改，请刷新', 409)
                return copy.deepcopy(prior['result']) | {'already_applied': True}
        result, context = _context(identifier, product_id, slot_id, requested, restore=restore)
        if result['impact_signature'] != body['impact_signature']:
            raise service.DomainError('母版或画面已变化，请重新查看本次影响', 409)
        operation_id = uuid.uuid4().hex
        directory = _folder(identifier, operation_id)
        state, root, project, signature, before, replacement, projected, timeline, indexed, total, structure, snapshots = context
        directory.mkdir(parents=True)
        for name in NAMES:
            if snapshots[name]:
                (directory / 'before').mkdir(exist_ok=True)
                shutil.copyfile(production.folder(identifier) / name, directory / 'before' / name)
        shutil.copyfile(before, directory / 'before.wav')
        bundle_id = uuid.uuid4().hex
        bundle = production.folder(identifier) / 'audio-bundles' / bundle_id
        new_project, new_signature = _bundle(state, root, project, slot_id, replacement, result['after_voice_sha256'], bundle)
        projected['audio_signature'] = new_signature
        projected['audio'].update(signature=new_signature)
        projected['master_structure'] = {'picture_groups': (structure or {}).get('picture_groups', []),
                                         'insertions': (structure or {}).get('insertions', [])}
        for row in projected['slots']:
            mapped = indexed[row['id']]
            row.update(master_start_sample=mapped['start_sample'], master_end_sample=mapped['end_sample'])
        master_signature = (master_structure._signature(projected, structure['insertions'], structure.get('picture_groups', []))
                            if master_structure._has_structure(structure) else new_signature)
        records = {}
        now = time.time()
        for name in NAMES[1:3]:
            if snapshots[name]:
                value = json.loads((directory / 'before' / name).read_text(encoding='utf-8'))
                value.update(audio_signature=new_signature, revision=value['revision'] + 1, updated=now, actor=actor)
                records[name] = value
        pending_selection = None
        if snapshots['master-picture-plan.json']:
            picture = json.loads((directory / 'before' / 'master-picture-plan.json').read_text(encoding='utf-8'))
            pending_selection = next((copy.deepcopy(s) for s in picture['slots'] if s['id'] == slot_id), None)
            picture['slots'] = [s for s in picture['slots'] if s['id'] != slot_id]
            picture['bindings'].update(audio_signature=new_signature, master_signature=master_signature)
            _, assets = master_picture._build(picture['slots'], projected, picture['bindings'])
            picture.update(assets=assets, revision=picture['revision'] + 1, updated=now, actor=actor)
            picture['signature'] = _hash({k: v for k, v in picture.items() if k != 'signature'})
            records['master-picture-plan.json'] = picture
        if pending_selection is None and restore:
            pending_selection = copy.deepcopy(_read(identifier, product_id, body['operation_id'])['result'].get('pending_selection'))
        reviews = copy.deepcopy(state.get('audio_edit_reviews', {}))
        for key in result['review_slots']:
            reviews[key] = {'operation_id': operation_id, 'slot_id': key, 'edited_slot': slot_id,
                            'audio_signature': new_signature, 'locked_picture': result['locked_picture'],
                            'reason': result['message'], 'review_slots': result['review_slots']}
        state.update(audio_bundle=bundle_id, voice_revision=state.get('voice_revision', 0) + 1,
                     stage='audio_ready', updated=now, audio_edit_reviews=reviews,
                     message='本段口播已采用，母版和中泰字幕已重算；请核对受影响音画。')
        records['state.json'] = state
        after_hashes = {name: (_hash(records[name]) if name in records else snapshots[name]) for name in NAMES}
        result.update(operation_id=operation_id, audio_signature=new_signature, master_signature=master_signature,
                      committed=True, already_applied=False, pending_selection=pending_selection)
        operation = {'schema': 1, 'id': operation_id, 'production_id': identifier, 'product_id': product_id,
                     'slot_id': slot_id, 'kind': 'restore' if restore else 'apply', 'status': 'prepared',
                     'actor': actor, 'created': now, 'request': body, 'before_signature': signature,
                     'after_signature': new_signature, 'before_voice_sha256': service.file_hash(before),
                     'audio_identity': audio_timeline.identity(state),
                     'after_voice_sha256': service.file_hash(replacement), 'before_hashes': snapshots,
                     'after_hashes': after_hashes, 'result': result}
        if (_fingerprints(production.folder(identifier)) != snapshots or
                audio_timeline.load(identifier, product_id)[3] != signature):
            raise service.DomainError('准备期间母版内容发生变化，本次口播未采用', 409)
        service.atomic_json(directory / 'operation.json', operation)
        try:
            # Four-file publish is invisible to concurrent production readers.
            for name in NAMES:
                if name in records:
                    service.atomic_json(production.folder(identifier) / name, records[name])
            current = master_structure.enrich(identifier, product_id, master_workspace.get(identifier, product_id))
            if not current['master_audio']['ready'] or current['master_audio']['total_samples'] != total:
                raise service.DomainError('采用后的母版时轴校验失败', 409)
            if master_picture.get(identifier, product_id, current).get('stale'):
                raise service.DomainError('采用后的画面映射校验失败', 409)
            operation['status'] = 'committed'
            service.atomic_json(directory / 'operation.json', operation)
        except Exception:
            _restore_files(directory, operation)
            raise
        return result


def apply(identifier, product_id, slot_id, body, actor):
    return _publish(identifier, product_id, slot_id, body, actor)


def restore(identifier, product_id, slot_id, body, actor):
    return _publish(identifier, product_id, slot_id, body, actor, restore=True)


def get_history(identifier, product_id, slot_id):
    with production.LOCK:
        state, _, project, signature = audio_timeline.load(identifier, product_id)
        slot = next((s for s in project['slots'] if s['id'] == slot_id), None)
        if slot is None:
            raise service.DomainError('口播分段不属于当前任务', 404)
        items = []
        for path in (production.folder(identifier) / 'audio-edits').glob('*/operation.json'):
            row = _read(identifier, product_id, path.parent.name)
            if row['slot_id'] != slot_id or row['status'] != 'committed':
                continue
            items.append({k: row[k] for k in ('id', 'kind', 'created', 'slot_id')} | {
                'before_duration': row['result']['before_duration'], 'after_duration': row['result']['after_duration'],
                'can_restore': (row['after_voice_sha256'] == slot['voice_sha256'] and
                                row.get('audio_identity') == audio_timeline.identity(state)),
                'pending_selection': row['result'].get('pending_selection')})
        return {'items': sorted(items, key=lambda s: s['created'], reverse=True)[:30],
                'source_signature': signature, 'review': state.get('audio_edit_reviews', {}).get(slot_id)}


def confirm_review(identifier, product_id, slot_id, body, actor):
    _validate(body, restore=True)
    if not isinstance(actor, str) or not 1 <= len(actor) <= 200:
        raise service.DomainError('口播核对操作人无效', 422)
    with production.LOCK:
        state, _, _, signature = audio_timeline.load(identifier, product_id)
        if body['source_signature'] != signature:
            raise service.DomainError('口播版本已变化，请重新试听核对', 409)
        reviews = state.get('audio_edit_reviews', {})
        value = reviews.get(slot_id)
        if not value or value['operation_id'] != body['operation_id'] or not value['locked_picture']:
            raise service.DomainError('此段需明确重新配画，不能跳过画面核对', 409)
        operation = _read(identifier, product_id, value['operation_id'])
        if operation['status'] != 'committed':
            raise service.DomainError('口播调整尚未完成', 409)
        cleared = [key for key in value['review_slots'] if reviews.get(key, {}).get('operation_id') == value['operation_id']]
        for key in cleared:
            reviews.pop(key)
        state.setdefault('audio_edit_review_events', []).append({'operation_id': value['operation_id'],
            'slots': cleared, 'audio_signature': signature, 'actor': actor, 'at': time.time(),
            'scope': 'human_av_alignment_only_not_asset_approval'})
        production.write(state)
        return {'reviewed_slots': cleared, 'message': '本剧情组音画核对已记录；素材审核状态保持。'}


def recover():
    with production.LOCK:
        for path in production.root().glob('*/audio-edits/*/operation.json'):
            value = json.loads(path.read_text(encoding='utf-8'))
            if value.get('status') == 'prepared':
                _restore_files(path.parent, value)
