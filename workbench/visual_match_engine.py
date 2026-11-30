"""Offline index builder reusing the bridge's exact image embeddings."""
import json,sys,os,importlib.util,time
from pathlib import Path
from .service import atomic_json,file_hash
from .bridge import signature
from .frame_similarity import frame_hashes,METHOD
from .visual_match_samples import material_frames

def resolve_frames(asset,thumb,plans,cache):
    frames,features=plans.get(thumb.parent.parent.name,{}).get(str(thumb),([],None))
    if len(frames)<2:
        return material_frames(asset,cache),None
    return frames,features

def build(request):
    import torch
    torch.set_num_threads(min(8,os.cpu_count() or 4))
    engine=Path(request['engine']);cache=Path(request['cache']);status=Path(request['status'])
    profile={k:request[k] for k in ('profile_id','profile_signature') if k in request}
    def progress(message,done=0):atomic_json(status,{'status':'running','message':message,'done':done,'total':len(request['assets'])}|profile)
    progress('加载本地模型与既有代表帧向量；不重新切割视频')
    os.environ.update(HF_HOME=str(engine/'models/huggingface'),TORCH_HOME=str(engine/'models/torch'),HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1')
    spec=importlib.util.spec_from_file_location('central_engine',engine/'material_engine.py');module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    code_hash=file_hash(engine/'material_engine.py');weights=sorted(p for p in (engine/'models').rglob('*') if p.is_file() and p.suffix in {'.bin','.pt','.pth','.safetensors'})
    model_signature=signature([[(p.name,file_hash(p)) for p in weights],torch.__version__,'cpu-float32'])
    classifier=module.load_openclip({'model':'ViT-B-32','pretrained':'laion2b_s34b_b79k'})
    groups={field:list(request[field]) for field in ('objects','actions')};vectors={}
    for field,keys in groups.items():
        vectors[field]=module.category_vectors({'categories':[{'prompts':[request[field][k][1]]} for k in keys]},classifier,None)
    plans={};result={};hits=0;fallbacks=0
    for n,asset in enumerate(request['assets'],1):
        thumb=Path(asset['thumbnail']);plan_key=thumb.parent.parent.name
        if plan_key not in plans:
            plan_file=cache/'plans'/plan_key/'segments.json';segments=json.loads(plan_file.read_text(encoding='utf-8')) if plan_file.exists() else []
            key=signature([plan_key,model_signature,code_hash]);embedding=cache/'embeddings'/key/'vectors.json'
            cached=torch.tensor(json.loads(embedding.read_text(encoding='utf-8'))) if embedding.exists() else None
            lookup={};cursor=0
            for segment in segments:
                count=len(segment['frames']);lookup[str(Path(segment['frames'][1]))]=(segment['frames'],cached[cursor:cursor+count] if cached is not None else None);cursor+=count
            plans[plan_key]=lookup
        frames,features=resolve_frames(asset,thumb,plans,cache)
        if features is None:
            features=module.encode_images([Path(f) for f in frames],classifier,64);fallbacks+=1
        else:hits+=1
        if len(features)!=len(frames):raise RuntimeError('Cached vector count does not match sampled frames')
        item={'sha256':asset['sha256'],'frames':len(frames),'similarity_method':METHOD,'frame_hashes':frame_hashes(frames)}
        for field,keys in groups.items():
            scores=features@vectors[field].T;top=scores.argmax(dim=1)
            item[field]={k:{'score':round(float(scores[:,j].mean()),4),'support':int((top==j).sum())} for j,k in enumerate(keys)}
        result[asset['id']]=item
        if n%25==0:progress('复用代表帧向量，识别具体对象与动作',n)
    atomic_json(request['output'],{'schema':1,'model_signature':model_signature,'assets':result,'embedding_cache_hits':hits,'encoded_assets':fallbacks}|profile)
    atomic_json(status,{'status':'ready','message':f'已建立{len(result)}个镜头的对象／动作索引；复用{hits}个向量缓存','done':len(result),'total':len(result),'embedding_cache_hits':hits,'encoded_assets':fallbacks}|profile)

if __name__=='__main__':
    request=json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
    import msvcrt
    lock=Path(request['cache'])/'engine.lock'
    with lock.open('a+b') as f:
        f.seek(0)
        if not f.read(1):f.write(b'0');f.flush()
        deadline=time.monotonic()+900
        while True:
            f.seek(0)
            try:msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1);break
            except OSError:
                if time.monotonic()>deadline:raise TimeoutError('Engine busy')
                time.sleep(2)
        build(request)
