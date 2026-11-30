"""Product-owned, bounded visual verification jobs; never mutates human labels/assets."""
import hashlib
import json
import os
import re
import subprocess
import threading
import uuid
from pathlib import Path
from . import service, material_evaluation as evaluation, db
from .material_visual_metrics import METHOD, POLICY

LOCK=threading.RLock()


def read(path,default):
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else default


def signature(report,labels,config):
    return hashlib.sha256(service.json_text([METHOD,POLICY,report,labels,config.get('categories')]).encode()).hexdigest()


def directory(product):return evaluation.folder(product)/'visual'


def current_model_hash():
    weights=sorted((service.settings()['engine']/'models/huggingface').rglob('open_clip_model.safetensors'))
    return service.file_hash(weights[0]) if len(weights)==1 else None


def media_stamp(product,report):
    parts=[];base=evaluation.folder(product).resolve()
    for item in report['samples']:
        path=(base/item['video']).resolve()
        if not path.is_relative_to(base) or not path.is_file():parts.append([item['id'],'missing']);continue
        stat=path.stat();parts.append([item['id'],stat.st_size,stat.st_mtime_ns])
    return hashlib.sha256(service.json_text(parts).encode()).hexdigest()


def status(product):
    r=evaluation.report(product);root=directory(product)
    task=read(root/'status.json',{'status':'not_started','message':'尚未进行视觉核验'})
    value=read(root/'report.json',None)
    if value:
        h=evaluation.labels(product,r['run_id']);cfg=service.product(product)['config']
        value['stale']=value['signature']!=signature(r,h,cfg)
        if value.get('media_stamp'):value['stale'] |= value['media_stamp']!=media_stamp(product,r)
    experiment=read(root/'experiment.json',None)
    if experiment:
        experiment['stale']=(not value or value.get('stale',True)
            or experiment.get('source_run')!=value.get('run_id')
            or experiment.get('labels_revision')!=h['revision'])
        experiment['auto_approval']=False
    return task|{'report':value,'experiment':experiment}


def start(product,body,actor):
    with LOCK,evaluation.LOCK:
        r,h=evaluation.checked(product,body);root=directory(product)
        if not 1<=len(r['samples'])<=200:raise service.DomainError('视觉抽查仅支持本批1至200条样本',422)
        for path in (service.settings()['data']/'material-evaluations').glob('*/visual/status.json'):
            if read(path,{}).get('status')=='running':
                if path.parent==root:return status(product)
                raise service.DomainError('已有视觉核验正在处理，请稍后重试',409)
        previous=status(product);cached=previous.get('report') or {}
        if (previous.get('status')=='ready' and not cached.get('stale',True)
            and cached.get('method')==METHOD and cached.get('failed')==0
            and cached.get('checked')==len(r['samples'])
            and set(cached.get('samples',{}))=={s['id'] for s in r['samples']}
            and all(s.get('state')=='checked' for s in cached['samples'].values())
            and cached.get('model_sha256') and cached['model_sha256']==current_model_hash()):
            return previous|{'reused':True,'message':'素材、审核记录和模型均未变化，已复用完整核验结果；不会重复推理，也不会自动新增审核通过。'}
        cfg=service.product(product)['config'];run=root/uuid.uuid4().hex;run.mkdir(parents=True)
        samples=[]
        for s in r['samples']:
            if not re.fullmatch(r'[A-Za-z0-9_-]{1,160}',s['id']):raise service.DomainError('样本编号无效',422)
            path=evaluation.media(product,s['id'],'video')
            samples.append(s|{'path':str(path),'sha256':service.file_hash(path)})
        request={'samples':samples,'labels':h,'config':cfg,'signature':signature(r,h,cfg),'actor':actor,
          'media_stamp':media_stamp(product,r),'engine':str(service.settings()['engine']),'created':db.now()}
        service.atomic_json(run/'request.json',request)
        service.atomic_json(root/'status.json',{'status':'running','run_id':run.name,'message':'准备本地视觉核验','done':0,'total':len(samples)})
        launch(run)
        return status(product)


def launch(run):threading.Thread(target=run_worker,args=(run,),daemon=True).start()


def run_worker(run):
    try:
        with (run/'worker.log').open('ab') as log:
            subprocess.run([str(service.settings()['engine_python']),'-B','-m','workbench.material_visual_worker',str(run/'request.json')],
              cwd=Path(__file__).resolve().parents[1],stdout=log,stderr=log,check=True,timeout=1800,
              env=dict(os.environ,PYTHONUTF8='1'),creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    except Exception as exc:
        if read(run.parent/'status.json',{}).get('run_id')==run.name:
            service.atomic_json(run.parent/'status.json',{'status':'failed','run_id':run.name,
              'message':'本地视觉核验未完成，上次结果和人工判断保留；可重试。','error_type':type(exc).__name__})


def recover():
    for path in (service.settings()['data']/'material-evaluations').glob('*/visual/status.json'):
        value=read(path,{})
        if value.get('status')=='running':service.atomic_json(path,value|{'status':'failed','message':'服务重启，视觉核验中断；上次结果保留，可重试。'})


def frame(product,run_id,name):
    if not re.fullmatch(r'[a-f0-9]{32}',run_id) or not re.fullmatch(r'[A-Za-z0-9_-]{1,160}-[0-4]\.jpg',name):
        raise service.DomainError('核验画面编号无效',422)
    path=directory(product)/run_id/name
    if not path.is_file():raise service.DomainError('核验画面不存在',404)
    return path
