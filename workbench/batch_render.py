"""Persistent local picture-check exports; never claims finished narrated video."""
import hashlib,json,math,os,re,subprocess,sys,threading,uuid
from pathlib import Path
from . import service,production,batch_plans,db

LOCK=threading.RLock()
METHOD='ffmpeg-picture-check-720x1280-30-v1'
def folder(identifier,batch_id):
    if not re.fullmatch(r'[a-f0-9]{32}',batch_id):raise service.DomainError('批次编号无效',422)
    return production.folder(identifier)/'batch-renders'/batch_id
def load(path,default=None):
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else default
def get(identifier,product_id,batch_id):
    batch=batch_plans.get(identifier,product_id,batch_id);root=folder(identifier,batch_id)
    state=load(root/'status.json',{'status':'not_started','message':'尚未导出画面检查片','done':0,'total':batch['actual_count'],'outputs':[]})
    if state['status']=='ready' and (not (root/'picture-checks.zip').is_file() or not (root/'manifest.json').is_file() or any(not (root/o['name']).is_file() for o in state.get('outputs',[]))):
        state=state|{'status':'failed','message':'部分导出文件已缺失，可重试恢复；原素材与片段缓存保留。'}
    return state|{'stale':batch['stale'],'kind':'silent_picture_check','final_video':False,
        'explanation':'只按选用区间拼接画面，去除素材原声；没有新泰语口播、最终字幕或BGM，不是发布成片。',
        'batch_id':batch_id}

def prepare(batch,owned):
    clips={};variants=[]
    for variant in batch['variants']:
        timeline=[];cursor=0
        ranges=variant.get('clips')
        if not ranges:raise service.DomainError('旧组合没有使用区间，请重新生成组合后导出',409)
        for slot,r in zip(batch['slots'],ranges):
            asset=owned[r['asset_id']]
            frames=math.floor((r['end']-r['start'])*30+1e-6)
            if frames<1:raise service.DomainError('所选区间太短，无法导出',409)
            key=batch_plans.digest([METHOD,asset['sha256'],r['start'],frames])
            clips[key]={'key':key,'asset_id':asset['id'],'sha256':asset['sha256'],'path':str(service.data_path(asset['path'])),'start':r['start'],'frames':frames}
            timeline.append({'slot_id':slot['id'],'asset_id':asset['id'],'clip_key':key,'source_start':r['start'],
                'selected_end':r['end'],'frames':frames,'timeline_start_frame':cursor,'timeline_end_frame':cursor+frames})
            cursor+=frames
        variants.append({'id':variant['id'],'frames':cursor,'duration':cursor/30,'timeline':timeline})
    return clips,variants

def start(identifier,product_id,batch_id):
    with production.LOCK,LOCK:
        batch=batch_plans.get(identifier,product_id,batch_id)
        if batch['stale']:raise service.DomainError('组合已过期，请按当前素材安排重新生成后导出',409)
        if not batch['variants']:raise service.DomainError('没有可导出的完整组合',409)
        root=folder(identifier,batch_id);prior=get(identifier,product_id,batch_id)
        if prior['status'] in {'running','cancelling','ready'}:return prior
        for kind in ('batch-renders','voiced-renders','master-renders'):
            for p in production.root().glob('*/'+kind+'/*/status.json'):
                if load(p,{}).get('status') in {'running','cancelling'}:raise service.DomainError('已有批次正在导出，请完成或停止后再开始',409)
        plan,owned,_,_,_=batch_plans.inspect(identifier,product_id)
        clips,variants=prepare(batch,owned);root.mkdir(parents=True,exist_ok=True)
        run_id=uuid.uuid4().hex
        request={'run_id':run_id,'method':METHOD,'clips':clips,'variants':variants,'batch_id':batch_id,
            'ffmpeg':str(service.settings()['engine']/'tools/ffmpeg/bin/ffmpeg.exe'),
            'cache':str(service.settings()['data']/'render-cache'), 'created':db.now()}
        service.atomic_json(root/'request.json',request)
        service.atomic_json(root/'status.json',{'status':'running','run_id':run_id,'message':'正在准备片段','done':0,'total':len(variants),'clips_done':0,'clips_total':len(clips),'outputs':[]})
        threading.Thread(target=run,args=(root,run_id),daemon=True).start()
        return get(identifier,product_id,batch_id)

def run(root,run_id):
    try:
        with (root/'render.log').open('ab') as log:
            child=subprocess.Popen([sys.executable,'-B','-m','workbench.batch_render_worker',str(root/'request.json')],cwd=Path(__file__).resolve().parent.parent,
                env=dict(os.environ,PYTHONUTF8='1'),stdout=log,stderr=log,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            try:code=child.wait(timeout=7200)
            except subprocess.TimeoutExpired:
                if os.name=='nt':subprocess.run(['taskkill.exe','/PID',str(child.pid),'/T','/F'],capture_output=True,creationflags=subprocess.CREATE_NO_WINDOW)
                else:child.kill()
                child.wait();raise
            if code:raise RuntimeError('render failed')
    except Exception:
        state=load(root/'status.json',{})
        if state.get('run_id')==run_id and state.get('status') in {'running','cancelling'}:service.atomic_json(root/'status.json',state|{'status':'failed','message':'导出中断，已完成片段保留；可重试继续。'})

def cancel(identifier,product_id,batch_id):
    with production.LOCK, LOCK:
        state=get(identifier,product_id,batch_id);root=folder(identifier,batch_id)
        if state['status']=='running':
            service.atomic_json(root/'cancel.json',{'run_id':state['run_id']})
            state=load(root/'status.json');service.atomic_json(root/'status.json',state|{'status':'cancelling','message':'正在停止，已完成片段将保留'})
        return get(identifier,product_id,batch_id)

def artifact(identifier,product_id,batch_id,name):
    state=get(identifier,product_id,batch_id);root=folder(identifier,batch_id)
    allowed={o['name'] for o in state.get('outputs',[])}
    if state['status']=='ready':allowed|={'picture-checks.zip','manifest.json'}
    if name not in allowed:raise service.DomainError('导出文件尚未就绪或不存在',404)
    path=root/name
    if not path.is_file():raise service.DomainError('导出文件缺失，请重新生成',404)
    return path

def recover():
    for p in production.root().glob('*/batch-renders/*/status.json'):
        state=load(p,{})
        if state.get('status') in {'running','cancelling'}:service.atomic_json(p,state|{'status':'failed','message':'服务重启中断导出，可重试；已有片段缓存保留。'})
