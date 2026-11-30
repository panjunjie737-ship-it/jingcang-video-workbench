"""Real narration batch previews; approval and source assets remain untouched."""
import math, os, re, shutil, struct, threading
from pathlib import Path
from . import service, production, batch_plans, batch_render, audio_timeline, db

LOCK = batch_render.LOCK
METHOD = 'ffmpeg-voiced-review-720x1280-30-aac-th-v1'
ARTIFACTS = {'voiced-videos.zip', 'manifest.json', 'zh.srt', 'th.srt', 'voiceover.wav', 'production-project.json'}

def folder(identifier, batch_id):
    if not re.fullmatch(r'[a-f0-9]{32}', batch_id): raise service.DomainError('批次编号无效', 422)
    return production.folder(identifier)/'voiced-renders'/batch_id

def thai_font():
    # Validate actual Thai glyph coverage rather than trusting a font filename.
    path = Path(os.environ.get('WINDIR', r'C:\Windows'))/'Fonts'/'LeelawUI.ttf'
    try:
        data = path.read_bytes()
        table = next(struct.unpack_from('>4sIII', data, 12+i*16) for i in range(struct.unpack_from('>H', data, 4)[0]) if data[12+i*16:16+i*16] == b'cmap')
        offset = table[2]
        covered = set()
        needed = {ord(c) for c in 'ภาษาไทยกขคง่้'}
        for i in range(struct.unpack_from('>H', data, offset+2)[0]):
            platform, encoding, relative = struct.unpack_from('>HHI', data, offset+4+i*8)
            at = offset+relative
            if platform not in (0,3) or struct.unpack_from('>H', data, at)[0] != 4: continue
            count = struct.unpack_from('>H', data, at+6)[0]//2
            ends = at+14; starts = ends+2*count+2; deltas = starts+2*count; ranges = deltas+2*count
            for code in needed:
                for j in range(count):
                    if struct.unpack_from('>H', data, starts+j*2)[0] <= code <= struct.unpack_from('>H', data, ends+j*2)[0]:
                        delta = struct.unpack_from('>h', data, deltas+j*2)[0]
                        step = struct.unpack_from('>H', data, ranges+j*2)[0]
                        glyph = (code+delta)&65535 if not step else struct.unpack_from('>H', data, ranges+j*2+step+2*(code-struct.unpack_from('>H', data, starts+j*2)[0]))[0]
                        if glyph: covered.add(code)
                        break
        if not needed <= covered: raise ValueError('Thai glyphs missing')
        return {'name':'Leelawadee UI', 'path':str(path), 'sha256':service.file_hash(path)}
    except (OSError, ValueError, struct.error, StopIteration) as error:
        raise service.DomainError('本机缺少可验证的泰文字体 Leelawadee UI，暂不能烧录泰文字幕。',409) from error

def get(identifier, product_id, batch_id):
    from . import voiced_batches
    batch = voiced_batches.get(identifier, product_id, batch_id)
    root = folder(identifier, batch_id)
    state = batch_render.load(root/'status.json', {'status':'not_started','message':'尚未导出有声检查片','done':0,'total':batch['actual_count'],'outputs':[]})
    if state['status'] == 'ready':
        files = state.get('artifact_hashes', {})
        expected = ARTIFACTS | {item['name'] for item in state.get('outputs', [])}
        try:
            valid = expected <= files.keys() and all(re.fullmatch(r'[A-Za-z0-9_.-]+', name) and service.file_hash(root/name) == files[name] for name in expected)
        except OSError: valid = False
        if not valid: state = state | {'status':'failed','message':'部分导出文件缺失或变化，可重试恢复；口播和镜头缓存保留。'}
    return state | {'batch_id':batch_id,'stale':batch['stale'],'kind':'voiced_review','final_video':False,
        'pending_assets':batch.get('pending_assets',0),'warnings':batch.get('warnings',[]),
        'explanation':'真实泰语口播、烧录泰文字幕和中泰 SRT 已接入；画面、残留字幕及品牌仍需核对，当前为内部有声检查片。'}

def prepare(batch, owned):
    clips = {}; variants = []
    total = math.ceil(batch['total_samples']*30/32000)
    for variant in batch['variants']:
        cursor = 0; timeline = []
        if not re.fullmatch(r'V[0-9]{3,6}', variant['id']): raise service.DomainError('变体编号无效',409)
        for row in variant['clips']:
            asset = owned[row['asset_id']]
            frames = row['frames']
            if not isinstance(frames,int) or frames < 1 or row['timeline_start_frame'] != cursor or row['timeline_end_frame'] != cursor+frames:
                raise service.DomainError('有声方案帧时轴不连续，请重新生成',409)
            if row['start'] < 0 or row['start']+frames/30 > float(asset['actual_duration'])+.000001:
                raise service.DomainError('选用镜头时长不足，不能拉长或循环补足',409)
            key = batch_plans.digest([batch_render.METHOD,asset['sha256'],row['start'],frames])
            clips[key] = {'key':key,'asset_id':asset['id'],'sha256':asset['sha256'],'path':str(service.data_path(asset['path'])),'start':row['start'],'frames':frames}
            timeline.append({'slot_id':row['slot_id'],'asset_id':asset['id'],'clip_key':key,'source_start':row['start'],'selected_end':row['end'],'frames':frames,'timeline_start_frame':cursor,'timeline_end_frame':cursor+frames})
            cursor += frames
        if cursor != total or variant['frames'] != total: raise service.DomainError('视频帧数没有完整覆盖真实口播',409)
        variants.append({'id':variant['id'],'frames':total,'duration':total/30,'timeline':timeline})
    return clips, variants

def start(identifier, product_id, batch_id):
    from . import voiced_batches
    import uuid
    with production.LOCK, LOCK:
        batch = voiced_batches.get(identifier, product_id, batch_id)
        if batch.get('kind') == 'master_bound':
            from . import master_batch_render
            return master_batch_render.start(identifier, product_id, batch_id)
        if batch['stale']: raise service.DomainError('有声组合已过期，请按当前口播与素材重新生成',409)
        if not batch['variants']: raise service.DomainError('没有可导出的完整有声组合',409)
        prior = get(identifier, product_id, batch_id)
        if prior['status'] in {'running','cancelling','ready'}: return prior
        for kind in ('batch-renders','voiced-renders','master-renders'):
            for path in production.root().glob('*/'+kind+'/*/status.json'):
                if batch_render.load(path,{}).get('status') in {'running','cancelling'}: raise service.DomainError('已有批次正在导出，请完成或停止后再开始',409)
        _, audio_root, project, signature = audio_timeline.load(identifier, product_id)
        if signature != batch['audio_signature']: raise service.DomainError('口播或字幕已变化，请重新生成有声组合',409)
        _, owned, *_ = batch_plans.inspect(identifier, product_id)
        clips, variants = prepare(batch, owned)
        font = thai_font(); root = folder(identifier,batch_id); root.mkdir(parents=True,exist_ok=True)
        hashes = {'voiceover.wav':project['audio_sha256'],'zh.srt':project['subtitle_hashes']['zh'],'th.srt':project['subtitle_hashes']['th'], 'production-project.json':service.file_hash(audio_root/'production-project.json')}
        hashes.update({slot['voice']:slot['voice_sha256'] for slot in project['slots']})
        for name, expected in hashes.items():
            source=service.safe_path(audio_root/name,[audio_root]);target=service.safe_path(root/name,[root]);target.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(source,target)
            if service.file_hash(root/name) != expected: raise service.DomainError('复制时口播或字幕发生变化，请重试',409)
        shutil.copyfile(font['path'],root/'ThaiFont.ttf')
        if service.file_hash(root/'ThaiFont.ttf') != font['sha256']: raise service.DomainError('泰文字体发生变化',409)
        render_signature = batch_plans.digest([METHOD,batch_id,signature,font['sha256'],variants])
        run_id = uuid.uuid4().hex
        request = {'run_id':run_id,'method':METHOD,'kind':'voiced_review','clips':clips,'variants':variants,'batch_id':batch_id,
            'ffmpeg':str(service.settings()['engine']/'tools/ffmpeg/bin/ffmpeg.exe'),'cache':str(service.settings()['data']/'render-cache'),'created':db.now(),
            'audio_signature':signature,'audio_hashes':hashes,'total_samples':project['total_samples'],'sample_rate':32000,'slots':batch['slots'],
            'font':{'name':font['name'],'sha256':font['sha256']},'pending_assets':batch.get('pending_assets',0),'warnings':batch.get('warnings',[]),
            'render_signature':render_signature,'resume_outputs':prior.get('outputs',[]) if prior.get('render_signature')==render_signature else []}
        service.atomic_json(root/'request.json',request)
        service.atomic_json(root/'status.json',{'status':'running','run_id':run_id,'render_signature':render_signature,'message':'正在准备有声检查片','done':0,'total':len(variants),'clips_done':0,'clips_total':len(clips),'outputs':[]})
        threading.Thread(target=batch_render.run,args=(root,run_id),daemon=True).start()
        return get(identifier,product_id,batch_id)

def cancel(identifier, product_id, batch_id):
    with production.LOCK, LOCK:
        state = get(identifier,product_id,batch_id); root = folder(identifier,batch_id)
        if state['status'] == 'running':
            service.atomic_json(root/'cancel.json',{'run_id':state['run_id']})
            latest = batch_render.load(root/'status.json')
            if latest['status'] == 'running': service.atomic_json(root/'status.json',latest|{'status':'cancelling','message':'正在停止，已完成音视频与片段缓存保留'})
        return get(identifier,product_id,batch_id)

def artifact(identifier, product_id, batch_id, name):
    if not re.fullmatch(r'[A-Za-z0-9_.-]+', name): raise service.DomainError('导出文件不存在',404)
    # Range requests validate the frozen output itself, not every source asset,
    # narration segment and ZIP in the batch. Current-input staleness remains
    # checked by get()/start(); historic completed exports remain downloadable.
    from . import voiced_batches
    production.read(identifier,product_id)
    root = folder(identifier,batch_id)
    batch = batch_render.load(voiced_batches.folder(identifier)/(batch_id+'.json'))
    if not batch: raise service.DomainError('有声批次不存在',404)
    if batch.get('production_id') != identifier or batch.get('product_id') != product_id:
        raise service.DomainError('有声批次不属于当前产品与框架',409)
    state = batch_render.load(root/'status.json',{})
    request = batch_render.load(root/'request.json',{})
    if not state.get('run_id') or state.get('run_id') != request.get('run_id') or request.get('batch_id') != batch_id:
        raise service.DomainError('导出文件尚未就绪或不存在',404)
    allowed = {item['name']:item['sha256'] for item in state.get('outputs',[])}
    if state.get('status') == 'ready': allowed.update(state.get('artifact_hashes',{}))
    if name not in allowed or (name not in ARTIFACTS and not any(item['name']==name for item in state.get('outputs',[]))): raise service.DomainError('导出文件尚未就绪或不存在',404)
    try:
        if not re.fullmatch(r'[a-f0-9]{64}',allowed[name]) or service.file_hash(root/name) != allowed[name]: raise OSError('changed')
    except OSError: raise service.DomainError('导出文件缺失或变化，请重试恢复',404)
    return root/name

def recover():
    for path in production.root().glob('*/voiced-renders/*/status.json'):
        state = batch_render.load(path,{})
        if state.get('status') in {'running','cancelling'}:
            service.atomic_json(path,state|{'status':'failed','message':'服务重启中断有声导出，可重试；已完成音视频和片段缓存保留。'})
