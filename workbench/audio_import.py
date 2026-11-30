"""Resumable, bounded local uploads; publish a complete immutable narration bundle."""
import json
import re
import subprocess
import threading
import uuid
import zipfile
from pathlib import Path
from . import service, production, material_plan, minimax_audio, copy_export, audio_timeline

EXTENSIONS = {'.wav', '.mp3', '.m4a', '.aac', '.flac', '.ogg'}

def folder(identifier, run_id):
    if not re.fullmatch(r'[a-f0-9]{32}', run_id): raise service.DomainError('导入编号无效',422)
    return production.folder(identifier)/'audio-imports'/run_id

def read(identifier, product_id, run_id):
    production.read(identifier,product_id)
    try:return json.loads((folder(identifier,run_id)/'status.json').read_text(encoding='utf-8'))
    except FileNotFoundError:raise service.DomainError('音频导入任务不存在',404)

def write(identifier, state): service.atomic_json(folder(identifier,state['id'])/'status.json',state)

def public(state): return {k:v for k,v in state.items() if k not in {'identity'}}

def current(identifier, product_id):
    state, _ = material_plan.context(identifier,product_id)
    rows = state['document']['segments']
    statuses = [json.loads(p.read_text(encoding='utf-8')) for p in (production.folder(identifier)/'audio-imports').glob('*/status.json')]
    latest = max(statuses,key=lambda s:s['created'],default=None)
    return {'identity':audio_timeline.identity(state),'voice_revision':state.get('voice_revision',0),
        'slots':[{'id':f'S{i:03d}', 'speaker':next(iter(production.speaker_map({'segments':[r]}))),
                  'zh':r['script_zh'],'th':r['script_th']} for i,r in enumerate(rows,1)],
        'latest':public(latest) if latest else None}

def begin(identifier,product_id,body):
    with production.LOCK:
        state,_=material_plan.context(identifier,product_id)
        if state['stage'] in {'saving','generating'}:raise service.DomainError('请等待当前口播任务结束',409)
        info=current(identifier,product_id)
        if body['identity']!=info['identity'] or body['voice_revision']!=info['voice_revision']:
            raise service.DomainError('文案或音色安排已改变，请刷新后导入',409)
        latest=info['latest']
        if latest and latest['status'] in {'uploading','processing'}:raise service.DomainError('已有音频导入任务，请继续或取消后再导入',409)
        files=sorted(body['files'],key=lambda f:f['slot_id'])
        if [f['slot_id'] for f in files]!=[s['id'] for s in info['slots']]:raise service.DomainError('请为每段文案各提供一个音频，不能缺段或重复',422)
        if sum(f['size'] for f in files)>256*1024*1024:raise service.DomainError('整批音频不能超过256MB',422)
        for f in files:
            if Path(f['name']).suffix.lower() not in EXTENSIONS:raise service.DomainError('不支持此音频格式',422)
            if any(c in f['name'] for c in ('/','\\','\x00')):raise service.DomainError('音频文件名无效',422)
            if not 1<=f['size']<=40*1024*1024:raise service.DomainError('每个音频需在1字节至40MB之间',422)
        import time
        task={'id':uuid.uuid4().hex,'status':'uploading','created':time.time(),'identity':info['identity'],
              'voice_revision':info['voice_revision'],'files':[{**f,'uploaded':0} for f in files],
              'done':0,'total':len(files),'message':'等待分段音频上传'}
        write(identifier,task);return public(task)

def chunk(identifier,product_id,run_id,slot_id,offset,body):
    with production.LOCK:
        task=read(identifier,product_id,run_id)
        if task['status']!='uploading':raise service.DomainError('当前任务不能上传',409)
        item=next((f for f in task['files'] if f['slot_id']==slot_id),None)
        if not item:raise service.DomainError('音频不属于当前任务',404)
        if not body or len(body)>512*1024 or offset<0 or offset+len(body)>item['size']:
            raise service.DomainError('音频分块大小或位置不正确',422)
        path=folder(identifier,run_id)/(slot_id+'.input')
        size=path.stat().st_size if path.exists() else 0
        if offset<size:
            with path.open('rb') as stream:
                stream.seek(offset)
                if stream.read(len(body))!=body:raise service.DomainError('重传内容不同，请重新导入',409)
        elif offset==size:
            with path.open('ab') as stream:stream.write(body)
        else:raise service.DomainError('上传位置不连续，请重试',409)
        item['uploaded']=path.stat().st_size;write(identifier,task)
        return {'uploaded':item['uploaded']}

def check_state(identifier,product_id,task):
    state,_=material_plan.context(identifier,product_id)
    if state['stage'] in {'saving','generating'} or audio_timeline.identity(state)!=task['identity'] or state.get('voice_revision',0)!=task['voice_revision']:
        raise service.DomainError('文案、音色或口播任务已变化，本次导入未替换现有口播，请重新导入。',409)
    return state

def finish(identifier,product_id,run_id):
    with production.LOCK:
        task=read(identifier,product_id,run_id)
        if task['status'] in {'processing','ready'}:return public(task)
        if task['status'] not in {'uploading','failed'}:raise service.DomainError('该导入已取消',409)
        check_state(identifier,product_id,task)
        if any(f['uploaded']!=f['size'] for f in task['files']):raise service.DomainError('音频还未上传完整，请继续上传',409)
        task.update(status='processing',done=0,message='正在读取真实音频时长并建立分镜时轴');write(identifier,task)
        threading.Thread(target=run,args=(identifier,product_id,run_id),daemon=True).start()
        return public(task)

def cancel(identifier,product_id,run_id):
    with production.LOCK:
        task=read(identifier,product_id,run_id)
        if task['status'] in {'uploading','processing','failed'}:
            task.update(status='cancelled',message='导入已取消；原口播和素材安排保持');write(identifier,task)
        return public(task)

def run(identifier,product_id,run_id):
    root=folder(identifier,run_id)
    try:
        with production.LOCK:
            task=read(identifier,product_id,run_id);state=check_state(identifier,product_id,task)
        output=root/'bundle';output.mkdir(exist_ok=True);paths=[];total=0
        ffmpeg=service.settings()['engine']/'tools/ffmpeg/bin/ffmpeg.exe'
        for index,item in enumerate(task['files'],1):
            with production.LOCK:
                if read(identifier,product_id,run_id)['status']!='processing':return
            source=root/(item['slot_id']+'.input');path=output/(item['slot_id']+'.wav')
            if source.stat().st_size!=item['size']:raise service.DomainError('上传音频不完整，请重新导入',409)
            demuxer={'.wav':'wav','.mp3':'mp3','.m4a':'mov','.aac':'aac','.flac':'flac','.ogg':'ogg'}[Path(item['name']).suffix.lower()]
            result=subprocess.run([str(ffmpeg),'-hide_banner','-loglevel','error','-nostdin','-y','-protocol_whitelist','file,pipe','-f',demuxer,
                '-i',str(source),'-map','0:a:0','-vn','-t','121','-ac','1','-ar','32000','-c:a','pcm_s16le',str(path)],
                capture_output=True,timeout=60,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            if result.returncode:raise service.DomainError(item['slot_id']+' 无法解码为音频，请检查文件',422)
            count=audio_timeline.samples(path)
            if count<3200 or count>120*32000:raise service.DomainError(item['slot_id']+' 时长需为0.1–120秒',422)
            total+=count
            if total>600*32000:raise service.DomainError('本次整条口播超过10分钟，请检查分段录音',422)
            paths.append(path)
            with production.LOCK:
                task=read(identifier,product_id,run_id)
                if task['status']!='processing':return
                task.update(done=index,message=f'已读取 {index}/{len(task["files"])} 段实际音频');write(identifier,task)
        times=minimax_audio.combine(paths,output/'voiceover.wav')
        slots=[{'id':f'S{i:03d}','start':start,'end':end,'voice':path.name,'zh':row['script_zh'],'th':row['script_th'],
                'material_requirement':row['material_description'],'candidates':[]} for i,(row,(start,end),path) in enumerate(zip(state['document']['segments'],times,paths),1)]
        for lang in ('zh','th'):
            text='\r\n\r\n'.join(f'{i}\r\n{copy_export.timestamp(s["start"])} --> {copy_export.timestamp(s["end"])}\r\n{copy_export.lines(s[lang])}' for i,s in enumerate(slots,1))+'\r\n\r\n'
            (output/(lang+'.srt')).write_bytes(text.encode('utf-8'))
        project={'kind':'batch-render-input','framework':state['saved'],'audio':'voiceover.wav','subtitles':{'zh':'zh.srt','th':'th.srt'},
                 'slots':slots,'render_ready':False,'capcut_project_generated':False,
                 'blockers':['导入录音未做语音识别校对；请试听核对内容与角色','画面仍需按实际音轨匹配并验收'],
                 'imported_files':[{'slot_id':f['slot_id'],'name':f['name'],'sha256':service.file_hash(root/(f['slot_id']+'.input'))} for f in task['files']]}
        audio_timeline.seal(state,output,project,'imported_segments');service.atomic_json(output/'production-project.json',project)
        with zipfile.ZipFile(output/'production-package.zip','w',zipfile.ZIP_DEFLATED) as archive:
            for path in [output/'voiceover.wav',output/'zh.srt',output/'th.srt',output/'production-project.json',*paths]:archive.write(path,path.name)
            for slot in slots:archive.writestr('shots/'+slot['id']+'/',b'')
        with production.LOCK:
            task=read(identifier,product_id,run_id)
            if task['status']!='processing':return
            latest=check_state(identifier,product_id,task)
            target=production.folder(identifier)/'audio-bundles'/run_id;target.parent.mkdir(exist_ok=True)
            if target.exists():
                # Recover a crash after moving the bundle but before switching the production pointer.
                existing=json.loads((target/'production-project.json').read_text(encoding='utf-8'))
                if existing!=project or any(service.file_hash(target/p.name)!=service.file_hash(p) for p in output.iterdir() if p.name!='production-package.zip'):
                    raise service.DomainError('已有音频版本校验不一致，请新建导入',409)
            else:output.rename(target)
            latest.update(audio_bundle=run_id,stage='audio_ready',completed_segments=len(slots),
                          voice_revision=latest.get('voice_revision',0)+1,message='已导入分段口播并生成实际时轴与中泰字幕；请试听核对后检查画面时长。')
            production.write(latest)
            task.update(status='ready',message='整条音轨、中泰字幕与实际分镜时轴已保存',duration=total/32000);write(identifier,task)
    except Exception as error:
        with production.LOCK:
            task=read(identifier,product_id,run_id)
            if task['status']=='processing':
                task.update(status='failed',message=str(error) if isinstance(error,service.DomainError) else '音频导入中断，可重试；原口播和素材安排保持。');write(identifier,task)

def recover():
    for path in production.root().glob('*/audio-imports/*/status.json'):
        task=json.loads(path.read_text(encoding='utf-8'))
        if task['status']=='processing':
            production_state=json.loads((path.parents[2]/'state.json').read_text(encoding='utf-8'))
            if production_state.get('audio_bundle')==task['id']:
                task.update(status='ready',message='音频版本已保存')
            else:task.update(status='failed',message='服务重启中断导入；已上传文件保留，可重试。')
            service.atomic_json(path,task)
