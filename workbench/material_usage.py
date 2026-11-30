"""Explicit original-slot observations and shared product asset observations.

No classification, approval or target-axis inference. Existing picture-usage
sidecars retain their old lifecycle; this editor only owns new pool evidence.
"""
import copy
import json
import re

from . import db, service, production, material_plan, picture_usage, master_workspace, framework_intake

LABELS = {'locked_drama': '剧情与对白（保留原片）', 'product_display': '产品与包装展示',
          'skin_before': '使用前皮肤问题', 'skin_application': '取用、贴敷与护理动作',
          'skin_result': '使用后皮肤展示', 'product_texture': '产品质地',
          'human_expression': '人物表达', 'dirty_environment': '清洁前环境',
          'cleaning_action': '清洁动作', 'cleaning_result': '清洁后效果', 'unknown': '用途待核对'}


def slot_path(identifier):
    return production.folder(identifier) / 'material-slot-usage.json'


def asset_path(product_id):
    if not re.fullmatch('[a-f0-9]{32}', product_id or ''):
        raise service.DomainError('素材产品标识无效', 409)
    return service.settings()['data'] / 'material-purpose' / (product_id + '.json')


def binding(state, material):
    value = {'production_id': state['id'], 'product_id': state['product_id'],
             'framework_id': (state.get('saved') or {}).get('framework_id'),
             'material_product_id': material.get('id') if material else None,
             'document_digest': material_plan.fingerprint(state['document']), 'reference': None,
             'audio_signature': None, 'master_signature': None}
    ref = master_workspace.reference(state)
    if ref.get('available'):
        try:
            source = framework_intake.folder(ref['intake_id']) / 'source.video'
            value['reference'] = {k: ref[k] for k in ('intake_id', 'duration')}
            value['reference']['sha256'] = service.file_hash(source)
        except (OSError, service.DomainError):
            value['reference'] = None
    return value, ref


def _load(path, owner):
    if not path.exists():
        return {'schema': 1, 'owner': owner, 'entries': {}}, None
    try:
        if path.stat().st_size > picture_usage.MAX_BYTES:
            raise ValueError('用途记录过大')
        value = json.loads(path.read_text(encoding='utf-8'))
        if (set(value) != {'schema', 'owner', 'entries', 'signature'} or value['schema'] != 1
                or value['owner'] != owner or not isinstance(value['entries'], dict)
                or len(value['entries']) > 4000):
            raise ValueError('用途记录归属或格式无效')
        if value['signature'] != picture_usage.digest({k: v for k, v in value.items() if k != 'signature'}):
            raise ValueError('用途记录签名不符')
        for key, entry in value['entries'].items():
            if not isinstance(key, str) or not isinstance(entry, dict):
                raise ValueError('用途条目格式无效')
            _purpose(entry.get('value'))
        return value, value['signature']
    except (OSError, ValueError, TypeError, KeyError, UnicodeError, RecursionError, service.DomainError) as error:
        raise service.DomainError('用途记录无法安全读取；现有文件已保留', 409) from error


def _purpose(value):
    if not isinstance(value, dict) or set(value) != {'purpose', 'object', 'action', 'status', 'evidence'}:
        raise service.DomainError('用途记录字段不完整或含有未知字段', 422)
    value = copy.deepcopy(value)
    for key in ('object', 'action', 'evidence'):
        if not isinstance(value[key], str) or not value[key].strip() or len(value[key]) > (2000 if key == 'evidence' else 100):
            raise service.DomainError('请填写用途对象、动作及实际观察说明', 422)
        value[key] = value[key].strip()
    if value['purpose'] not in LABELS or value['status'] not in ('observed', 'needs_review'):
        raise service.DomainError('用途或观察状态无效', 422)
    if value['status'] == 'observed' and value['purpose'] == 'unknown':
        raise service.DomainError('未知用途不能标记为已核对', 422)
    return value


def _fields(value):
    value = _purpose(value)
    return {k: value[k] for k in ('purpose', 'object', 'action')} | {
        'observation': {'status': value['status'], 'method': 'manual_video_review', 'evidence': value['evidence']}}


def _assets(material):
    return db.rows('SELECT * FROM assets WHERE product_id=? ORDER BY id', (material['id'],)) if material else []


def _identity(asset):
    return {k: asset[k] for k in ('id', 'product_id', 'source_id', 'sha256', 'actual_duration')}


def _available(asset, verify=False):
    try:
        path = service.data_path(asset['path'])
        return path.is_file() and (not verify or service.file_hash(path) == asset['sha256'])
    except (OSError, service.DomainError):
        return False


def _record(state, current, slots, registry, assets):
    rows = []
    for i, row in enumerate(state['document']['segments'], 1):
        identifier = f'S{i:03d}'
        entry = slots['entries'].get(identifier)
        if entry is None:
            continue
        if set(entry) != {'binding', 'value', 'actor', 'updated'} or entry['binding'] != current:
            raise service.DomainError('原片或文案已变化，请保留旧记录并重新核对', 409)
        axis = {'target_start_sample': None, 'target_end_sample': None}
        span = {'reference_start': row.get('start'), 'reference_end': row.get('end'), **axis, **_fields(entry['value'])}
        rows.append({'id': identifier, 'reference_start': row.get('start'), 'reference_end': row.get('end'),
                     **axis, 'subspans': [span]})
    if set(slots['entries']) - {f'S{i:03d}' for i in range(1, len(state['document']['segments']) + 1)}:
        raise service.DomainError('用途记录含有不属于当前文案的片段', 409)
    candidates = []
    for asset in assets:
        entry = registry['entries'].get(asset['id'])
        if not entry:
            continue
        if set(entry) != {'identity', 'value', 'actor', 'updated'}:
            raise service.DomainError('素材用途记录格式无效', 409)
        if entry['identity'] != _identity(asset) or not _available(asset, verify=True):
            continue  # changed media never inherits the previous observation
        candidates.append({'kind': 'asset', 'asset_id': asset['id'], 'asset_sha256': asset['sha256'],
                           'product_id': asset['product_id'], 'source_id': asset['source_id'],
                           'start': 0, 'end': asset['actual_duration'], **_fields(entry['value'])})
    if not rows:
        return None
    result = {'schema': 1, 'binding': current, 'slots': rows, 'candidates': candidates}
    result['signature'] = picture_usage.digest(result)
    return result


def pool_snapshot(state, material):
    current, _ = binding(state, material)
    try:
        slots, _ = _load(slot_path(state['id']), state['id'])
        registry, _ = _load(asset_path(material['id']), material['id'])
        record = _record(state, current, slots, registry, _assets(material))
        if record is None:
            return {'status': 'missing', 'record': None, 'signature': None, 'reason': '尚未核对本框架原片用途', 'context': current}
        return picture_usage.validate(record, state['id'], state['product_id'], current) | {'context': current}
    except service.DomainError as error:
        return {'status': 'stale', 'record': None, 'signature': None, 'reason': str(error), 'context': current}


def _view(state, material):
    current, ref = binding(state, material)
    plan = material_plan.read(state, material)
    view = {'status': 'ready', 'writable': True, 'message': '', 'context_digest': picture_usage.digest(current),
            'slot_signature': None, 'asset_signature': None, 'material_revision': plan['revision'],
            'reference_url': ref.get('url'), 'purposes': [{'value': k, 'label': v} for k, v in LABELS.items()]}
    slots = {'entries': {}}; registry = {'entries': {}}
    assets = _assets(material)
    try:
        if not material or not ref.get('available'):
            raise service.DomainError('请先关联产品素材库和可播放的原片', 409)
        picture_usage._binding(current)
        slots, view['slot_signature'] = _load(slot_path(state['id']), state['id'])
        registry, view['asset_signature'] = _load(asset_path(material['id']), material['id'])
        record = _record(state, current, slots, registry, assets)
        if record:
            snapshot = picture_usage.validate(record, state['id'], state['product_id'], current)
            if snapshot['status'] != 'ready':
                raise service.DomainError(snapshot['reason'], 409)
        # Even not-yet-observed slots must have real source intervals to edit.
        for row in state['document']['segments']:
            picture_usage._seconds(row.get('start'), row.get('end'), current['reference']['duration'])
        if picture_usage.path(state['id']).exists():
            raise service.DomainError('已有独立用途/母版时轴记录，本入口只读；不会覆盖已核对版本', 409)
    except (service.DomainError, ValueError, TypeError, KeyError) as error:
        view.update(status='stale', writable=False, message=str(error))
    view['slots'] = [{'id': f'S{i:03d}', 'start': row.get('start'), 'end': row.get('end'),
                      'zh': row['script_zh'], 'observation': slots['entries'].get(f'S{i:03d}', {}).get('value')}
                     for i, row in enumerate(state['document']['segments'], 1)]
    view['assets'] = []
    for asset in assets:
        entry = registry['entries'].get(asset['id'], {})
        available = _available(asset, verify=True)
        observation = entry.get('value') if entry.get('identity') == _identity(asset) and available else None
        view['assets'].append({'id': asset['id'], 'category': asset['category'], 'duration': asset['actual_duration'],
                               'revision': asset['revision'], 'sha256': asset['sha256'], 'url': '/api/media/' + asset['id'],
                               'status': asset['status'], 'quality': asset['quality'],
                               'observation': observation, 'available': available})
    view['coverage'] = {'total_slots': len(view['slots']), 'total_assets': len(view['assets']),
                        'observed_slots': sum((s['observation'] or {}).get('status') == 'observed' for s in view['slots']) if view['writable'] else 0,
                        'observed_assets': sum((a['observation'] or {}).get('status') == 'observed' for a in view['assets'])}
    from . import material_usage_assist
    return material_usage_assist.enrich(view, plan, state['document']['segments'], material['categories'] if material else [])


def get(identifier, product_id):
    with production.LOCK:
        return _view(*material_plan.context(identifier, product_id))


def save(identifier, product_id, body, actor):
    with production.LOCK:
        state, material = material_plan.context(identifier, product_id)
        current = _view(state, material)
        if not current['writable']:
            raise service.DomainError(current['message'], 409)
        for request, field in [('context_digest', 'context_digest'), ('expected_slot_signature', 'slot_signature'),
                               ('expected_asset_signature', 'asset_signature'), ('material_revision', 'material_revision')]:
            if body[request] != current[field]:
                raise service.DomainError('用途或素材安排已更新；本次未保存，请重新载入核对', 409)
        value = _purpose(body['observation'])
        if body['target'] == 'slot':
            if body['id'] not in {s['id'] for s in current['slots']}:
                raise service.DomainError('原片片段不存在', 422)
            path = slot_path(identifier); owner = identifier
            context_value, _ = binding(state, material)
            entry = {'binding': context_value, 'value': value, 'actor': actor, 'updated': db.now()}
        elif body['target'] == 'asset':
            asset = next((a for a in _assets(material) if a['id'] == body['id']), None)
            if (not asset or asset['revision'] != body.get('asset_revision') or asset['sha256'] != body.get('asset_sha256')
                    or not _available(asset, verify=True)):
                raise service.DomainError('素材不属于本产品、已变化或不可读取，请重新核对', 409)
            path = asset_path(material['id']); owner = material['id']
            entry = {'identity': _identity(asset), 'value': value, 'actor': actor, 'updated': db.now()}
        else:
            raise service.DomainError('用途记录目标无效', 422)
        store, _ = _load(path, owner)
        store['entries'][body['id']] = entry
        # Validate a complete prospective pool before writing either sidecar.
        slots = store if body['target'] == 'slot' else _load(slot_path(identifier), identifier)[0]
        registry = store if body['target'] == 'asset' else _load(asset_path(material['id']), material['id'])[0]
        context_value, _ = binding(state, material)
        record = _record(state, context_value, slots, registry, _assets(material))
        if record:
            check = picture_usage.validate(record, identifier, product_id, context_value)
            if check['status'] != 'ready':
                raise service.DomainError(check['reason'], 422)
        store.pop('signature', None)
        store['signature'] = picture_usage.digest(store)
        if len(service.json_text(store).encode('utf-8')) > picture_usage.MAX_BYTES:
            raise service.DomainError('用途记录已达到容量上限', 422)
        service.atomic_json(path, store)
        return _view(state, material)
