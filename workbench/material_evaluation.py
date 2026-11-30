"""Product-scoped shadow evaluation. Never changes production asset approval."""
import json
import re
import threading
from pathlib import Path
from . import service

LOCK=threading.RLock()


def folder(product_id):
    service.product(product_id)
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,160}',product_id):
        raise service.DomainError('产品标识无效',422)
    return service.settings()['data']/'material-evaluations'/product_id


def report(product_id):
    base=folder(product_id)
    if not (base/'report.json').is_file():
        return {'status':'not_started','samples':[]}
    value=json.loads((base/'report.json').read_text(encoding='utf-8'))
    if value.get('product_id')!=product_id or value.get('schema')!=1:
        raise service.DomainError('抽样报告归属或版本无效',409)
    return value


def labels(product_id, run_id):
    file=folder(product_id)/'labels.json'
    value=json.loads(file.read_text(encoding='utf-8')) if file.is_file() else {'run_id':run_id,'revision':0,'items':{}}
    if value['run_id']!=run_id:
        raise service.DomainError('抽样批次已变化，不能混用旧审核',409)
    return value


def get(product_id):
    with LOCK:
        value=report(product_id)
        if value.get('status')=='not_started':return value
        human=labels(product_id,value['run_id'])
        result={k:value[k] for k in ('status','run_id','product_id','metrics','limitations')}
        result.update(revision=human['revision'],reviewed=len(human['items']),auto_approval=False)
        from . import material_admission
        result.update(material_admission.status(product_id))
        imported=material_admission.admitted(product_id,value)
        result['samples']=[{k:s[k] for k in ('id','source_group','start','end','category','quality','confidence')}
            | {'human':human['items'].get(s['id']),'deleted':s['id'] in human.get('deleted',{}),'admitted':imported.get(s['id']),
               'video_url':f"/api/products/{product_id}/evaluation/media/{s['id']}?kind=video",
               'thumbnail_url':f"/api/products/{product_id}/evaluation/media/{s['id']}?kind=thumbnail"}
            for s in value['samples']]
        from . import material_visual
        result['visual']=material_visual.status(product_id)
        return result


def media(product_id, identifier, kind):
    if kind not in {'video','thumbnail'}:raise service.DomainError('媒体类型无效',422)
    value=report(product_id)
    sample=next((s for s in value['samples'] if s['id']==identifier),None)
    if not sample:raise service.DomainError('样本不存在或不属于当前产品',404)
    base=folder(product_id).resolve()
    path=(base/sample[kind]).resolve()
    if not path.is_relative_to(base) or not path.is_file():
        raise service.DomainError('样本媒体不存在或路径异常',404)
    return path


def review(product_id,body,actor):
    with LOCK:
        value=report(product_id)
        if value.get('run_id')!=body.run_id:raise service.DomainError('抽样批次已变化，请刷新',409)
        sample=next((s for s in value['samples'] if s['id']==body.sample_id),None)
        if not sample:raise service.DomainError('样本不属于本产品',404)
        from . import material_admission
        if sample['id'] in material_admission.admitted(product_id,value):raise service.DomainError('已入库镜头请在正式素材库修改，保留入库依据',409)
        human=labels(product_id,body.run_id)
        if sample['id'] in human.get('deleted',{}):raise service.DomainError('请先从回收站恢复镜头',409)
        if body.revision!=human['revision']:raise service.DomainError('审核已更新，请刷新后继续',409)
        categories=[c['name'] for c in service.product(product_id)['config']['categories']]
        if body.category not in categories:raise service.DomainError('请选择当前产品的分类',422)
        if body.decision not in {'usable','unusable','uncertain'}:raise service.DomainError('审核决定无效',422)
        human.setdefault('history',[]).append({'sample_id':body.sample_id,'previous':human['items'].get(body.sample_id),'revision':human['revision'],'actor':actor,'at':service.db.now()})
        human['items'][body.sample_id]={'decision':body.decision,'category':body.category,'note':body.note,'actor':actor,'review_mode':'ai_assisted'}
        human['revision']+=1
        service.atomic_json(folder(product_id)/'labels.json',human)
        return get(product_id)


def checked(product_id,body):
    value=report(product_id)
    if value.get('run_id')!=body.run_id:raise service.DomainError('抽样批次已变化，请刷新',409)
    human=labels(product_id,body.run_id)
    if human['revision']!=body.revision:raise service.DomainError('审核已更新，请刷新后继续',409)
    return value,human


def selected(value,identifiers):
    if not 1<=len(identifiers)<=200 or len(set(identifiers))!=len(identifiers):raise service.DomainError('请选择1至200个不同镜头',422)
    lookup={s['id']:s for s in value['samples']}
    if any(i not in lookup for i in identifiers):raise service.DomainError('包含不属于本批次的镜头',409)
    return [lookup[i] for i in identifiers]


def batch(product_id,body,actor):
    from . import material_admission
    with LOCK:
        value,human=checked(product_id,body);samples=selected(value,body.sample_ids)
        if body.action not in {'approve','delete','restore'}:raise service.DomainError('批量操作无效',422)
        imported=material_admission.admitted(product_id,value)
        if any(s['id'] in imported for s in samples):raise service.DomainError('选中项已入正式库；请在正式素材库操作，不可覆盖入库依据',409)
        categories={c['name'] for c in service.product(product_id)['config']['categories']}
        for sample in samples:
            key=sample['id'];previous=human['items'].get(key)
            if body.action=='approve':
                if key in human.get('deleted',{}):raise service.DomainError('请先恢复已删除镜头',409)
                category=(previous or {}).get('category') or sample['category']
                if category not in categories:raise service.DomainError('分类缺失或停用，请先纠正',409)
                human['items'][key]={'decision':'usable','category':category,'note':(previous or {}).get('note',''),'actor':actor,'review_mode':'human_batch','at':service.db.now()}
            elif body.action=='delete':human.setdefault('deleted',{})[key]={'actor':actor,'at':service.db.now()}
            else:human.setdefault('deleted',{}).pop(key,None)
            human.setdefault('history',[]).append({'sample_id':key,'previous':previous,'revision':human['revision'],'actor':actor,'action':body.action,'at':service.db.now()})
        human['revision']+=1
        service.atomic_json(folder(product_id)/'labels.json',human)
        return get(product_id)
