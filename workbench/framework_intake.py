"""Local reference intake. Drafts stay separate from approved frameworks and material jobs."""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
from urllib.parse import urlsplit
import uuid

from . import service, product_browser, workflow_timing

LEGACY = Path(os.environ.get('MATERIAL_LEGACY_FRAMEWORK', Path.home()/'Documents'/'批量抓取视频框架')).resolve()
FFMPEG = (service.settings()['engine']/'tools/ffmpeg/bin/ffmpeg.exe').resolve()
NODE = Path(os.environ.get('MATERIAL_NODE', Path.home()/'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin/node.exe')).resolve()
MAX_BYTES = 500*1024*1024
MAX_DURATION_SECONDS = 300
CHUNK_BYTES = 768*1024
EXTENSIONS = {'.mp4','.mov','.mkv','.webm','.avi','.m4v'}
LOCK = threading.RLock()
SLOT = threading.Semaphore(1)
ACTIVE = {'queued','probing','transcribing','translating','downloading'}


def whisper_model():
    """Select the best installed local ASR model without using a paid API."""
    configured=os.environ.get('MATERIAL_WHISPER_MODEL','').strip()
    if configured:
        path=Path(configured).expanduser().resolve()
        if not path.is_file():raise service.DomainError('已配置的 Whisper 模型不存在，请检查本机模型路径。')
        return path
    settings=service.settings();engine=settings.get('engine')
    roots=([Path(engine).resolve()/'models'] if engine else [])+[LEGACY/'models']
    for name in ('ggml-medium.bin','ggml-small.bin'):
        for root_path in roots:
            candidate=root_path/name
            if candidate.is_file():return candidate
    raise service.DomainError('本机缺少 Whisper 转写模型，请先安装 medium 或 small 模型。')


def root():
    return service.settings()['data']/'framework-intake'


def folder(identifier):
    if not re.fullmatch(r'[a-f0-9]{32}',identifier):
        raise service.DomainError('提取任务编号无效',400)
    return root()/identifier


def read(identifier,product_id=None):
    with LOCK:
        for attempt in range(5):
            try:
                state=json.loads((folder(identifier)/'state.json').read_text(encoding='utf-8'))
                break
            except FileNotFoundError: raise service.DomainError('提取任务不存在',404)
            except PermissionError:
                if attempt==4:raise service.DomainError('文案正在落盘，请稍后重试读取',503)
                time.sleep(.03*(attempt+1))
    if product_id is not None and state['product_id']!=product_id:
        raise service.DomainError('这条视频不属于当前产品',409)
    return state


def write(state,**fields):
    with LOCK:
        state.update(fields,updated=time.time())
        service.atomic_json(folder(state['id'])/'state.json',state)
    return state


def _timing_begin(state, at=None):
    if state.get('timing_source_phase') in {'queued', 'running'}:
        return
    operation = uuid.uuid4().hex
    try:
        workflow_timing.begin(state['id'], state['product_id'], 'source', operation_id=operation, at=at)
    except (service.DomainError, OSError):
        return
    state.update(timing_source_operation=operation, timing_source_phase='queued')
    write(state)


def _timing_running(state):
    if state.get('timing_source_phase') != 'queued':
        return
    try:
        workflow_timing.running(state['id'], state['product_id'], state['timing_source_operation'])
    except (service.DomainError, OSError):
        return
    state['timing_source_phase'] = 'running'
    write(state)


def _timing_finish(state, status, detail=None):
    if state.get('timing_source_phase') == 'queued':
        _timing_running(state)
    if state.get('timing_source_phase') != 'running':
        return
    try:
        workflow_timing.finish(state['id'], state['product_id'], state['timing_source_operation'],
                               status=status, detail=detail)
    except (service.DomainError, OSError):
        return
    state['timing_source_phase'] = status
    write(state)


def public(state):
    result={**{k:v for k,v in state.items() if k not in {'source_path'}},'auto_copy_enabled':automatic_copy_enabled()}
    if state.get('status')=='ready' and not state.get('copy'):
        result['reusable_copy']=reusable_copy(state)
    return result


def _video_for_reuse(state):
    if state.get('kind')=='local':
        return source_path(state.get('source_path',''))
    path=folder(state['id'])/'source.video'
    if not path.is_file():raise service.DomainError('原片文件不存在',404)
    return path


def reusable_copy(state):
    """Suggest a validated prior copy for the identical product and source bytes."""
    digest=state.get('sha256')
    if not digest or state.get('status')!='ready' or state.get('copy'):
        return None
    try:
        current=_video_for_reuse(state)
        if service.file_hash(current)!=digest:return None
    except (service.DomainError,OSError):
        return None
    from . import copy_workflow
    candidates=[]
    for path in root().glob('*/state.json'):
        if path.parent.name==state['id']:continue
        try:
            other=read(path.parent.name)
            draft=other.get('copy') or {}
            if (other.get('product_id')!=state['product_id'] or other.get('sha256')!=digest
                    or other.get('status')!='ready' or draft.get('stage')!='classified'):
                continue
            source=_video_for_reuse(other)
            if source.stat().st_size!=current.stat().st_size or service.file_hash(source)!=digest:continue
            segments=copy_workflow.document(other)['segments']
            if segments:
                candidates.append((other.get('updated',0),{'id':other['id'],'revision':draft['revision'],'segments':len(segments)}))
        except (service.DomainError,OSError,KeyError,TypeError,ValueError):
            continue
    return max(candidates,key=lambda item:item[0])[1] if candidates else None


def automatic_copy_enabled():
    policy=os.environ.get('MATERIAL_COPY_AI_POLICY',os.environ.get('AI_API_CALL_POLICY',''))
    return policy.strip().lower() not in {'never','off','disabled'}


def listing(product_id):
    result=[]
    for path in root().glob('*/state.json'):
        state=read(path.parent.name)
        if state['product_id']==product_id:
            summary={k:state.get(k) for k in ('id','name','status','message','updated','language','duration')}
            operation=state.get('copy_operation') or {}
            if state['status']=='ready' and operation.get('message'):
                summary['message']=operation['message']
                summary['copy_status']=operation.get('status')
            result.append(summary)
    return sorted(result,key=lambda x:x['updated'],reverse=True)[:50]


def recover():
    # A restarted API must never pretend a dead background task is still progressing.
    for path in root().glob('*/state.json'):
        state=json.loads(path.read_text(encoding='utf-8'))
        if state['status'] in ACTIVE:
            write(state,status='failed',message='服务重启中断了提取。已有转写和翻译已保留，请重试。')
            _timing_finish(state,'failed','服务重启中断提取')


def source_path(value):
    p=Path(value).resolve()
    allowed=any(p.is_relative_to(Path(r).resolve()) for r in service.settings()['source_roots'])
    if not allowed or not p.is_file() or p.suffix.lower() not in EXTENSIONS:
        raise service.DomainError('请选择允许素材目录中的视频，或用上传文件入口。',400)
    if not 0<p.stat().st_size<=MAX_BYTES:
        raise service.DomainError('视频文件须为 1 字节至 500 MB',400)
    return p


def source_url(value):
    match=re.search(r'https://[^\s<>"\u4e00-\u9fff]+',value)
    if match:value=match.group(0)
    try:
        u=urlsplit(value)
        port=u.port
    except ValueError: raise service.DomainError('视频链接格式无效')
    hosts=('tiktok.com','douyin.com','iesdouyin.com','xiaohongshu.com','xhslink.com','kuaishou.com','gifshow.com','youtube.com','youtu.be','bilibili.com','b23.tv','instagram.com','facebook.com','fb.watch')
    if u.scheme!='https' or u.username or u.password or port not in (None,443) or not any(u.hostname==h or (u.hostname or '').endswith('.'+h) for h in hosts):
        raise service.DomainError('请使用支持平台的 HTTPS 视频分享链接；也可直接上传原视频。')
    return value


def create(product_id,kind,value='',name='',size=0):
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,160}',product_id):raise service.DomainError('产品编号无效')
    product=product_browser.detail(product_id)['product']
    if kind not in {'local','upload','url'}:raise service.DomainError('输入方式无效')
    path=source_path(value) if kind=='local' else None
    if kind=='url':value=source_url(value)
    if kind=='upload' and (Path(name).suffix.lower() not in EXTENSIONS or not 0<size<=MAX_BYTES):
        raise service.DomainError('请选择 500 MB 以内的视频文件')
    with LOCK:
        active=sum(1 for f in root().glob('*/state.json') if json.loads(f.read_text(encoding='utf-8'))['status'] in ACTIVE)
        if active>=3:raise service.DomainError('已有 3 条视频在处理，请完成后再添加。',429)
        identifier=uuid.uuid4().hex
        directory=folder(identifier);directory.mkdir(parents=True)
        state={'id':identifier,'product_id':product_id,'product_name':product['name'],'kind':kind,
               'name':path.name if path else Path(name).name if kind=='upload' else '链接视频',
               'source_url':value if kind=='url' else '', 'source_path':str(path) if path else '',
               'expected_bytes':path.stat().st_size if path else size,'received_bytes':0,
               'status':'uploading' if kind=='upload' else 'queued','message':'等待上传' if kind=='upload' else '已加入提取队列',
               'created':time.time(),'updated':time.time(),'revision':0,'history':[]}
        write(state)
        if kind == 'local':
            _timing_begin(state, state['created'])
        if kind!='upload':start(identifier)
        return public(state)


def chunk(identifier,product_id,offset,data):
    if not 0<len(data)<=CHUNK_BYTES or offset<0:raise service.DomainError('上传分块大小或位置无效')
    with LOCK:
        state=read(identifier,product_id)
        if state['status']!='uploading':raise service.DomainError('该任务不在上传阶段',409)
        p=folder(identifier)/'upload.part'
        current=p.stat().st_size if p.exists() else 0
        if offset<current:
            with p.open('rb') as f:f.seek(offset);existing=f.read(len(data))
            if existing==data:return {'received_bytes':current}
        if offset!=current or current+len(data)>state['expected_bytes']:
            raise service.DomainError('上传位置不一致，请重新选择文件上传。',409)
        with p.open('ab') as f:f.write(data)
        write(state,received_bytes=current+len(data))
        return {'received_bytes':current+len(data)}


def finish(identifier,product_id):
    with LOCK:
        state=read(identifier,product_id)
        if state['status']!='uploading':return public(state)
        p=folder(identifier)/'upload.part'
        if not p.exists() or p.stat().st_size!=state['expected_bytes']:raise service.DomainError('文件尚未上传完整',409)
        p.replace(folder(identifier)/'source.video')
        write(state,status='queued',message='上传完成，等待提取');_timing_begin(state);start(identifier)
        return public(state)


def retry(identifier,product_id):
    with LOCK:
        state=read(identifier,product_id)
        if state['status']!='failed':raise service.DomainError('仅失败任务可重试',409)
        write(state,status='queued',message='已加入重试队列')
        if state['kind'] != 'url' or (folder(identifier)/'source.video').is_file():
            _timing_begin(state)
        start(identifier)
        return public(state)


def start(identifier):
    threading.Thread(target=run,args=(identifier,),daemon=True,name='intake-'+identifier[:8]).start()


class IntakeCommandError(service.DomainError):
    def __init__(self,message,diagnostic):
        super().__init__(message)
        self.diagnostic=diagnostic


def command(args,timeout=180,*,stage='media'):
    # Only allowlisted metadata reaches disk/UI. CLI output and exception chains
    # may contain signed URLs, local paths, cookies or credentials.
    stages={'download':'视频下载','probe':'视频信息读取','audio':'口播音频提取','transcribe':'口播识别','media':'本地视频处理'}
    stage=stage if stage in stages else 'media'
    executable=Path(str(args[0])).name.lower()
    tool={'meowload.exe':'meowload','ffmpeg.exe':'ffmpeg','ffprobe.exe':'ffprobe','whisper-cli.exe':'whisper'}.get(executable,'external')
    diagnostic={'stage':stage,'tool':tool}
    try:
        result=subprocess.run([str(x) for x in args],capture_output=True,timeout=timeout,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    except subprocess.TimeoutExpired:
        raise IntakeCommandError(stages[stage]+'超时，已有成功结果已保留，请稍后重试。',dict(diagnostic,category='timeout')) from None
    except FileNotFoundError:
        raise IntakeCommandError(stages[stage]+'工具未安装或配置不可用，请检查本机工具配置后重试。',dict(diagnostic,category='tool_missing')) from None
    except OSError:
        raise IntakeCommandError(stages[stage]+'工具无法启动，请检查本机工具权限和配置后重试。',dict(diagnostic,category='start_failed')) from None
    if result.returncode:
        def decoded(value):
            return value.decode('utf-8',errors='replace') if isinstance(value,bytes) else str(value or '')
        output=(decoded(result.stdout)+'\n'+decoded(result.stderr)).lower()
        diagnostic.update(category='nonzero_exit',returncode=int(result.returncode))
        if stage=='download' and tool=='meowload' and ('not logged in' in output or 'please log in via the meowload desktop app' in output):
            diagnostic['reason']='login_required'
            message='MeowLoad 尚未登录，视频链接还未下载。请先在 MeowLoad 桌面端登录后重试，或直接上传原视频。'
        elif stage=='download':
            message='视频链接下载未完成，请检查链接和下载工具的登录状态后重试，或直接上传原视频。'
        else:
            message=stages[stage]+'未完成，请确认视频可播放、工具可用后重试。'
        raise IntakeCommandError(message,diagnostic) from None
    return result.stdout.decode('utf-8',errors='replace')


def _download_source(state,directory):
    downloads=directory/'download';downloads.mkdir(exist_ok=True)
    receipt=downloads/'completed.json'
    url=source_url(state['source_url'])
    url_hash=hashlib.sha256(url.encode('utf-8')).hexdigest()
    # Only a successful CLI attempt can create this receipt. Never discover and
    # adopt an arbitrary leftover file from a failed or interrupted download.
    if receipt.exists():
        try:
            saved=json.loads(receipt.read_text(encoding='utf-8'))
            cached=(downloads/saved['file']).resolve()
            if (saved['url_hash']==url_hash and cached.is_relative_to(downloads.resolve())
                    and cached.suffix.lower() in EXTENSIONS and cached.is_file()
                    and 0<saved['bytes']<=MAX_BYTES and cached.stat().st_size==saved['bytes']
                    and service.file_hash(cached)==saved['sha256']):
                return cached
        except (OSError,ValueError,KeyError,TypeError):pass
    # Never mix a failed attempt's partial output with the next download.
    download=Path(tempfile.mkdtemp(prefix='attempt-',dir=downloads))
    command([r'G:\MeowLoad\bin\meowload.exe','download',url,'--media_type','video','--output-dir',download],180,stage='download')
    files=[p for p in download.rglob('*') if p.is_file() and p.suffix.lower() in EXTENSIONS]
    if len(files)!=1:raise service.DomainError('链接未得到唯一视频，请改用视频文件上传。')
    if not 0<files[0].stat().st_size<=MAX_BYTES:raise service.DomainError('视频文件为空或超过 500 MB')
    service.atomic_json(receipt,{'file':str(files[0].relative_to(downloads)),
        'bytes':files[0].stat().st_size,'sha256':service.file_hash(files[0]),'url_hash':url_hash})
    return files[0]


def asr_quality_issue(rows):
    compact=re.sub(r'[\s\W_]+','', ''.join(str(row.get('text','')) for row in rows),flags=re.UNICODE)
    if len(compact)>=8 and len(set(compact))<=2:
        return '口播识别结果仅含重复字符，疑似静音或背景音触发误识别；请检查原音，或换有清晰口播的视频。'
    return ''


def normalize_asr(raw,duration):
    rows=[]
    for entry in raw.get('transcription',[]):
        text=str(entry.get('text','')).strip()
        if not text:continue
        start=entry['offsets']['from']/1000;end=min(entry['offsets']['to']/1000,duration)
        if not all(math.isfinite(x) for x in (start,end)) or start<0 or end<=start:continue
        rows.append({'id':len(rows)+1,'text':text,'start':start,'end':end})
    quality_issue=asr_quality_issue(rows)
    if quality_issue:raise service.DomainError(quality_issue)
    if not rows or sum(len(r['text']) for r in rows)<5:raise service.DomainError('未识别到足够口播，请检查原音或换有口播的视频。')
    if len(rows)>300:raise service.DomainError('转写片段过多，需要检查源视频。')
    return rows


def read_asr(path,duration):
    raw=json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(raw,dict) or not isinstance(raw.get('result'),dict):
        raise service.DomainError('转写缓存结构不完整')
    language=raw['result'].get('language')
    if not isinstance(language,str) or not language.strip() or len(language)>32:
        raise service.DomainError('转写缓存缺少源语言')
    return raw,normalize_asr(raw,duration)


def validate_translation(payload,rows):
    if not isinstance(payload,dict) or not isinstance(payload.get('segments'),list) or not 1<=len(payload['segments'])<=100:
        raise service.DomainError('翻译结构不完整，原文已保留，可重试。')
    seen=[];segments=[]
    for segment in payload['segments']:
        if not isinstance(segment,dict):raise service.DomainError('翻译片段格式无效')
        ids=segment.get('ids',[])
        if not isinstance(ids,list) or not ids or any(type(i)!=int or i<1 or i>len(rows) for i in ids):raise service.DomainError('翻译原文对应关系无效，请重试。')
        seen.extend(ids)
        for key in ('original','zh','th','role','material'):
            if not isinstance(segment.get(key),str) or not segment[key].strip() or len(segment[key])>4000:
                raise service.DomainError('翻译包含缺失或过长内容，请重试。')
        if len(segment['role'])>200 or not re.search(r'[\u0e00-\u0e7f]',segment['th']) or re.search(r'[\u3400-\u9fff]',segment['th']):raise service.DomainError('泰文为空或夹杂中文，请校对后重试。')
        segment={k:segment.get(k,'') for k in ('ids','original','zh','th','role','material','notes')}
        if not isinstance(segment['notes'],str) or len(segment['notes'])>4000:raise service.DomainError('校对备注格式无效')
        segment.update(start=rows[ids[0]-1]['start'],end=rows[ids[-1]-1]['end'],raw=' '.join(rows[i-1]['text'] for i in ids))
        segments.append(segment)
    if seen!=list(range(1,len(rows)+1)):raise service.DomainError('翻译漏段、乱序或重复，未标记成功；请重试。')
    title=payload.get('title');summary=payload.get('summary')
    if not isinstance(title,str) or not 0<len(title)<=300 or not isinstance(summary,str) or len(summary)>4000:raise service.DomainError('框架标题或概述无效')
    return {'title':title,'summary':summary,'segments':segments}


def run(identifier):
    with SLOT:
        state=read(identifier);directory=folder(identifier)
        if state['kind'] != 'url' or (directory/'source.video').is_file():
            _timing_running(state)
        def progress(status,message):
            state['history'].append({'stage':status,'at':time.time()});write(state,status=status,message=message)
        staged=directory/'source.video.part'
        duration=None
        try:
            source=directory/'source.video'
            # A legacy interrupted URL copy may exist without having passed
            # media validation. Keep it until a new validated copy is ready.
            reusable=source.exists() and (state['kind']!='url' or (state.get('sha256') and state.get('bytes')==source.stat().st_size and service.file_hash(source)==state['sha256']))
            if not reusable:
                if state['kind']=='local':
                    progress('probing','读取视频与校验来源');candidate=source_path(state['source_path'])
                elif state['kind']=='url':
                    progress('downloading','正在通过已有 MeowLoad 获取视频')
                    candidate=_download_source(state,directory);state['name']=candidate.name
                else:
                    raise service.DomainError('已上传的视频文件不存在，请重新上传原视频。')
                shutil.copyfile(candidate,staged)
                if staged.stat().st_size!=candidate.stat().st_size:raise service.DomainError('视频副本未完整保存，请重试。')
                source=staged
                if state['kind'] == 'url':
                    _timing_begin(state)
                    _timing_running(state)
            if not source.exists() or not 0<source.stat().st_size<=MAX_BYTES:raise service.DomainError('视频文件为空或超过 500 MB')
            progress('probing','检查时长、音轨与文件指纹')
            info=json.loads(command([FFMPEG.with_name('ffprobe.exe'),'-v','error','-show_format','-show_streams','-of','json',source],stage='probe'))
            duration=float(info['format']['duration'])
            if not math.isfinite(duration) or duration<=0:raise service.DomainError('无法读取有效视频时长，请确认文件可播放。')
            if duration>MAX_DURATION_SECONDS:raise service.DomainError(f'视频时长 {duration:.1f} 秒，超过 5 分钟（300 秒）上限。请裁剪后重新上传。')
            if not any(s['codec_type']=='audio' for s in info['streams']):raise service.DomainError('视频没有音轨，暂不能提取口播；请提供带原音的视频。')
            if not any(s['codec_type']=='video' for s in info['streams']):raise service.DomainError('文件不含视频画面。')
            digest=service.file_hash(source)
            has_saved_text=(directory/'asr.json').exists() or any(state.get(key) for key in ('raw_rows','result','copy','copy_operation'))
            if has_saved_text and digest!=state.get('sha256'):
                raise service.DomainError('视频与已保存的转写来源不一致，原结果已保留；请重新上传原视频创建提取任务。')
            state.update(duration=duration,sha256=digest,bytes=source.stat().st_size)
            if source==staged:
                staged.replace(directory/'source.video');source=directory/'source.video'
            asr_file=directory/'asr.json'
            if asr_file.exists():
                progress('transcribing','正在核验已提取的原文，成功结果会继续复用')
                try:read_asr(asr_file,duration)
                except (ValueError,KeyError,TypeError,AttributeError,service.DomainError):
                    if any(state.get(key) for key in ('raw_rows','result','copy')):
                        raise service.DomainError('转写缓存异常，已有原文和人工稿已保留；需核对缓存后继续，未覆盖文案。') from None
                    asr_file.replace(directory/('asr.invalid-'+uuid.uuid4().hex+'.json'))
            if not (directory/'asr.json').exists():
                # Existing successful ASR does not depend on Whisper/model being
                # installed again when only downstream preparation is retried.
                scratch=Path(tempfile.gettempdir())/'material-intake-runtime';scratch.mkdir(exist_ok=True)
                installed_model=whisper_model();model=scratch/installed_model.name
                if not model.is_file() or model.stat().st_size!=installed_model.stat().st_size:
                    partial=scratch/(installed_model.name+'.part')
                    shutil.copyfile(installed_model,partial);partial.replace(model)
                progress('transcribing','正在本机识别原片语言和完整口播，通常需要数分钟')
                task=scratch/identifier;task.mkdir(exist_ok=True)
                command([FFMPEG,'-v','error','-y','-i',source,'-vn','-ac','1','-ar','16000',
                         '-af','loudnorm=I=-16:TP=-1.5:LRA=11',task/'input.wav'],stage='audio')
                command([LEGACY/'tools/whisper/Release/whisper-cli.exe','-m',model,'-f',task/'input.wav','-l','auto','-osrt','-otxt','-oj','-of',task/'asr','-t','6','-np'],max(900,math.ceil(duration*7.5)),stage='transcribe')
                recognized,_=read_asr(task/'asr.json',duration)
                for ext in ('srt','txt'):shutil.copyfile(task/('asr.'+ext),directory/('asr.'+ext))
                # JSON is the completion marker: validate then publish atomically.
                service.atomic_json(directory/'asr.json',recognized)
            raw,rows=read_asr(directory/'asr.json',duration);state.update(language=raw['result']['language'],raw_rows=rows)
            state.pop('failure_stage',None)
            auto_copy=automatic_copy_enabled()
            progress('ready','原文已提取，正在整理全文文案' if auto_copy else '原文已提取，可人工整理框架；自动翻译已关闭')
            _timing_finish(state, 'completed')
            if auto_copy:
                from . import copy_workflow
                copy_workflow.begin(identifier,state['product_id'],0,'prepare')
        except Exception as error:
            message=str(error) if isinstance(error,service.DomainError) else '提取未完成（工具超时或文件格式异常）。已保留已有结果，请重试。'
            diagnostic=error.diagnostic if isinstance(error,IntakeCommandError) else {'category':'validation_failed' if isinstance(error,service.DomainError) else 'unexpected_error'}
            failed_stage=state.get('status','probing')
            diagnostic=dict(diagnostic,workflow_stage=failed_stage)
            if duration is not None and math.isfinite(duration):diagnostic['duration_seconds']=duration
            if isinstance(error,IntakeCommandError) and error.diagnostic.get('stage')=='probe':
                # Do not keep reusing a completed download that cannot be probed.
                try:(directory/'download'/'completed.json').unlink(missing_ok=True)
                except OSError:pass
            # Do not format traceback: timeout/OSError cause chains contain args.
            (directory/'failure.txt').write_text(json.dumps({'message':message,'diagnostic':diagnostic},ensure_ascii=False,indent=2),encoding='utf-8')
            write(state,status='failed',message=message,failure_stage=failed_stage)
            _timing_finish(state, 'failed', message)
        finally:
            try:staged.unlink(missing_ok=True)
            except OSError:pass  # A temporary file lock must not overwrite the task outcome.


def edit(identifier,product_id,revision,result):
    with LOCK:
        state=read(identifier,product_id)
        if state.get('copy') or state.get('copy_operation'):raise service.DomainError('已切换到全文文案流程，请重新打开页面后编辑。',409)
        if state['status']!='ready' or state['revision']!=revision:raise service.DomainError('版本已变化，请重新读取后编辑。',409)
        validated=validate_translation(result,state['raw_rows'])
        service.atomic_json(folder(identifier)/('revision-'+str(revision)+'.json'),state['result'])
        write(state,result=validated,revision=revision+1,message='修改已保存 · 待审核草稿')
        return public(state)


def document(identifier,product_id):
    state=read(identifier,product_id)
    if state['status']!='ready':raise service.DomainError('提取尚未完成',409)
    if state.get('copy'):
        from . import copy_workflow
        return copy_workflow.document(state)
    if not state.get('result'):raise service.DomainError('请先整理文案并完成内容分类',409)
    result=state['result'];language=state.get('language','auto')
    return {'request_id':str(uuid.uuid4()),'product_id':product_id,'framework_id':None,'expected_revision':None,
            'name':result['title'],'declared_version':'v1','source_url':state['source_url'],
            'source_note':f"视频提取草稿：{state['name']}；任务 {identifier}；SHA256 {state['sha256']}。原片参考时间非新口播分镜时间。\n"+result['summary'][:3000],
            'segments':[{'key':'new_'+uuid.uuid4().hex,'role':s['role'],'material_description':s['material'],
                         'script_original':s['original'],'original_language':language,'script_zh':s['zh'],'script_th':s['th'],
                         'visual_description':'','replacement_description':s['material'],
                         'edit_notes':('画面需求由文案推断，待核对。'+s['notes'])[:4000],'start':s['start'],'end':s['end']} for s in result['segments']]}
