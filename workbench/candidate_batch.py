"""Resumable candidate auditions. Paid synthesis is explicit and row-scoped.

Jobs never publish formal media. Human decisions and reversible adoption are
separate; a gap is an exception, never a successful alignment.
"""
import copy
import math
import re
import threading
import time
from urllib.parse import quote
from . import (candidate_audio as audio, alignment_review as review, audio_timeline,
    framework_intake, master_audio, master_alignment as alignment, production, service)

VERSION = 'candidate-batch-v1'
LOCK = threading.RLock()
RUN_LOCK = threading.Lock()
RATE = 32000

def _folder(identifier, job_id):
    if not audio._hex(job_id): raise service.DomainError('批量试听编号无效',422)
    root=production.folder(identifier)
    return service.safe_path(root/'candidate-batches'/job_id[:24],[root])

def _read(identifier,product_id,job_id):
    production.read(identifier,product_id)
    value=review._read(_folder(identifier,job_id)/'job.json')
    if (value.get('id'),value.get('production_id'),value.get('product_id'),value.get('version')) != (job_id,identifier,product_id,VERSION):
        raise service.DomainError('批量试听不属于当前工程',409)
    return value

def _save(job):
    job['updated']=time.time()
    service.atomic_json(_folder(job['production_id'],job['id'])/'job.json',job)

def _public(job):
    result=copy.deepcopy(job)
    for item in result['items']:
        item.pop('snapshot',None)
        item.pop('files',None)
        item.pop('candidate',None)
    result.pop('actor',None)
    result['counts']={s:sum(i['status']==s for i in job['items']) for s in ('pending','running','ready','gap','failed')}
    result['preview_only']=True
    return result

def _current(job,item):
    with production.LOCK:
        now=audio._snapshot(job['production_id'],job['product_id'],item['slot_id'],item['body'])
        if now != item['snapshot']:raise service.DomainError('候选或原片依据已变化，请重新选择当前版本',409)
    return now

def _validate_files(job,item):
    directory=_folder(job['production_id'],job['id'])/item['slot_id']
    if not item.get('files'):raise service.DomainError('试听文件尚未完整生成',409)
    for name,sha in item['files'].items():
        if name not in ('audio.wav','padded.wav','preview.mp4'):raise service.DomainError('试听文件记录无效',409)
        path=service.safe_path(directory/name,[production.folder(job['production_id'])])
        if not path.is_file() or service.file_hash(path)!=sha:raise service.DomainError('试听文件已变化，停止采用',409)
    if audio_timeline.samples(directory/'audio.wav')!=item['row']['preview_samples']:
        raise service.DomainError('试听采样校验失败',409)

def get(identifier,product_id):
    production.read(identifier,product_id)
    root=production.folder(identifier)
    latest=root/'candidate-batch-current.json'
    job=None
    if latest.is_file():
        with LOCK:
            job=_read(identifier,product_id,review._read(latest)['id'])
            if job['status']!='adopted':
                for item in job['items']:
                    try:_current(job,item);item['stale']=False
                    except service.DomainError:item['stale']=True
            job=_public(job)
    from . import candidate_adoption
    return {'job':job,'history':candidate_adoption.history(identifier,product_id)}

def start(identifier,product_id,body,actor,*,background=True):
    if not isinstance(body,dict) or set(body)!={'plan_id','document_digest','items'}:
        raise service.DomainError('批量请求字段无效',422)
    items=body['items']
    if not isinstance(items,list) or not 1<=len(items)<=40:
        raise service.DomainError('每次请选择1至40个候选片段',422)
    seen=set(); rows=[]
    with production.LOCK:
        for item in items:
            if not isinstance(item,dict) or set(item)!={'slot_id','candidate_id','revision'}:
                raise service.DomainError('候选选择字段无效',422)
            sid=item['slot_id']
            if not isinstance(sid,str) or not re.fullmatch(r'S\d{3}',sid) or sid in seen:
                raise service.DomainError('候选编号无效或重复',422)
            seen.add(sid)
            request={k:body[k] for k in ('plan_id','document_digest')}|{k:item[k] for k in ('candidate_id','revision')}
            audio._validate(request,actor)
            snapshot=audio._snapshot(identifier,product_id,sid,request)
            candidate=review._latest(review._store(identifier,product_id),sid)
            if candidate.get('applied'):raise service.DomainError('该候选已采用，请选择待重配片段',409)
            rows.append({'slot_id':sid,'body':request,'snapshot':snapshot,'candidate':copy.deepcopy(candidate),
                         'status':'pending','auditioned':False,'approved':False})
    rows.sort(key=lambda i:i['slot_id'])
    job_id=audio._hash([VERSION,identifier,product_id,[r['snapshot'] for r in rows]])
    if not RUN_LOCK.acquire(blocking=False):raise service.DomainError('已有候选批次正在处理，请等待完成后续跑',409)
    handed_off=False
    try:
        with LOCK:
            path=_folder(identifier,job_id)/'job.json'
            if path.is_file():
                job=_read(identifier,product_id,job_id)
                if job['status']=='adopted':raise service.DomainError('该批次已经采用',409)
                for item in job['items']:
                    _current(job,item)
                    if item['status'] in ('ready','gap'):_validate_files(job,item)
            else:
                job={'version':VERSION,'id':job_id,'production_id':identifier,'product_id':product_id,
                     'items':rows,'created':time.time(),'actor':actor}
            job['status']='running';_save(job)
            service.atomic_json(production.folder(identifier)/'candidate-batch-current.json',{'id':job_id})
        if background:
            thread=threading.Thread(target=_run,args=(identifier,product_id,job_id),daemon=True)
            thread.start()
            handed_off=True
            return _public(job)
        handed_off=True
        _run(identifier,product_id,job_id)
        return _public(_read(identifier,product_id,job_id))
    except Exception:
        if not handed_off:RUN_LOCK.release()
        raise

def _source_video(identifier,product_id):
    state=production.read(identifier,product_id)
    intake=production.reference_intake_id(state)
    if not intake:raise service.DomainError('原片尚未关联',409)
    framework_intake.read(intake,product_id)
    return service.safe_path(framework_intake.folder(intake)/'source.video',[framework_intake.folder(intake)])

def _video(source,audio_path,target,row):
    # Missing picture is rendered black, never frozen/looped to imply a fit.
    gap=max(0,row['duration']-row['covered_duration'])
    vf=f"setpts=(PTS-STARTPTS)/{row['picture_speed']},scale=480:-2,setsar=1,fps=30"
    if gap>1/RATE:vf+=f',tpad=stop_mode=add:stop_duration={gap:.6f}:color=black'
    master_audio._run(['-v','error','-y','-ss',row['source_start'],'-t',row['source_end']-row['source_start'],
        '-i',source,'-i',audio_path,'-map','0:v:0','-map','1:a:0','-vf',vf,
        '-c:v','libx264','-preset','ultrafast','-crf','24','-pix_fmt','yuv420p','-c:a','aac',
        '-t',row['duration'],'-movflags','+faststart',target],timeout=120)

def _trim_silent_tail(path,max_samples):
    """Remove at most 1 ms of exact zero PCM; never relax alignment tolerance."""
    pcm=master_audio._pcm(path)
    excess=len(pcm)//2-max_samples
    if max_samples<=0 or not 0<excess<=RATE//1000 or any(pcm[-excess*2:]):return 0
    master_audio._write_wav(path,pcm[:-excess*2])
    return excess


def _process(job,item):
    i,p,sid=job['production_id'],job['product_id'],item['slot_id']
    snapshot=_current(job,item)
    value=audio.generate(i,p,sid,item['body'],job['actor'])
    source=audio.artifact(i,p,sid,value['audio_id'])
    directory=_folder(i,job['id'])/sid;directory.mkdir(parents=True,exist_ok=True)
    count=audio_timeline.samples(source)
    candidates,limited=master_audio._detect(source,count,value['audio_id'],sid)
    # Whole-silence audio is not a valid narration; never manufacture a success.
    if any(c['edge']=='whole_silence' for c in candidates):raise service.DomainError('候选音频近乎全静音，请重新核对配音',422)
    spans=master_audio._kept_ranges(count,candidates)
    removed=count-sum(b-a for a,b in spans)
    duration=(count-removed)/RATE
    speed=audio._alignment(duration,snapshot['source_duration_sec'])['voice_speed']
    mapping,rendered=master_audio._render(source,directory/'audio.wav',spans,speed,directory)
    tail_trim=_trim_silent_tail(directory/'audio.wav',math.floor(snapshot['source_duration_sec']/.8*RATE+1e-7))
    rendered-=tail_trim
    actual=rendered/RATE
    picture=max(.8,min(1,snapshot['source_duration_sec']/actual))
    plan=review._read(review._path(i,alignment.PLAN_NAME))
    previous=next(r for r in plan['slots'] if r['id']==sid)
    window={k:previous[k] for k in ('source_start','source_end','speech_source_start','speech_source_end')}
    layout=alignment._layout(window,actual,picture)
    blocked=max(layout['gap_seconds'],layout['speech_overrun_seconds'])>1/RATE
    row=window|layout|{'id':sid,'speaker':snapshot['binding']['speaker'],'language':'th',
        'source_duration':window['source_end']-window['source_start'], 'original_audio_duration':count/RATE,
        'trimmed_audio_duration':duration,'preview_id':None,'preview_sha256':service.file_hash(directory/'audio.wav'),
        'preview_samples':rendered,'preview_duration':actual,'voice_speed':speed,'picture_speed':picture,
        'audio_offset_seconds':0,'candidate_ids':[c['id'] for c in candidates],'removed_seconds':removed/RATE,
        'status':'red' if blocked else 'yellow' if speed>1.25 or picture<1 else 'green',
        'mode':'align','review_status':'pending','auditioned':False,'requires_audition':True,
        'boundary_shift_seconds':0,'message':'仍有差值，不能采用' if blocked else '待试听音画并确认',
        'detection_limited':limited,'silent_tail_trim_samples':tail_trim,'silent_tail_trim_seconds':tail_trim/RATE}
    alignment._copy_with_padding(directory/'audio.wav',directory/'padded.wav',
        round(row['trailing_padding_seconds']*RATE),round(row['leading_padding_seconds']*RATE))
    _video(_source_video(i,p),directory/'padded.wav',directory/'preview.mp4',row)
    _current(job,item)
    return {'status':'gap' if blocked else 'ready','row':row,'audio_id':value['audio_id'],
            'cached':value['cached'],'usage_characters':value['usage_characters'],
            'zh':item['candidate']['zh'],'th':item['candidate']['th'],
            'files':{name:service.file_hash(directory/name) for name in ('audio.wav','padded.wav','preview.mp4')},
            'preview_url':f'/api/browser/production/{i}/master/candidate-batch/{job["id"]}/{sid}/preview.mp4?product_id='+quote(p,safe=''),
            'auditioned':False,'approved':False,'message':row['message']}

def _run(identifier,product_id,job_id):
    try:
        job=_read(identifier,product_id,job_id)
        for index in range(len(job['items'])):
            with LOCK:
                job=_read(identifier,product_id,job_id);item=job['items'][index]
                if item['status'] in ('ready','gap'):continue
                item.update(status='running',approved=False,auditioned=False);_save(job)
            try:result=_process(job,item)
            except service.DomainError as e:result={'status':'failed','message':str(e),'http_status':e.status}
            except Exception:result={'status':'failed','message':'本段处理未完成，已保留其他结果；可重试失败项。'}
            with LOCK:
                job=_read(identifier,product_id,job_id);job['items'][index].update(result);_save(job)
        with LOCK:
            job=_read(identifier,product_id,job_id)
            job['status']='partial' if any(i['status']=='failed' for i in job['items']) else 'complete'
            _save(job)
    finally:RUN_LOCK.release()

def artifact(identifier,product_id,job_id,slot_id,name):
    if name not in ('audio.wav','padded.wav','preview.mp4'):raise service.DomainError('试听文件不存在',404)
    with LOCK:
        job=_read(identifier,product_id,job_id)
        item=next((x for x in job['items'] if x['slot_id']==slot_id),None)
        if not item or item['status'] not in ('ready','gap'):raise service.DomainError('本段试听未就绪',409)
        _current(job,item);_validate_files(job,item)
        return _folder(identifier,job_id)/slot_id/name

def decide(identifier,product_id,job_id,slot_id,action,actor):
    if action not in ('audition','approve','reject'):raise service.DomainError('试听审核动作无效',422)
    with LOCK:
        job=_read(identifier,product_id,job_id)
        if job['status'] in ('running','adopted'):raise service.DomainError('当前批次暂不可审核',409)
        item=next((x for x in job['items'] if x['slot_id']==slot_id),None)
        if not item or item['status'] not in ('ready','gap'):raise service.DomainError('试听未就绪',409)
        _current(job,item);_validate_files(job,item)
        if action=='approve' and (not item.get('auditioned') or item['status']!='ready'):
            raise service.DomainError('请先完整试听并解决差值，再确认采用',409)
        if action=='audition':item.update(auditioned=True,audition_actor=actor,audition_at=time.time())
        else:item.update(approved=action=='approve',rejected=action=='reject',review_actor=actor,review_at=time.time())
        _save(job)
        return _public(job)

def recover():
    for path in production.root().glob('*/candidate-batches/*/job.json'):
        job=review._read(path)
        if job.get('version')==VERSION and job.get('status')=='running':
            job['status']='interrupted'
            for item in job['items']:
                if item['status']=='running':item['status']='failed';item['message']='运行中断，可续跑；已有语音缓存会复用。'
            _save(job)
