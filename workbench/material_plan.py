"""Independent pre-voice material pools. Selection is not footage approval."""
import copy
import hashlib
import json
import math
from . import db, service, production, product_browser, framework_editor
from .material_taxonomy import category_suggestion

CATEGORIES = [
    ('人物口播', 'A person speaking to camera or talking with another person indoors.'),
    ('浴室污渍', 'Dirty bathroom tiles, toilet stains, limescale or mold before cleaning.'),
    ('喷涂清洁剂', 'A hand spraying bathroom cleaning foam onto a dirty surface.'),
    ('擦洗动作', 'A hand wiping, brushing or rinsing a bathroom surface while cleaning.'),
    ('清洁后效果', 'Clean shiny bathroom tiles, glass or a toilet after cleaning.'),
    ('产品包装', 'Close up of a bathroom cleaner bottle, label or product packaging.'),
    ('其他画面', 'Other footage, unrelated objects, scenery or an unclear image.')]

def fingerprint(document):
    fields = ('script_zh','script_th','script_original','edit_notes','role','material_description','start','end')
    content = [{k:row.get(k) for k in fields} for row in document['segments']]
    for row in content:
        for key in ('start','end'):
            if row[key] is not None: row[key]=float(row[key])
    return hashlib.sha256(service.json_text(content).encode()).hexdigest()

def context(identifier, product_id):
    state = production.read(identifier, product_id)
    if not state['saved']:
        raise service.DomainError('先完成框架保存，再准备素材',409)
    actual = framework_editor.exchange('', {'product_id':product_id,'framework_id':state['saved']['framework_id']})
    from . import candidate_adoption
    local_variant = candidate_adoption.validate_document(state, actual) if state.get('candidate_variant') else False
    if not local_variant and fingerprint(actual) != fingerprint(state['document']):
        raise service.DomainError('框架内容已更新，请从最新保存版本准备素材；旧素材安排仍保留。',409)
    return state, product_browser.association(product_id)

def suggestion(row):
    # Transparent initial grouping, not a visual/semantic AI assessment.
    text = row['material_description']
    for words, category in [(['包装','瓶身','特写产品'],'产品包装'),(['喷洒','喷涂','喷出'],'喷涂清洁剂'),
                            (['擦拭','刷洗','冲洗'],'擦洗动作'),(['清洁后','干净','光亮'],'清洁后效果'),
                            (['污渍','黄垢','水垢','发霉'],'浴室污渍')]:
        if any(word in text for word in words): return category
    return '人物口播'

def proposed_config():
    return service.validate_config({'detector':{'minimum_seconds':1,'target_seconds':3,'maximum_seconds':6,'threshold':27},
        'brief':'浴室清洁剂分镜候选池；本地视觉分类仅为建议，候选仍需核对产品、字幕和画面用途。',
        'categories':[{'name':name,'prompts':[prompt],'roles':[]} for name,prompt in CATEGORIES]})

def path(identifier): return production.folder(identifier)/'material-plan.json'

def usage_snapshot(state, material, base=None):
    """Read purpose evidence without turning categories into visual observations."""
    from . import picture_usage, master_workspace, framework_intake
    from . import material_usage
    if (not picture_usage.path(state['id']).exists() and material
            and material_usage.slot_path(state['id']).exists()):
        # New product-shared evidence is candidate-pool only. Never synthesize
        # a target audio axis or modify existing mapped sidecars.
        return material_usage.pool_snapshot(state, material)
    binding = {'production_id': state['id'], 'product_id': state['product_id'],
        'framework_id': (state.get('saved') or {}).get('framework_id'),
        'material_product_id': material.get('id') if material else None,
        'document_digest': fingerprint(state['document']), 'reference': None,
        'audio_signature': None, 'master_signature': None}
    # A missing sidecar is cheap and explicitly blocks automatic selection.
    # Do not probe media or load narration merely to display a materials page.
    if (production.folder(state['id'])/'picture-usage.json').exists():
        ref = master_workspace.reference(state)
        if ref.get('available'):
            try:
                original = framework_intake.folder(ref['intake_id'])/'source.video'
                binding['reference'] = {k: ref[k] for k in ('intake_id','duration')}
                binding['reference']['sha256'] = service.file_hash(original)
            except (OSError, service.DomainError):
                binding['reference'] = None
        if base is not None:
            binding['audio_signature'] = base.get('audio_signature')
            binding['master_signature'] = (base.get('master_structure') or {}).get('signature') or (base.get('master_audio') or {}).get('signature')
    snapshot = picture_usage.load(state['id'], state['product_id'], binding)
    snapshot['context'] = binding
    return snapshot

def usage_summary(snapshot):
    return {k: snapshot.get(k) for k in ('status','signature','reason')}

def draft(state, material):
    rows = state['document']['segments']
    names = material['categories'] if material else [n for n,_ in CATEGORIES]
    return {'schema':1,'revision':0,'framework_digest':fingerprint(state['document']),
        'material_product_id': material['id'] if material else None,
        'slots':[{'id':f'S{i:03d}','category':category_suggestion(row,names),
                  'asset_ids':[]} for i,row in enumerate(rows,1)]}

def read(state, material):
    p = path(state['id'])
    result = json.loads(p.read_text(encoding='utf-8')) if p.exists() else draft(state,material)
    if result['framework_digest'] != fingerprint(state['document']):
        raise service.DomainError('素材安排对应另一版文案，不能覆盖，请打开相应制作版本。',409)
    if result['material_product_id'] and (not material or result['material_product_id']!=material['id']):
        raise service.DomainError('素材库归属已变化，请核对关联',409)
    return result

def asset_view(asset):
    if not asset: return None
    try: available = service.data_path(asset['path']).is_file()
    except service.DomainError: available = False
    return {k:asset[k] for k in ('id','source_id','category','status','quality','actual_duration','revision','sha256')} | {
        'available':available,'eligible':available and asset['status']=='approved' and asset['quality']=='ok',
        'video_url':'/api/media/'+asset['id'],'thumbnail_url':'/api/media/'+asset['id']+'/thumbnail'}

def usable_range(slot,asset):
    value=(slot.get('ranges') or {}).get(asset['id'])
    start=float(value['start']) if value else 0.0
    end=float(value['end']) if value else float(asset['actual_duration'])
    if not all(math.isfinite(x) for x in (start,end)) or start<0 or end-start<.1 or end>float(asset['actual_duration'])+.001:
        raise service.DomainError('使用区间需在镜头时长内，且至少保留0.1秒',422)
    if value and value.get('asset_sha256') and value['asset_sha256']!=asset['sha256']:
        raise service.DomainError('镜头内容已变化，请重新选择使用区间',409)
    return {'start':start,'end':end,'duration':round(end-start,6),'custom':bool(value),'note':value.get('note','') if value else ''}

def present(state, material, plan, usage=None):
    result = copy.deepcopy(plan)
    notes_path=production.folder(state['id'])/'material-observations.json'
    observations=json.loads(notes_path.read_text(encoding='utf-8')) if notes_path.exists() else {}
    lookup = {a['id']:asset_view(a) for a in db.rows('SELECT * FROM assets WHERE product_id=?',(material['id'],))} if material else {}
    for i,(slot,row) in enumerate(zip(result['slots'],state['document']['segments'])):
        slot.update(zh=row['script_zh'],th=row['script_th'],role=row['role'],requirement=row['material_description'],
            speaker=next(iter(production.speaker_map({'segments':[row]}))),reference_start=row.get('start'),reference_end=row.get('end'))
        slot['category_suggestion']=category_suggestion(row,material['categories'] if material else [])
        slot['ranges']=slot.get('ranges') or {}
        slot['candidates']=[copy.deepcopy(lookup.get(key)) or {'id':key,'available':False,'eligible':False,'status':'missing'} for key in slot['asset_ids']]
        for a in slot['candidates']:
            if a.get('available'):
                try:a['usable_range']=usable_range(slot,a);a['range_valid']=True
                except service.DomainError as e:a.update(range_valid=False,eligible=False,range_error=str(e))
        slot['eligible_count']=sum(a['eligible'] for a in slot['candidates'])
        note=observations.get(slot['id'])
        slot['observation']=note if note and note['context']==observation_context(plan,slot) else None
    result['material']=material
    result['name']=state['name']
    result['reference']=production.view(state)['reference']
    result['saved_framework']=state['saved']
    result['proposal_config']=copy.deepcopy(service.product(material['id'])['config']) if material else proposed_config()
    result['summary']={'total':len(result['slots']), 'with_candidates':sum(bool(s['asset_ids']) for s in result['slots']),
        'with_eligible':sum(s['eligible_count']>0 for s in result['slots']),
        'unique_assets':len({key for s in result['slots'] for key in s['asset_ids']})}
    result['audio_ready']=state['stage']=='audio_ready'
    result['render_ready']=False  # Renderer and audio fit are separate acceptance steps.
    result['grouping_method']='按画面要求关键词预分组，可逐段修改；不是新的 AI 视觉识别结果。'
    result['picture_usage']=usage_summary(usage if usage is not None else usage_snapshot(state,material))
    return result

def observation_context(plan,slot):
    value=[plan['framework_digest'],slot['category'],slot['asset_ids']]
    if slot.get('ranges'):value.append(slot['ranges'])
    return hashlib.sha256(service.json_text(value).encode()).hexdigest()

def save_observations(identifier,product_id,revision,notes,actor):
    with production.LOCK:
        state,material=context(identifier,product_id);plan=read(state,material)
        if revision!=plan['revision']:raise service.DomainError('素材安排已更新，请重新核对代表画面',409)
        slots={s['id']:s for s in plan['slots']}
        if len({n['slot_id'] for n in notes})!=len(notes) or any(n['slot_id'] not in slots for n in notes):raise service.DomainError('分镜问题记录不匹配',422)
        target=production.folder(identifier)/'material-observations.json'
        values=json.loads(target.read_text(encoding='utf-8')) if target.exists() else {}
        for n in notes:
            values[n['slot_id']]={'note':n['note'],'method':'representative_frame_check','context':observation_context(plan,slots[n['slot_id']]),'actor':actor,'updated':db.now()}
        service.atomic_json(target,values)
        return present(state,material,plan)

def get(identifier, product_id):
    with production.LOCK:
        state,material=context(identifier,product_id)
        return present(state,material,read(state,material))

def save(identifier,product_id,body,actor):
    with production.LOCK:
        state,material=context(identifier,product_id)
        current=read(state,material)
        if body['revision']!=current['revision'] or body['framework_digest']!=current['framework_digest']:
            raise service.DomainError('素材安排已在其他页面更新，请刷新后再保存',409)
        slots=copy.deepcopy(body['slots'])
        expected=[s['id'] for s in current['slots']]
        if [s['id'] for s in slots]!=expected:
            raise service.DomainError('分镜数量或顺序与当前框架不一致',422)
        names=material['categories'] if material else [n for n,_ in CATEGORIES]
        owned={a['id']:a for a in db.rows('SELECT * FROM assets WHERE product_id=?',(material['id'],))} if material else {}
        for slot,old in zip(slots,current['slots']):
            if slot.get('ranges') is None:
                slot['ranges']={k:v for k,v in (old.get('ranges') or {}).items() if k in slot['asset_ids']}
            if any(k not in slot['asset_ids'] for k in slot['ranges']):raise service.DomainError('使用区间只能属于本段已选镜头',422)
            if slot['category'] and slot['category'] not in names:
                raise service.DomainError('请选择当前产品素材库的分类',422)
            if len(set(slot['asset_ids']))!=len(slot['asset_ids']):
                raise service.DomainError('同一分镜中不能重复加入相同镜头',422)
            for key in slot['asset_ids']:
                asset=owned.get(key)
                if not asset: raise service.DomainError('候选镜头不属于当前产品素材库',409)
                if not asset_view(asset)['available'] or asset['status']=='rejected' or asset['quality']!='ok':
                    raise service.DomainError('候选镜头已不可用、被拒绝或质量异常，请移除后保存',409)
                if key in slot['ranges']:
                    usable_range(slot,asset)
                    slot['ranges'][key]['asset_sha256']=asset['sha256']
        unchanged=[{k:s[k] for k in ('id','category','asset_ids')} | {'ranges':s.get('ranges') or {}} for s in current['slots']]
        if path(identifier).exists() and slots==unchanged and current['material_product_id']==(material['id'] if material else None):
            return present(state,material,current)
        current.update(revision=current['revision']+1,slots=slots,material_product_id=material['id'] if material else None,
                       updated=db.now(),updated_by=actor)
        service.atomic_json(path(identifier),current)
        return present(state,material,current)

def propose(identifier,product_id):
    """Read-only proposal, never overwrites saved human selections."""
    from . import picture_usage
    with production.LOCK:
        state,material=context(identifier,product_id)
        if not material:raise service.DomainError('先关联本产品素材库',409)
        usage=usage_snapshot(state,material)
        result=present(state,material,read(state,material),usage)
    checks=picture_usage.checker(usage)
    rows=db.rows("SELECT * FROM assets WHERE product_id=? AND status IN ('pending','approved') AND quality='ok' ORDER BY CASE status WHEN 'approved' THEN 0 ELSE 1 END,confidence DESC,id",(result['material']['id'],))
    choices={}
    for a in rows:
        if asset_view(a)['available']:choices.setdefault(a['category'],[]).append(a)
    used=set();excluded=[]
    for slot in result['slots']:
        if slot['asset_ids']:used.update(slot['asset_ids']);continue
        group=choices.get(slot['category'],[])
        group=sorted(group,key=lambda a:a['id'] in used)
        selected=[];sources=set()
        for a in group:
            verdict=checks.check_pool(slot['id'],a,0,float(a['actual_duration']))
            if not verdict['allowed']:
                excluded.append({'slot':slot['id'],'asset_id':a['id'],**verdict});continue
            if a['source_id'] in sources:continue
            selected.append(a['id']);sources.add(a['source_id'])
            if len(selected)==3:break
        slot['asset_ids']=selected;used.update(selected)
    return {'slots':[{k:s[k] for k in ('id','category','asset_ids')} for s in result['slots']],
            'revision':result['revision'],'framework_digest':result['framework_digest'],
            'picture_usage':usage_summary(usage),'excluded':excluded,
            'warnings':([] if usage['status']=='ready' else [usage['reason']])}
