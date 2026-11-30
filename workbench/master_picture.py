"""Partial picture choices on the existing master axis; never a render/approval."""
import copy
import hashlib
import json
import math
import re
import time

from . import (db, framework_intake, master_structure, master_workspace,
               material_plan, product_browser, production, service, master_reference_variant)

RATE = 32000
FPS = 30
MAX_BYTES = 204800
BINDINGS = ('document_digest', 'audio_signature', 'master_signature')
ASSET_FIELDS = ('id', 'product_id', 'source_id', 'path', 'sha256', 'revision',
                'status', 'quality', 'actual_duration', 'start', 'end')


def path(identifier):
    root = production.folder(identifier)
    return service.safe_path(root / 'master-picture-plan.json', [root])


def digest(value):
    return hashlib.sha256(service.json_text(value).encode('utf-8')).hexdigest()


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def frame(sample):
    return (sample * FPS + RATE - 1) // RATE


def _shape(slots):
    if not isinstance(slots, list) or len(slots) > 200:
        raise service.DomainError('画面计划最多包含200段', 422)
    seen, count = set(), 0
    for slot in slots:
        if not isinstance(slot, dict) or set(slot) - {'id', 'note', 'clips'}:
            raise service.DomainError('画面分段格式无效', 422)
        key, note, clips = slot.get('id'), slot.get('note', ''), slot.get('clips')
        if not isinstance(key, str) or not re.fullmatch(r'S[0-9]{3}', key) or key in seen:
            raise service.DomainError('画面分段编号无效或重复', 422)
        seen.add(key)
        if not isinstance(note, str) or len(note) > 1000:
            raise service.DomainError('画面说明不能超过1000字', 422)
        if not isinstance(clips, list) or not 1 <= len(clips) <= 200:
            raise service.DomainError('已分配段需包含1至200个片段；删除该段记录可撤回选择', 422)
        count += len(clips)
        if count > 2000:
            raise service.DomainError('画面计划片段总数超过2000', 422)
        for clip in clips:
            if not isinstance(clip, dict) or clip.get('kind') not in ('asset', 'reference'):
                raise service.DomainError('画面片段类型无效', 422)
            fields = {'kind', 'start', 'end'}
            if clip['kind'] == 'asset':
                fields |= {'asset_id', 'asset_sha256'}
                if not isinstance(clip.get('asset_id'), str) or not re.fullmatch(r'[a-f0-9]{32}', clip['asset_id']):
                    raise service.DomainError('素材编号无效', 422)
                if not isinstance(clip.get('asset_sha256'), str) or not re.fullmatch(r'[a-f0-9]{64}', clip['asset_sha256']):
                    raise service.DomainError('素材内容绑定无效', 422)
            if set(clip) != fields:
                raise service.DomainError('画面片段包含缺失或未知字段', 422)
            start, end = clip['start'], clip['end']
            if (not finite(start) or not finite(end) or not 0 <= start < end <= 3600 or
                    math.floor((end - start) * RATE + 1e-7) < 1):
                raise service.DomainError('画面范围需为有限正时长，且至少一采样', 422)


def _read(identifier, product_id):
    target = path(identifier)
    if not target.exists():
        return None
    try:
        if target.stat().st_size > MAX_BYTES:
            raise ValueError('size')
        record = json.loads(target.read_text(encoding='utf-8'))
        if record.get('production_id') != identifier or record.get('product_id') != product_id:
            raise service.DomainError('画面计划不属于当前制作任务或产品', 409)
        if record.get('schema') != 1 or type(record.get('revision')) is not int or record['revision'] < 1:
            raise ValueError('schema')
        if record.get('signature') != digest({k: v for k, v in record.items() if k != 'signature'}):
            raise ValueError('signature')
        _shape(record['slots'])
        master_reference_variant.shape(record.get('group_media', []))
        if not isinstance(record['assets'], dict) or not isinstance(record['bindings'], dict):
            raise ValueError('snapshots')
        if any(not isinstance(record['bindings'].get(k), str) or
               not re.fullmatch(r'[a-f0-9]{64}', record['bindings'][k]) for k in BINDINGS):
            raise ValueError('binding')
        return record
    except service.DomainError as error:
        if error.status == 409:
            raise
        raise service.DomainError('已保存画面计划无效，不能覆盖，请先核对记录', 409) from error
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise service.DomainError('已保存画面计划无效，不能覆盖，请先核对记录', 409) from error


def _context(identifier, product_id, base_master=None):
    state = production.read(identifier, product_id)
    base = (master_structure.enrich(identifier, product_id, master_workspace.get(identifier, product_id))
            if base_master is None else base_master)
    if base.get('production_id') != identifier or base.get('product_id') != product_id:
        raise service.DomainError('母版不属于当前制作任务或产品', 409)
    if base.get('document_digest') != material_plan.fingerprint(state['document']):
        raise service.DomainError('文案已变化，请刷新母版', 409)
    material = product_browser.association(product_id)
    structure, audio = base.get('master_structure', {}), base.get('master_audio', {})
    bindings = {key: base.get(key) for key in ('document_digest', 'audio_signature')}
    bindings.update(master_signature=structure.get('signature') or audio.get('signature'),
                    reference={k: base.get('reference', {}).get(k) for k in ('intake_id', 'sha256', 'duration')},
                    material_product_id=material.get('id') if material else None)
    reasons = []
    if not audio.get('ready') or not base.get('audio', {}).get('ready'):
        reasons.append('真实母版音轨尚未就绪')
    if base.get('stale') or structure.get('stale') or base.get('policy', {}).get('stale'):
        reasons.append('母版文案、音轨或保留结构已过期')
    if any(not isinstance(bindings.get(k), str) or not re.fullmatch(r'[a-f0-9]{64}', bindings[k]) for k in BINDINGS):
        reasons.append('母版绑定尚不可用')
    return base, bindings, reasons


def _protected(base):
    groups = base.get('master_structure', {}).get('picture_groups', [])
    return {key for group in groups for key in group['slot_ids']} | {
        slot['id'] for slot in base['slots'] if slot.get('confirmed') and slot.get('mode') == 'locked'}


def _slot_axis(slot):
    start, end = slot.get('master_start_sample'), slot.get('master_end_sample')
    if type(start) is not int or type(end) is not int or not 0 <= start < end <= RATE * 600:
        raise service.DomainError('母版采样时轴无效', 409)
    return start, end


def _segment(kind, cursor, samples, url=None, source_start=None, **fields):
    end = cursor + samples
    return {'kind': kind, 'url': url, 'source_start': source_start,
            'source_end': source_start + samples / RATE if source_start is not None else None,
            'start': cursor / RATE, 'end': end / RATE, 'start_sample': cursor, 'end_sample': end,
            'start_frame': frame(cursor), 'end_frame': frame(end), 'playback_rate': 1,
            'pending_review': False, **fields}


def _assets(slots, material_id):
    keys = sorted({c['asset_id'] for s in slots for c in s['clips'] if c['kind'] == 'asset'})
    if keys and not material_id:
        raise service.DomainError('当前框架尚未关联素材产品', 409)
    values = {}
    for key in keys:
        rows = db.rows('SELECT * FROM assets WHERE id=?', (key,))
        if not rows or rows[0]['product_id'] != material_id:
            raise service.DomainError('所选镜头不属于当前产品素材库：' + key, 409)
        asset = rows[0]
        if asset['status'] not in ('approved', 'pending') or asset['quality'] != 'ok':
            raise service.DomainError('所选镜头被拒绝或质量异常：' + key, 409)
        if not finite(asset['actual_duration']) or asset['actual_duration'] <= 0:
            raise service.DomainError('所选镜头实际时长无效：' + key, 409)
        try:
            source = service.data_path(asset['path'])
            if not source.is_file() or service.file_hash(source) != asset['sha256']:
                raise OSError('changed')
        except (OSError, service.DomainError) as error:
            raise service.DomainError('所选镜头文件缺失或内容变化：' + key, 409) from error
        values[key] = {field: asset[field] for field in ASSET_FIELDS}
    return values


def _build(slots, base, bindings):
    positions = {s['id']: i for i, s in enumerate(base['slots'])}
    indexes = [positions.get(s['id'], -1) for s in slots]
    if -1 in indexes or indexes != sorted(indexes):
        raise service.DomainError('请按当前框架顺序提交所属分段', 422)
    protected = _protected(base)
    if any(s['id'] in protected for s in slots):
        raise service.DomainError('连续剧情组或已确认保留段不能被单槽画面覆盖', 409)
    assets = _assets(slots, bindings['material_product_id'])
    ref = base.get('reference', {})
    selected_reference = any(c['kind'] == 'reference' for s in slots for c in s['clips'])
    if selected_reference:
        if not ref.get('available') or not ref.get('url') or not finite(ref.get('duration')):
            raise service.DomainError('原片当前不可用', 409)
        try:
            original = framework_intake.folder(ref['intake_id']) / 'source.video'
            if service.file_hash(original) != ref['sha256']:
                raise OSError('changed')
        except (OSError, KeyError) as error:
            raise service.DomainError('原片内容已变化，请重新核对', 409) from error
    protected_ranges = [(g['reference_start'], g['reference_end'])
                        for g in base.get('master_structure', {}).get('picture_groups', [])]
    protected_ranges += [(i['reference_start'], i['reference_end'])
                         for i in base.get('master_structure', {}).get('insertions', [])]
    # Editing may reorder independent intervals; only overlapping footage is a repeat.
    consumed, rendered = {}, {}
    for selection in slots:
        slot = base['slots'][positions[selection['id']]]
        cursor, end_sample = _slot_axis(slot)
        segments = []
        for clip in selection['clips']:
            start, end = float(clip['start']), float(clip['end'])
            samples = math.floor((end - start) * RATE + 1e-7)
            if cursor + samples > end_sample:
                raise service.DomainError(selection['id'] + '选用画面超过本段真实时长，请明确缩短使用范围', 422)
            effective_end = start + samples / RATE
            if clip['kind'] == 'asset':
                asset = assets[clip['asset_id']]
                if clip['asset_sha256'] != asset['sha256']:
                    raise service.DomainError('所选镜头内容绑定已变化', 409)
                if end > asset['actual_duration'] + 1e-7:
                    raise service.DomainError('选用范围超过素材实际时长', 422)
                url = '/api/media/' + asset['id']
                claims = [('source:' + asset['source_id'], asset['start'] + start, asset['start'] + effective_end),
                          ('sha:' + asset['sha256'], start, effective_end)]
                details = {'asset_id': asset['id'], 'asset_sha256': asset['sha256'],
                           'source_id': asset['source_id'], 'asset_status': asset['status'],
                           'pending_review': asset['status'] != 'approved'}
            else:
                if end > ref['duration'] + 1e-7:
                    raise service.DomainError('选用范围超过原片实际画面时长', 422)
                if any(min(effective_end, b) - max(start, a) > 1e-7 for a, b in protected_ranges):
                    raise service.DomainError('原片范围与已保留剧情或独立动作重复', 409)
                url = ref['url']
                claims = [('reference:' + ref['intake_id'], start, effective_end)]
                details = {'intake_id': ref['intake_id'], 'reference_sha256': ref['sha256']}
            if not isinstance(url, str) or not url.startswith('/api/'):
                raise service.DomainError('画面地址不是当前工作台媒体接口', 409)
            for key, a, b in claims:
                if any(min(b, prior_end) - max(a, prior_start) > 1e-7
                       for prior_start, prior_end in consumed.get(key, [])):
                    raise service.DomainError('所选片段重复或在同源素材中重叠', 422)
                consumed.setdefault(key, []).append((a, b))
            segments.append(_segment(clip['kind'], cursor, samples, url, start, **details))
            cursor += samples
        if cursor < end_sample:
            segments.append(_segment('gap', cursor, end_sample - cursor))
        rendered[slot['id']] = {'status': 'assigned', 'applied': True, 'stale': False,
                                'note': selection.get('note', ''), 'segments': segments,
                                'reviewed': False, 'selected_by': None}
    return rendered, assets


def _usage_review(identifier, product_id, base, bindings, slots, assets):
    """Purpose observations are independent of asset approval and review rendering."""
    from . import picture_usage
    state = production.read(identifier, product_id)
    material = {'id': bindings['material_product_id']} if bindings['material_product_id'] else None
    snapshot = material_plan.usage_snapshot(state, material, base)
    checker = picture_usage.checker(snapshot)
    actual = {s['id']: s for s in base['slots']}
    checks = []
    for selected in slots:
        cursor, _ = _slot_axis(actual[selected['id']])
        for index, clip in enumerate(selected['clips']):
            count = math.floor((clip['end'] - clip['start']) * RATE + 1e-7)
            media = ({'kind':'asset', **assets[clip['asset_id']]} if clip['kind']=='asset'
                     else {'kind':'reference', **base.get('reference', {})})
            verdict = checker.check_clip(selected['id'], media,
                clip['start'], clip['start']+count/RATE, cursor, cursor+count, snapshot['context'])
            checks.append({'slot_id':selected['id'],'clip_index':index,**verdict})
            cursor += count
    return {**material_plan.usage_summary(snapshot), 'checks':checks,
            'all_compatible':bool(checks) and all(c['allowed'] for c in checks),
            'content_approved':False}


def _present(identifier, product_id, base, bindings, unavailable, record):
    reasons = list(unavailable)
    rendered, group_media, assets = {}, [], {}
    if record:
        for field in bindings:
            if record['bindings'].get(field) != bindings[field]:
                reasons.append('画面计划绑定已变化：' + field)
        if not reasons:
            try:
                rendered, assets = _build(record['slots'], base, bindings)
                group_media = master_reference_variant.present(identifier, product_id, record.get('group_media', []), base)
                if assets != record['assets']:
                    reasons.append('已选镜头的版本、状态或来源信息已变化')
            except service.DomainError as error:
                reasons.append(str(error))
    selected = {slot['id']: slot for slot in record['slots']} if record else {}
    stale = bool(record and reasons)
    if stale:
        group_media = [dict(row, applied=False, stale=True, available=False, url=None, reviewed=False)
                       for row in record.get('group_media', [])]
    values = []
    protected = _protected(base)
    for slot in base['slots']:
        key = slot['id']
        if key in selected:
            row = ({'status': 'stale', 'applied': False, 'stale': True, 'segments': [],
                    'note': selected[key].get('note', ''), 'reviewed': False}
                   if stale else rendered[key])
            row['selected_by'] = record['actor']
        else:
            row = {'status': 'locked' if key in protected else 'unassigned', 'applied': False,
                   'stale': False, 'note': '', 'segments': [], 'selected_by': None, 'reviewed': False}
        values.append({'id': key, **row})
    usage = (_usage_review(identifier, product_id, base, bindings, record['slots'], assets)
             if record and not stale else {'status':'pending','checks':[], 'all_compatible':False,'content_approved':False})
    return {'schema': 1, 'production_id': identifier, 'product_id': product_id,
            'saved': bool(record), 'revision': record['revision'] if record else 0,
            'signature': record['signature'] if record else None, 'bindings': bindings,
            'saved_bindings': record['bindings'] if record else None, 'stale': stale,
            'usage_check':usage,
            'stale_reasons': list(dict.fromkeys(reasons)) if record else [],
            'available': not unavailable, 'unavailable_reasons': unavailable,
            'assigned_slots': list(selected), 'slots': values, 'group_media': group_media,
            'ready': False, 'render_ready': False,
            'final_video': False, 'partial': True, 'reviewed': False,
            'playback_rule': '按母版采样时轴顺序原速播放；不足显示缺口，不循环、变速或自动补画面。',
            'timing_basis': '32000Hz采样；片段时长向下取整至整采样，帧边界为累计采样向上取整至30fps，仅作边界说明。',
            'scope': '独立的部分画面预览计划；不是整片渲染或人工审核通过。'}


def get(identifier, product_id, base_master=None):
    with production.LOCK:
        base, bindings, unavailable = _context(identifier, product_id, base_master)
        return _with_audio_reviews(identifier, product_id,
            _present(identifier, product_id, base, bindings, unavailable, _read(identifier, product_id)))


def _with_audio_reviews(identifier, product_id, plan):
    """Keep one changed voice from silently falling back to the original picture."""
    reviews = production.read(identifier, product_id).get('audio_edit_reviews', {})
    plan['audio_edit_reviews'] = [copy.deepcopy(value) for value in reviews.values()]
    for row in plan['slots']:
        review = reviews.get(row['id'])
        if review:
            row['audio_edit_review'] = copy.deepcopy(review)
            row['reviewed'] = False
            if not review.get('locked_picture'):
                row.update(status='stale', applied=False, stale=True, segments=[])
    return plan


def save(identifier, product_id, body, actor):
    with production.LOCK:
        required = {'revision', *BINDINGS, 'slots'}
        if not isinstance(body, dict) or not required.issubset(body) or set(body) - required - {'group_media'}:
            raise service.DomainError('画面保存请求字段无效', 422)
        if type(body['revision']) is not int or not 0 <= body['revision'] < 2147483647:
            raise service.DomainError('画面计划版本无效', 422)
        if not isinstance(actor, str) or not actor or len(actor) > 200:
            raise service.DomainError('画面选择操作人无效', 422)
        for key in BINDINGS:
            if not isinstance(body[key], str) or not re.fullmatch(r'[a-f0-9]{64}', body[key]):
                raise service.DomainError('画面计划绑定格式无效', 422)
        _shape(body['slots'])
        if len(service.json_text(body).encode('utf-8')) > MAX_BYTES:
            raise service.DomainError('画面计划过大', 422)
        base, bindings, unavailable = _context(identifier, product_id)
        current = _read(identifier, product_id)
        if body['revision'] != (current['revision'] if current else 0):
            raise service.DomainError('画面计划已在其他页面保存，请刷新后核对', 409)
        if unavailable or any(body[k] != bindings[k] for k in BINDINGS):
            raise service.DomainError('母版文案、真实音轨或结构已变化，请刷新后核对', 409)
        group_media = body.get('group_media', current.get('group_media', []) if current else [])
        master_reference_variant.present(identifier, product_id, group_media, base)
        _, assets = _build(body['slots'], base, bindings)
        previous = {s['id']:s['clips'] for s in current['slots']} if current else {}
        changed = [s for s in body['slots'] if previous.get(s['id']) != s['clips']]
        usage = _usage_review(identifier, product_id, base, bindings, changed, assets)
        # A manual review draft may still have missing observations. Known
        # contradictions must not be adopted, even when a material is approved.
        from . import picture_usage
        bad = next((c for c in usage['checks'] if not c['allowed'] and c['code'] in picture_usage.CONFLICT_CODES), None)
        if bad:
            raise service.DomainError(bad['slot_id']+'画面用途不符：'+bad['reason']+'；请按对应动作与使用范围重新选择。',409)
        record = {'schema': 1, 'production_id': identifier, 'product_id': product_id,
                  'revision': body['revision'] + 1, 'bindings': bindings,
                  'slots': copy.deepcopy(body['slots']), 'assets': assets,
                  'group_media': copy.deepcopy(group_media),
                  'actor': actor, 'updated': time.time()}
        record['signature'] = digest(record)
        if len(service.json_text(record).encode('utf-8')) > MAX_BYTES:
            raise service.DomainError('画面计划与素材快照过大', 422)
        service.atomic_json(path(identifier), record)
        # Explicitly submitting this slot is the new picture decision. A full
        # plan save that omits it cannot clear its pending voice-change review.
        state = production.read(identifier, product_id)
        reviews = state.get('audio_edit_reviews', {})
        cleared = [slot['id'] for slot in body['slots']
                   if slot['id'] in reviews and not reviews[slot['id']].get('locked_picture')]
        if cleared:
            for key in cleared:
                reviews.pop(key)
            state.setdefault('audio_edit_review_events', []).append({
                'slots': cleared, 'audio_signature': bindings['audio_signature'],
                'actor': actor, 'at': time.time(), 'scope': 'explicit_picture_selection_not_asset_approval'})
            production.write(state)
        return _with_audio_reviews(identifier, product_id,
            _present(identifier, product_id, base, bindings, [], record))


def enrich(identifier, product_id, base_master):
    plan = get(identifier, product_id, base_master)
    result = copy.deepcopy(base_master)
    indexed = {slot['id']: slot for slot in plan['slots']}
    result['picture_plan'] = {k: v for k, v in plan.items() if k != 'slots'}
    result['audio_edit_reviews'] = copy.deepcopy(plan.get('audio_edit_reviews', []))
    for slot in result['slots']:
        slot['picture_plan'] = {k: v for k, v in indexed[slot['id']].items() if k != 'id'}
    from . import master_batches
    result['batch_generation'] = master_batches.capability(identifier, product_id, result)
    return result
