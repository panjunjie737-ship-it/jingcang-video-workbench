import importlib.util
import json
import math
import os
import sys
import time
import uuid
from pathlib import Path

from .service import atomic_json, file_hash, json_text
from .frames import SAMPLING_VERSION, extract_frames

BRIDGE_VERSION = '1.0.0'


def signature(value):
    import hashlib
    return hashlib.sha256(json_text(value).encode()).hexdigest()[:24]


def split_scenes(scenes, detector):
    result = []
    minimum, maximum, target = [detector[key] for key in ['minimum_seconds','maximum_seconds','target_seconds']]
    for number, (start,end) in enumerate(scenes,1):
        duration = end-start
        if duration <= 0:
            continue
        parts = max(math.ceil(duration/maximum),round(duration/target),1)
        while parts > 1 and duration/parts < minimum:
            parts -= 1
        for index in range(parts):
            result.append({'start':start+duration*index/parts,'end':start+duration*(index+1)/parts,'atomic_scene':number})
    return result


def emit(stage, message, done=None, total=None):
    print('WB:'+json_text({'stage':stage,'message':message,'done':done,'total':total}),flush=True)


def execute(request):
    started = time.perf_counter()
    emit('runtime','启动本地推理运行时；首次磁盘加载可能较慢',0,len(request['sources'])+len(request.get('ingest_failures',[])))
    import av
    import torch
    torch.set_num_threads(min(8,os.cpu_count() or 4))
    engine_root = Path(request['engine'])
    os.environ['HF_HOME'] = str(engine_root/'models'/'huggingface')
    os.environ['TORCH_HOME'] = str(engine_root/'models'/'torch')
    os.environ['HF_HUB_OFFLINE'] = '1'
    os.environ['TRANSFORMERS_OFFLINE'] = '1'
    specification = importlib.util.spec_from_file_location('central_engine',engine_root/'material_engine.py')
    engine = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(engine)
    cache = Path(request['cache'])
    config = request['config']
    classifier = None
    prototypes = None
    results = []
    failures = list(request.get('ingest_failures',[]))
    workspace = Path(request['result_file']).parent
    total = len(request['sources'])+len(failures)

    def checkpoint():
        if Path(request['cancel_file']).exists():
            raise InterruptedError('用户请求取消，阶段缓存保留')
    code_hash = file_hash(engine_root/'material_engine.py')
    emit('model_check','校验本地模型权重与运行版本')
    weights = sorted(path for path in (engine_root/'models').rglob('*') if path.is_file() and path.suffix in {'.bin','.pt','.pth','.safetensors'})
    model_signature = signature([[(path.name,file_hash(path)) for path in weights],torch.__version__,'cpu-float32'])
    def process_source(source, index):
        nonlocal classifier, prototypes
        source_started = time.perf_counter()
        stage_times = {}
        cache_hits = []
        last_stage = None
        last_time = source_started

        def mark(stage):
            nonlocal last_stage, last_time
            current = time.perf_counter()
            if last_stage:
                stage_times[last_stage] = round(current-last_time,3)
            last_stage, last_time = stage, current

        video = Path(source['path'])
        mark('detect')
        emit('detect','检测镜头：'+source['name'],index,total)
        detect_key = signature([BRIDGE_VERSION,code_hash,source['id'],config['detector']['threshold']])
        atomic_file = cache/'atomic'/detect_key/'scenes.json'
        if atomic_file.exists():
            scenes = json.loads(atomic_file.read_text(encoding='utf-8'))
            cache_hits.append('atomic')
            emit('cache','命中原子镜头缓存：'+source['name'])
        else:
            detector = dict(config['detector'],minimum_seconds=0.15)
            scenes,_,_ = engine.detect_video(video,detector)
            atomic_json(atomic_file,scenes)
        checkpoint()
        plan_key = signature([detect_key,config['detector'],config['classification']['frames_per_clip'],SAMPLING_VERSION])
        plan_file = cache/'plans'/plan_key/'segments.json'
        mark('frames')
        segments = None
        if plan_file.exists():
            candidate = json.loads(plan_file.read_text(encoding='utf-8'))
            if all(Path(frame).is_file() for segment in candidate for frame in segment['frames']):
                segments = candidate
                cache_hits.append('frames')
        if segments is None:
            segments = split_scenes(scenes,config['detector'])
            emit('frames','单次解码提取代表帧：'+source['name'],index,total)
            extract_frames(video,segments,plan_file.parent/'frames',config['classification']['frames_per_clip'])
            atomic_json(plan_file,segments)
        checkpoint()
        mark('classify')
        embedding_key = signature([plan_key,model_signature,code_hash])
        class_key = signature([embedding_key,config['categories'],config['classification']])
        classification_file = cache/'classification'/class_key/'predictions.json'
        if classification_file.exists():
            segments = json.loads(classification_file.read_text(encoding='utf-8'))
            cache_hits.append('classification')
            emit('cache','命中视觉分类缓存：'+source['name'])
        else:
            if classifier is None:
                emit('model','加载本地视觉模型（本批次只加载一次）')
                classifier = engine.load_openclip(config['classification'])
                prototypes = engine.category_vectors(config,classifier,None)
            emit('classify','本地视觉分类：'+source['name'],index,total)
            embedding_file = cache/'embeddings'/embedding_key/'vectors.json'
            if embedding_file.exists():
                vectors = torch.tensor(json.loads(embedding_file.read_text(encoding='utf-8')))
                cache_hits.append('embeddings')
                emit('cache','复用视觉向量，无需重新编码代表帧')
            else:
                vectors = engine.encode_images([Path(frame) for segment in segments for frame in segment['frames']],classifier,64)
                atomic_json(embedding_file,vectors.tolist())
            cursor = 0
            for segment in segments:
                count = len(segment['frames'])
                vector = vectors[cursor:cursor+count].mean(dim=0)
                vector /= vector.norm()
                values,indices = (vector@prototypes.T*28).softmax(dim=0).topk(2)
                segment.update(category_index=int(indices[0]),confidence=round(float(values[0]),4),second_index=int(indices[1]),second_confidence=round(float(values[1]),4))
                cursor += count
            atomic_json(classification_file,segments)
        checkpoint()
        mark('render')
        render_key = signature([plan_key,config['encoding'],code_hash])
        render_dir = cache/'render'/render_key
        render_manifest = render_dir/'verified.json'
        verified = []
        if render_manifest.exists():
            verified = json.loads(render_manifest.read_text(encoding='utf-8'))
            if not all(Path(item['path']).is_file() and file_hash(item['path']) == item['sha256'] for item in verified):
                raise RuntimeError('编码缓存损坏，停止以保护已审核素材')
        if verified:
            cache_hits.append('render')
        if not verified:
            emit('render','FFmpeg输出镜头：'+source['name'],index,total)
            attempt_dir = render_dir/('attempt-'+uuid.uuid4().hex)/'clips'
            engine.materialize_source(engine_root/'tools'/'ffmpeg'/'bin'/'ffmpeg.exe',video,segments,attempt_dir,config['encoding'])
            for segment in segments:
                with av.open(segment['path']) as container:
                    next(container.decode(video=0))
                actual = engine.media_duration(Path(segment['path']))
                planned = segment['end']-segment['start']
                quality = 'ok' if config['detector']['minimum_seconds'] <= actual <= config['detector']['maximum_seconds'] and abs(actual-planned) <= .15 else 'duration_exception'
                verified.append({'path':segment['path'],'sha256':file_hash(segment['path']),'actual_duration':actual,'quality':quality})
            atomic_json(render_manifest,verified)
        if len(verified) != len(segments):
            raise RuntimeError('输出镜头数量不匹配')
        clips = []
        for segment, rendered in zip(segments,verified):
            category = config['categories'][segment['category_index']]
            quality = rendered['quality'] if rendered['quality'] != 'ok' else segment.get('frame_quality','ok')
            clips.append({**rendered,'quality':quality,'frame_samples':segment.get('frame_samples',[]),'start':segment['start'],'end':segment['end'],'predicted_category':category['name'],
                'confidence':segment['confidence'],'roles':category['roles'],'thumbnail':segment['frames'][1],
                'atomic_scene':segment['atomic_scene'],'render_key':render_key})
        mark(None)
        return {'id':source['id'],'clips':clips,'seconds':round(time.perf_counter()-source_started,3),
                'stage_seconds':stage_times,'cache_hits':cache_hits}

    for index, source in enumerate(request['sources']):
        checkpoint()
        source_started = time.perf_counter()
        try:
            result = process_source(source,index+len(request.get('ingest_failures',[])))
            checkpoint()
            atomic_json(workspace/'sources'/(source['id']+'.json'),result)
            results.append(result)
            atomic_json(request['result_file'],results)
            emit('source_complete','可入库：'+source['name'],index+1+len(request.get('ingest_failures',[])),total)
        except InterruptedError:
            raise
        except Exception as error:
            failures.append({'id':source['id'],'name':source['name'],'stage':'processing','error':str(error),
                             'seconds':round(time.perf_counter()-source_started,3)})
            emit('source_failed','已隔离：'+source['name']+'；'+str(error),index+1+len(request.get('ingest_failures',[])),total)
        atomic_json(workspace/'failures.json',failures)
        atomic_json(workspace/'summary.json',{'total':total,'succeeded':len(results),'failed':len(failures),
                    'seconds':round(time.perf_counter()-started,3),'sources':[{key:value for key,value in result.items() if key != 'clips'} for result in results]})
    atomic_json(request['result_file'],results)
    atomic_json(workspace/'failures.json',failures)
    atomic_json(workspace/'summary.json',{'total':total,'succeeded':len(results),'failed':len(failures),
                'seconds':round(time.perf_counter()-started,3),'sources':[{key:value for key,value in result.items() if key != 'clips'} for result in results]})


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8',errors='replace')
    sys.dont_write_bytecode = True
    request = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
    import msvcrt
    lock_path = Path(request['cache'])/'engine.lock'
    lock_path.parent.mkdir(parents=True,exist_ok=True)
    with lock_path.open('a+b') as lock:
        lock.seek(0)
        if not lock.read(1):
            lock.write(b'0')
            lock.flush()
        while True:
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
                break
            except OSError:
                if Path(request['cancel_file']).exists():
                    raise SystemExit('Cancelled while waiting for engine')
                emit('waiting_engine','等待上一个引擎进程结束，避免并发损坏缓存')
                time.sleep(2)
        execute(request)
