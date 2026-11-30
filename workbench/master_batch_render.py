"""Freeze complete-master variants through the existing master renderer/worker."""
import copy
import re
import shutil
import threading
import uuid
import wave

from . import (audio_timeline, batch_render, db, finishing, master_batches,
               master_render, production, service, voiced_batches, voiced_render)


def prepare(master, plan, batch):
    clips, variants = {}, []
    if batch['total_samples'] != plan['total_samples'] or batch['total_frames'] != plan['frames']:
        raise service.DomainError('批次与当前完整母版总时长不一致', 409)
    for variant in batch['variants']:
        if not re.fullmatch(r'V[0-9]{3,6}', variant['id']):
            raise service.DomainError('完整母版变体编号无效', 409)
        cursor = 0
        for s in variant['segments']:
            if (s['start_sample'] != cursor or s['end_sample'] <= cursor or
                s['start_frame'] != master_batches.frame(cursor) or
                s['end_frame'] != master_batches.frame(s['end_sample'])):
                raise service.DomainError('完整母版变体采样或帧时轴不连续', 409)
            cursor = s['end_sample']
        if cursor != plan['total_samples'] or variant['frames'] != plan['frames']:
            raise service.DomainError('完整母版变体未覆盖全部剧情与口播', 409)
        variant_plan = plan | {'segments':variant['segments']}
        resolved, single = master_render.prepare(master, variant_plan)
        clips.update(resolved)
        variants.append(single[0] | {'id':variant['id']})
    return clips, variants


def start(identifier, product_id, batch_id):
    with production.LOCK, batch_render.LOCK:
        batch = voiced_batches.get(identifier, product_id, batch_id)
        if batch['kind'] != master_batches.KIND or batch['stale']:
            raise service.DomainError('完整母版组合已过期，请按当前母版重新生成',409)
        if not batch['variants']:
            raise service.DomainError('没有符合完整母版与差异规则的组合',409)
        prior = voiced_render.get(identifier,product_id,batch_id)
        if prior['status'] in {'running','cancelling','ready'}:
            return prior
        for kind in master_render.KINDS:
            for path in production.root().glob('*/'+kind+'/*/status.json'):
                if batch_render.load(path,{}).get('status') in {'running','cancelling'}:
                    raise service.DomainError('已有批次正在导出，请完成或停止后再开始',409)
        ctx=master_batches.context(identifier,product_id)
        master,plan,binding,signature=ctx[:4]
        if ctx[-1]['blocked']:
            raise service.DomainError(ctx[-1]['reason'],409)
        bound=master_batches.bindings(master,plan,signature)
        if any(batch.get(k)!=v for k,v in bound.items()):
            raise service.DomainError('母版、画面或包装绑定已变化',409)
        clips,variants=prepare(master,plan,batch)
        sources=master_render._audio_sources(identifier,product_id,master)
        hashes={name:service.file_hash(path) for name,path in sources.items()}
        font=voiced_render.thai_font()
        root=voiced_render.folder(identifier,batch_id);root.mkdir(parents=True,exist_ok=True)
        for name,path in sources.items():
            shutil.copyfile(path,root/name)
            if service.file_hash(root/name)!=hashes[name]:
                raise service.DomainError('冻结完整母版音轨或字幕时文件变化',409)
        frozen_finishing=None
        if plan.get('finishing'):
            frozen_finishing,extra=finishing.freeze(root,plan['finishing'],plan['slots'])
            hashes.update(extra)
        with wave.open(str(root/'voiceover.wav'),'rb') as stream:
            if (stream.getnchannels(),stream.getsampwidth(),stream.getframerate(),stream.getnframes())!=(1,2,32000,plan['total_samples']):
                raise service.DomainError('完整母版音轨采样与批次时轴不一致',409)
        frozen=copy.deepcopy(master)
        frozen['audio'].pop('waveform',None);frozen['master_audio'].pop('waveform',None)
        project={'kind':'master_batch_review','final_video':False,'binding':binding,
                 'render_signature':signature,'plan':plan,'master':frozen,
                 'variants':variants,'batch':{k:batch[k] for k in ('id','method','difference_scope','minimum_difference_actual','minimum_frame_difference_actual')}}
        if frozen_finishing:project['finishing']=frozen_finishing
        _,voice_root,voice_project,voice_signature=audio_timeline.load(identifier,product_id)
        if voice_signature!=master['audio_signature']:
            raise service.DomainError('分段口播版本已变化',409)
        project['voice_sources']=[]
        for slot in voice_project['slots']:
            target=service.safe_path(root/'voices'/slot['voice'],[root/'voices'])
            source=service.safe_path(voice_root/slot['voice'],[voice_root])
            target.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(source,target)
            if service.file_hash(target)!=slot['voice_sha256']:
                raise service.DomainError('分段口播已变化',409)
            name=target.relative_to(root).as_posix();hashes[name]=slot['voice_sha256']
            project['voice_sources'].append(copy.deepcopy(slot)|{'voice':name})
        service.atomic_json(root/'production-project.json',project)
        hashes['production-project.json']=service.file_hash(root/'production-project.json')
        shutil.copyfile(font['path'],root/'ThaiFont.ttf')
        if service.file_hash(root/'ThaiFont.ttf')!=font['sha256']:
            raise service.DomainError('泰文字体发生变化',409)
        # Includes material/evidence/approval/signature checks after all freezing.
        latest=voiced_batches.get(identifier,product_id,batch_id)
        if latest['stale']:
            raise service.DomainError('准备期间母版、用途或素材变化，请刷新重试',409)
        run_id=uuid.uuid4().hex
        request={'run_id':run_id,'kind':'master_batch_review','method':master_batches.METHOD,
            'production_id':identifier,'product_id':product_id,'batch_id':batch_id,
            'clips':clips,'variants':variants,'created':db.now(),
            'ffmpeg':str(service.settings()['engine']/'tools/ffmpeg/bin/ffmpeg.exe'),
            'cache':str(service.settings()['data']/'render-cache'),
            'audio_signature':master['master_audio']['signature'],'audio_hashes':hashes,
            'total_samples':plan['total_samples'],'sample_rate':32000,'slots':plan['slots'],
            'font':{'name':font['name'],'sha256':font['sha256']},'pending_assets':0,
            'warnings':batch['warnings'],'render_signature':signature,'binding':binding,
            'resume_outputs':prior.get('outputs',[]) if prior.get('render_signature')==signature else []}
        if frozen_finishing:request['finishing']=frozen_finishing
        service.atomic_json(root/'request.json',request)
        service.atomic_json(root/'status.json',{'status':'running','run_id':run_id,'render_signature':signature,
            'message':'正在导出完整母版批量内部检查片','done':0,'total':len(variants),
            'clips_done':0,'clips_total':len(clips),'outputs':[]})
        threading.Thread(target=batch_render.run,args=(root,run_id),daemon=True).start()
        return voiced_render.get(identifier,product_id,batch_id)
