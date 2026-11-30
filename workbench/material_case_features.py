"""Read existing local features only. Never import torch or run inference."""
import ast
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import sysconfig


def version_literal(path):
    for node in ast.parse(Path(path).read_text(encoding='utf8')).body:
        targets=node.targets if isinstance(node,ast.Assign) else [node.target] if isinstance(node,ast.AnnAssign) else []
        if any(isinstance(t,ast.Name) and t.id=='__version__' for t in targets):
            value=node.value
            if isinstance(value,ast.Constant) and isinstance(value.value,str) and re.fullmatch(r'[A-Za-z0-9.+_-]{1,80}',value.value):
                return value.value
            raise ValueError('Runtime version is not literal')
    raise ValueError('Runtime version missing')


def cache_key(method,sha,model,categories,version):
    return hashlib.sha256(json.dumps([method,sha,model,categories,version],sort_keys=True).encode()).hexdigest()


def mean_feature(data):
    values=data.get('vectors')
    if not isinstance(values,list) or len(values)!=5:raise ValueError('Expected five feature frames')
    for row in values:
        if not isinstance(row,list) or len(row)!=512 or not all(isinstance(x,(int,float)) and not isinstance(x,bool) and math.isfinite(x) for x in row):
            raise ValueError('Invalid feature vector')
    mean=[sum(row[i] for row in values)/5 for i in range(512)]
    norm=math.sqrt(sum(x*x for x in mean))
    if not norm or not math.isfinite(norm):raise ValueError('Invalid feature norm')
    return [x/norm for x in mean]


def cached_feature(folder,method,sha,model,categories,version):
    path=Path(folder)/(cache_key(method,sha,model,categories,version)+'.json')
    if not path.is_file():return None
    if path.stat().st_size>256000:raise ValueError('Unexpected cache size')
    return mean_feature(json.loads(path.read_text(encoding='utf8')))


def frame_paths(run,key,frames):
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,160}',key) or len(frames)!=5:raise ValueError('Invalid frame identity')
    names=[f['name'] for f in frames]
    if set(names)!={f'{key}-{i}.jpg' for i in range(5)}:raise ValueError('Frame path outside sample')
    paths=[Path(run)/name for name in names]
    if any(p.resolve().parent!=Path(run).resolve() for p in paths):raise ValueError('Frame path outside run')
    return paths


def collect(root):
    from .frame_similarity import frame_hashes,near
    root=Path(root);visual=json.loads((root/'report.json').read_text(encoding='utf8'))
    if not re.fullmatch(r'[a-f0-9]{32}',visual['run_id']):raise ValueError('Invalid visual run')
    run=root/visual['run_id'];request=json.loads((run/'request.json').read_text(encoding='utf8'))
    if request['signature']!=visual['signature']:raise ValueError('Visual inputs changed')
    samples=request['samples'];ids=[s['id'] for s in samples]
    if not 1<=len(ids)<=200 or len(set(ids))!=len(ids) or set(ids)!=set(visual['samples']):raise ValueError('Feature batch mismatch')
    version=version_literal(Path(sysconfig.get_paths()['purelib'])/'torch/version.py')
    vectors={};hashes={}
    for s in samples:
        key=s['id'];v=visual['samples'][key]
        # Missing frame evidence cannot establish cross-source duplicate isolation.
        if v.get('state')!='checked' or s['sha256']!=v['sha256']:raise ValueError('Incomplete visual evidence')
        paths=frame_paths(run,key,v['frames']);hashes[key]=frame_hashes(paths)
        vector=cached_feature(root/'cache',visual['method'],v['sha256'],visual['model_sha256'],request['config']['categories'],version)
        if vector is not None:vectors[key]=vector
    pairs=[]
    for i,s in enumerate(samples):
        for other in samples[:i]:
            if s.get('source_id')!=other.get('source_id') and near(hashes[s['id']],hashes[other['id']]):
                pairs.append([s['id'],other['id']])
    return {'status':'ready','run_id':visual['run_id'],'signature':visual['signature'],
        'vectors':vectors,'duplicate_pairs':pairs,'sample_sources':{s['id']:s.get('source_id') for s in samples},
        'torch_loaded':'torch' in sys.modules,'runtime_version':version}


def inputs_match(visual,request,report,categories,media_stamp):
    def identities(samples):
        return sorted([(s['id'],s.get('source_id'),s.get('start'),s.get('end')) for s in samples])
    return bool(visual.get('media_stamp')) and visual.get('media_stamp')==media_stamp and request.get('signature')==visual.get('signature') and request['config']['categories']==categories and identities(request['samples'])==identities(report['samples'])


def current_evidence(product_id,visual):
    if not visual or not re.fullmatch(r'[a-f0-9]{32}',str(visual.get('run_id',''))):return {'status':'unavailable','reason':'缺少当前视觉证据，请先完成本地视觉核验。'}
    from . import service,material_evaluation as e,material_visual
    root=e.folder(product_id)/'visual';config=service.settings()
    try:
        report=e.report(product_id)
        request=json.loads((root/visual['run_id']/'request.json').read_text(encoding='utf8'))
        if not inputs_match(visual,request,report,service.product(product_id)['config']['categories'],material_visual.media_stamp(product_id,report)):
            return {'status':'unavailable','reason':'画面、分类定义或来源已变化，请先更新本地视觉核验；原审核保持。'}
        result=subprocess.run([str(config['engine_python']),'-B','-m','workbench.material_case_features',str(root)],
            cwd=Path(__file__).resolve().parents[1],capture_output=True,timeout=45,
            env=dict(os.environ,PYTHONUTF8='1'),creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if result.returncode:raise ValueError('Feature worker failed')
        value=json.loads(result.stdout)
        if not isinstance(value,dict) or value.get('run_id')!=visual['run_id'] or value.get('signature')!=visual['signature'] or value.get('torch_loaded'):
            raise ValueError('Feature evidence mismatch')
        value['label_only_reuse']=bool(visual.get('stale'))
        return value
    except (ValueError,OSError,KeyError,TypeError,subprocess.SubprocessError):
        return {'status':'unavailable','reason':'缓存或来源分组未能完整核验，本次不产生分类对照；原审核保持。'}


if __name__=='__main__':
    print(json.dumps(collect(sys.argv[1]),ensure_ascii=False))
