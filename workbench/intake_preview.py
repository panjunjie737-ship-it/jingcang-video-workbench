"""Browser-only H.264 derivatives; source media and editorial state stay read-only."""
import hashlib
import json
import math
import threading
import time
import uuid

from . import framework_intake as intake, service

METHOD='h264-yuv420p-aac-1280-v1'
LOCK=threading.Lock()
TASK_LOCKS={}
ENCODER=threading.Semaphore(1)


def _stat(path):
    value=path.stat()
    return value.st_size,value.st_mtime_ns,value.st_ctime_ns


def _probe(path):
    probe=service.settings()['engine']/'tools'/'ffmpeg'/'bin'/'ffprobe.exe'
    try:
        value=json.loads(intake.command([probe,'-v','error','-show_streams','-show_format','-of','json',path],30,stage='probe'))
        streams=value['streams'];video=next(s for s in streams if s['codec_type']=='video')
        audio=next((s for s in streams if s['codec_type']=='audio'),None)
        duration=float(video.get('duration') or value['format']['duration'])
        if not math.isfinite(duration) or duration<=0 or int(video['width'])<=0 or int(video['height'])<=0:raise ValueError('media')
        return {'video':video,'audio':audio,'duration':duration}
    except (KeyError,TypeError,ValueError,StopIteration) as error:
        raise service.DomainError('原片兼容预览无法读取视频信息，请检查原片后重试。',503) from None


def _transcode(source,temporary,info):
    ffmpeg=service.settings()['engine']/'tools'/'ffmpeg'/'bin'/'ffmpeg.exe'
    audio_codec='copy' if info['audio'] and info['audio'].get('codec_name')=='aac' and info['audio'].get('profile')=='LC' else 'aac'
    args=[ffmpeg,'-hide_banner','-loglevel','error','-nostdin','-y','-i',source,
          '-map','0:v:0','-map','0:a:0?','-sn','-dn','-map_metadata','-1','-map_chapters','-1',
          '-vf',"scale=w='min(1280,iw)':h='min(1280,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2",
          '-c:v','libx264','-profile:v','high','-preset','veryfast','-crf','21','-pix_fmt','yuv420p',
          '-threads','2','-filter_threads','1','-fps_mode','passthrough','-c:a',audio_codec]
    if audio_codec!='copy':args+=['-b:a','128k']
    args+=['-movflags','+faststart',temporary]
    intake.command(args,300,stage='media')
    result=_probe(temporary)
    if (result['video'].get('codec_name')!='h264' or result['video'].get('pix_fmt')!='yuv420p' or
            abs(result['duration']-info['duration'])>.15 or bool(result['audio'])!=bool(info['audio']) or
            (result['audio'] and result['audio'].get('codec_name')!='aac')):
        raise service.DomainError('原片兼容预览校验未通过，未提供损坏或不完整的视频，请重试。',503)
    def number(value):
        try:
            value=float(value)
            return value if math.isfinite(value) else None
        except (TypeError,ValueError):return None
    old_frames=number(info['video'].get('nb_frames'))
    if old_frames is not None and old_frames!=number(result['video'].get('nb_frames')):
        raise service.DomainError('原片兼容预览帧数不一致，请重试。',503)
    if info['audio']:
        old_duration=number(info['audio'].get('duration'));new_duration=number(result['audio'].get('duration'))
        if old_duration is not None and (new_duration is None or abs(new_duration-old_duration)>.08):
            raise service.DomainError('原片兼容预览原声时长不一致，请重试。',503)
        times=[number(s.get('start_time')) for s in (info['video'],info['audio'],result['video'],result['audio'])]
        if all(t is not None for t in times[:2]) and (any(t is None for t in times[2:]) or abs((times[3]-times[2])-(times[1]-times[0]))>.05):
            raise service.DomainError('原片兼容预览音画时间不一致，请重试。',503)
    # Metadata alone does not prove every frame/audio packet is decodable.
    intake.command([ffmpeg,'-v','error','-xerror','-nostdin','-threads','2','-i',temporary,
                    '-map','0:v:0','-map','0:a:0?','-f','null','-'],180,stage='media')
    return result


def _cached(folder,key,digest):
    output=folder/'preview.mp4';manifest=folder/'preview.json'
    try:
        value=json.loads(manifest.read_text(encoding='utf-8'))
        if (not isinstance(value,dict) or value.get('method')!=METHOD or value.get('key')!=key or value.get('source_sha256')!=digest or
                not output.is_file() or value.get('size')!=output.stat().st_size or output.stat().st_size<=0 or
                value.get('sha256')!=service.file_hash(output)):
            return None
        return output
    except (OSError,ValueError,TypeError):return None


def media(identifier,product_id):
    intake.read(identifier,product_id)  # Ownership and identifier validation precede any cache access.
    directory=intake.folder(identifier)
    source=service.safe_path(directory/'source.video',[directory])
    if not source.is_file():raise service.DomainError('视频尚未准备完成',404)
    with LOCK:task_lock=TASK_LOCKS.setdefault(identifier,threading.Lock())
    with task_lock:
        state=intake.read(identifier,product_id)
        before=_stat(source);digest=service.file_hash(source)
        if state.get('sha256') and state['sha256']!=digest:
            raise service.DomainError('原片内容与提取记录不一致，请重新核对来源。',409)
        if _stat(source)!=before:raise service.DomainError('原片正在更新，请稍后重试。',409)
        key=hashlib.sha256((METHOD+'\0'+digest).encode('ascii')).hexdigest()
        # Keep the cache path comfortably below the legacy Windows MAX_PATH
        # boundary. The complete key remains in preview.json and is validated
        # before reuse, so the shortened directory name cannot silently return
        # a colliding derivative.
        cache=service.safe_path(directory/'browser-preview'/key[:24],[directory]);cache.mkdir(parents=True,exist_ok=True)
        # Reuse the existing cross-process cache lock without touching any render
        # job/status. A dead process releases the OS lock automatically.
        from .batch_render_worker import cache_lock
        started=time.monotonic()
        def check():
            if time.monotonic()-started>360:raise service.DomainError('原片兼容预览正在处理，请稍后重试。',503)
        with cache_lock(cache,check):
            cached=_cached(cache,key,digest)
            if cached:
                if _stat(source)!=before:raise service.DomainError('原片正在更新，请稍后重试。',409)
                return cached
            temporary=cache/'.partial.mp4'
            try:
                if not ENCODER.acquire(timeout=360):
                    raise service.DomainError('原片兼容预览正在排队，请稍后重试。',503)
                try:
                    check()
                    info=_probe(source)
                    _transcode(source,temporary,info)
                finally:ENCODER.release()
                if _stat(source)!=before or service.file_hash(source)!=digest:
                    raise service.DomainError('原片在预览生成期间发生变化，请重新核对来源。',409)
                output=cache/'preview.mp4'
                metadata={'method':METHOD,'key':key,'source_sha256':digest,
                          'size':temporary.stat().st_size,'sha256':service.file_hash(temporary)}
                if metadata['size']<=0:raise service.DomainError('原片兼容预览为空，请重试。',503)
                temporary.replace(output)
                service.atomic_json(cache/'preview.json',metadata)
                return output
            except intake.IntakeCommandError:
                raise service.DomainError('原片兼容预览生成失败，请稍后重试；原视频和文案均已保留。',503) from None
            except OSError:
                raise service.DomainError('原片兼容预览暂时无法保存或读取，请稍后重试。',503) from None
            finally:
                try:temporary.unlink(missing_ok=True)
                except OSError:pass
