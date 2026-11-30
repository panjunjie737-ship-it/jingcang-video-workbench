"""Read-only sampled OCR evidence. Never grants material approval."""
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import uuid
from pathlib import Path
from . import db, service, production, material_plan

LOCK = threading.RLock()
METHOD = 'windows-ocr-range-samples-v1'
LIMITATION = '每个选用区间抽查4帧，不是逐帧审核。未识别到字不等于无字幕；不检测去字幕修补痕迹，不自动判断瓶身品牌一致，不改变素材审核状态。'

def directory(identifier):
    return production.folder(identifier) / 'material-quality'

def read_json(path, default):
    return json.loads(path.read_text(encoding='utf-8-sig')) if path.exists() else default

def snapshot(plan):
    entries = {}
    for slot in plan['slots']:
        for asset in slot['candidates']:
            if not asset.get('available') or not asset.get('range_valid',True):
                raise service.DomainError('存在不可用镜头或失效区间，请先修正素材安排',409)
            r = material_plan.usable_range(slot,asset)
            identity = [asset['id'],asset['sha256'],r['start'],r['end']]
            key = hashlib.sha256(service.json_text(identity).encode()).hexdigest()[:32]
            item = entries.setdefault(key, {'key':key,'asset_id':asset['id'],'sha256':asset['sha256'],
                'start':r['start'],'end':r['end'],'slots':[],'brand_review_slots':[]})
            item['slots'].append(slot['id'])
            if slot['category']=='产品包装' or any(word in slot.get('requirement','') for word in ('包装','瓶身','品牌','产品近景','拿起产品','手持产品','产品囤货','产品特写','展示产品')):
                item['brand_review_slots'].append(slot['id'])
    signature = hashlib.sha256(service.json_text([METHOD,plan['framework_digest'],plan['material_product_id'],entries]).encode()).hexdigest()
    return entries,signature

def status(identifier,product_id):
    plan = material_plan.get(identifier,product_id)
    root = directory(identifier)
    task = read_json(root/'status.json',{'status':'not_started','message':'尚未检查候选画面文字'})
    report = read_json(root/'report.json',None)
    if report:
        try:report['stale'] = report['signature'] != snapshot(plan)[1]
        except service.DomainError:report['stale'] = True
    return task | {'report':report,'limitation':LIMITATION}

def start(identifier,product_id,revision):
    with production.LOCK,LOCK:
        plan = material_plan.get(identifier,product_id)
        if plan['revision'] != revision:raise service.DomainError('素材安排已更新，请刷新后检查',409)
        entries,signature = snapshot(plan)
        if not entries:raise service.DomainError('先加入候选镜头并保存',409)
        if len(entries)>500:raise service.DomainError('单次最多检查500个不同使用区间，请减少候选后重试',422)
        root = directory(identifier)
        for p in (service.settings()['data']/'framework-production').glob('*/material-quality/status.json'):
            if read_json(p,{}) .get('status') == 'running':
                if p.parent==root:return status(identifier,product_id)
                raise service.DomainError('已有画面文字检查正在运行，请稍后再试',409)
        owned = {a['id']:a for a in db.rows('SELECT * FROM assets WHERE product_id=?',(plan['material_product_id'],))}
        request_entries=[]
        for item in entries.values():
            a=owned.get(item['asset_id'])
            if not a or a['sha256']!=item['sha256']:raise service.DomainError('候选内容已变化，请刷新',409)
            request_entries.append(item | {'path':str(service.data_path(a['path']))})
        run_id=uuid.uuid4().hex;run=root/run_id;run.mkdir(parents=True)
        request={'method':METHOD,'run_id':run_id,'signature':signature,'revision':revision,'created':db.now(),
            'entries':request_entries,'ffmpeg':str(service.settings()['engine']/'tools/ffmpeg/bin/ffmpeg.exe')}
        service.atomic_json(run/'request.json',request)
        service.atomic_json(root/'status.json',{'status':'running','message':'正在抽取选用区间内的画面','done':0,'total':len(entries)*4,'run_id':run_id})
        threading.Thread(target=run_scan,args=(run,),daemon=True).start()
        return status(identifier,product_id)

def run_scan(run):
    try:
        with (run/'worker.log').open('ab') as log:
            child=subprocess.Popen([sys.executable,'-B','-m','workbench.material_quality_worker',str(run/'request.json')],
                cwd=Path(__file__).resolve().parent.parent,stdout=log,stderr=log,
                env=dict(os.environ,PYTHONUTF8='1'),creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            try:code=child.wait(timeout=1800)
            except subprocess.TimeoutExpired:
                if os.name=='nt':subprocess.run(['taskkill.exe','/PID',str(child.pid),'/T','/F'],capture_output=True,creationflags=subprocess.CREATE_NO_WINDOW)
                else:child.kill()
                child.wait();raise
        if code:raise RuntimeError('worker failed')
    except Exception:
        if read_json(run.parent/'status.json',{}).get('run_id')==run.name:
            service.atomic_json(run.parent/'status.json',{'status':'failed','message':'本地文字检查未完成，可重试；上次记录保留。请确认本机Windows OCR和FFmpeg可用。','run_id':run.name})

def recover():
    for p in (service.settings()['data']/'framework-production').glob('*/material-quality/status.json'):
        if read_json(p,{}).get('status')=='running':
            service.atomic_json(p,{'status':'failed','message':'服务重启，文字检查已中断，请重试；旧记录保留。'})

def frame(identifier,product_id,run_id,name):
    production.read(identifier,product_id)
    if not re.fullmatch(r'[a-f0-9]{32}',run_id) or not re.fullmatch(r'[a-f0-9]{32}-[0-3]\.jpg',name):
        raise service.DomainError('检查画面编号无效',422)
    p=directory(identifier)/run_id/name
    if not p.is_file():raise service.DomainError('检查画面不存在',404)
    return p

def summary(report):
    entries=list(report['entries'].values())
    return {'ranges':len(entries),'frames':sum(len(e['frames']) for e in entries),
        'with_text':sum(any(f['lines'] for f in e['frames']) for e in entries),
        'subtitle_suspects':sum(any(l['subtitle_zone'] for f in e['frames'] for l in f['lines']) for e in entries),
        'failed_ranges':sum(any(f.get('error') for f in e['frames']) for e in entries),
        'brand_review_ranges':sum(bool(e.get('brand_review_slots')) for e in entries),
        'short_ranges':sum(e['end']-e['start']<1 for e in entries)}
