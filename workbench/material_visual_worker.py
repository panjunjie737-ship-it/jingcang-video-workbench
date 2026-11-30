"""Offline visual evidence. Runs only in the existing local engine environment."""
import hashlib
import importlib.util
import json
import os
import sys
import time
from pathlib import Path
from .service import atomic_json, file_hash
from .frame_similarity import frame_hashes, near
from .material_visual_metrics import METHOD, POLICY, group_sources, assess, metrics, annotate_variation


def extract(video,folder,key):
    import av
    import cv2
    import numpy as np
    from PIL import Image
    from scenedetect.detectors import AdaptiveDetector
    # Sequential decoding avoids seek inaccuracies on very short clips.
    with av.open(str(video)) as container:
        stream=container.streams.video[0]
        duration=float(stream.duration*stream.time_base) if stream.duration else float(container.duration or 0)/1e6
        if not 0<duration<=30:raise ValueError('invalid sample duration')
        targets=[duration*f for f in (.05,.275,.5,.725,.95)]
        selected=[];cuts=[];previous=None;previous_time=-1.;last=None;decoded=0
        detector=AdaptiveDetector();frame_times=[];adaptive_cuts=[]
        for frame in container.decode(stream):
            t=float(frame.time or 0);decoded+=1
            if decoded>10000:raise ValueError('sample decode limit')
            rgb=frame.to_ndarray(format='rgb24');last=(t,rgb)
            frame_times.append(t)
            size=(320,max(2,round(rgb.shape[0]*320/rgb.shape[1])))
            bgr=cv2.cvtColor(cv2.resize(rgb,size),cv2.COLOR_RGB2BGR)
            adaptive_cuts.extend(detector.process_frame(decoded-1,bgr))
            # Inspect movement/cuts at <=10fps; transition flags remain suggestions.
            if t-previous_time>=.099:
                small=cv2.resize(rgb,(96,96));hsv=cv2.cvtColor(small,cv2.COLOR_RGB2HSV).astype(np.float32)
                if previous is not None:
                    delta=float(np.abs(hsv-previous).mean())
                    if delta>=POLICY['internal_cut_hsv'] and .10<t<duration-.10:cuts.append({'time':round(t,3),'score':round(delta,2),'detector':'hsv'})
                previous=hsv;previous_time=t
            while len(selected)<5 and t>=targets[len(selected)]:
                selected.append((t,rgb.copy()))
        if not last:raise ValueError('no video frames')
        # AdaptiveDetector returns delayed frame indices; map to actual PTS, including VFR.
        for index in adaptive_cuts:
            when=frame_times[index]
            if .10<when<duration-.10:
                cuts=[c for c in cuts if abs(c['time']-when)>.10]
                cuts.append({'time':round(when,3),'detector':'adaptive'})
        cuts.sort(key=lambda c:c['time'])
        while len(selected)<5:selected.append(last)
    frames=[]
    for i,(t,rgb) in enumerate(selected):
        image=Image.fromarray(rgb);image.thumbnail((640,640));name=f'{key}-{i}.jpg';image.save(folder/name,quality=90)
        gray=cv2.cvtColor(np.asarray(image),cv2.COLOR_RGB2GRAY)
        frames.append({'name':name,'time':round(t,3),'brightness':round(float(gray.mean()),2),
                       'contrast':round(float(gray.std()),2),'sharpness':round(float(cv2.Laplacian(gray,cv2.CV_64F).var()),2)})
    return frames,cuts


def build(request_path):
    request_path=Path(request_path);req=json.loads(request_path.read_text(encoding='utf-8'));run=request_path.parent
    started=time.monotonic();samples=req['samples'];status=run.parent/'status.json'
    def progress(message,done=0):
        if status.exists():
            current=json.loads(status.read_text(encoding='utf-8'))
            if current.get('run_id')!=run.name or current.get('status')!='running':raise RuntimeError('run superseded or interrupted')
        atomic_json(status,{'status':'running','run_id':run.name,'message':message,'done':done,'total':len(samples)})
    progress('加载本机视觉模型，不上传视频')
    engine=Path(req['engine']);os.environ.update(HF_HOME=str(engine/'models/huggingface'),TORCH_HOME=str(engine/'models/torch'),HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1')
    import torch
    torch.set_num_threads(min(8,os.cpu_count() or 4))
    spec=importlib.util.spec_from_file_location('visual_engine',engine/'material_engine.py');module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    progress('校验本机模型文件')
    weights=sorted((engine/'models/huggingface').rglob('open_clip_model.safetensors'))
    if len(weights)!=1:raise ValueError('expected one verified local CLIP weight')
    weight_hash=file_hash(weights[0])
    # Explicit local checkpoint prevents any automatic remote weight fetch.
    import open_clip
    progress('加载本地 CLIP 权重')
    model,_,preprocess=open_clip.create_model_and_transforms('ViT-B-32',pretrained=str(weights[0]),device='cpu')
    model.eval();classifier=(open_clip,torch,model,preprocess,open_clip.get_tokenizer('ViT-B-32'))
    categories=req['config']['categories'];text=module.category_vectors({'categories':categories},classifier,None)
    entries={};vectors={};hashes={};cache=run.parent/'cache';cache.mkdir(exist_ok=True);hits=0
    for n,s in enumerate(samples,1):
        key=s['id'];progress('核验画面、分类和片内变化',n-1)
        try:
            video=Path(s['path']);sha=file_hash(video)
            if sha!=s['sha256']:raise ValueError('media changed')
            identity=hashlib.sha256(json.dumps([METHOD,sha,weight_hash,categories,torch.__version__],sort_keys=True).encode()).hexdigest()
            cached=cache/(identity+'.json')
            frames,cuts=extract(video,run,key)
            paths=[run/f['name'] for f in frames]
            if cached.exists():features=torch.tensor(json.loads(cached.read_text())['vectors']);hits+=1
            else:
                features=module.encode_images(paths,classifier,8);atomic_json(cached,{'vectors':features.tolist()})
            if tuple(features.shape)!=(5,512) or not bool(torch.isfinite(features).all()):raise ValueError('invalid vectors')
            mean=features.mean(dim=0);mean/=mean.norm();vectors[key]=mean.tolist();hashes[key]=frame_hashes(paths)
            scores=features@text.T;top=scores.argmax(dim=1).tolist();ranking=scores.mean(dim=0).argsort(descending=True).tolist()
            predicted=categories[ranking[0]]['name'];margin=float(scores.mean(0)[ranking[0]]-scores.mean(0)[ranking[1]]) if len(ranking)>1 else 0.
            risks=[]
            if predicted!=s['category']:risks.append('视觉分类与原分类不同')
            if cuts:risks.append('片内画面跳变，检查是否切进两类镜头')
            if any(f['brightness']<12 or f['contrast']<8 for f in frames):risks.append('抽查帧过暗或信息不足')
            if margin<.03 or top.count(ranking[0])<4:risks.append('分类证据不足或画面内容变化')
            entries[key]={'state':'checked','sha256':sha,'predicted_category':predicted,'category_margin':round(margin,4),
              'frame_categories':[categories[i]['name'] for i in top],'frames':frames,'cut_suspects':cuts,'risks':risks}
        except Exception as exc:
            entries[key]={'state':'failed','risks':['画面读取或推理未完成，需重试'],'error_type':type(exc).__name__}
    progress('按原片和近重复画面分组验证；目标组不参与自身判断',len(samples))
    pairs=[]
    for i,s in enumerate(samples):
        for other in samples[:i]:
            if s['id'] in hashes and other['id'] in hashes and s.get('source_id')!=other.get('source_id') and near(hashes[s['id']],hashes[other['id']]):pairs.append((s['id'],other['id']))
    groups=group_sources(samples,pairs)
    labels={k:v for k,v in req['labels']['items'].items() if k not in req['labels'].get('deleted',{}) and k in groups}
    appearance_labels={k:h for k,h in labels.items() if
        (h.get('decision')=='usable' and '包装' in h.get('category','')) or
        (h.get('decision')=='unusable' and '外观不像' in h.get('note',''))}
    rows=[];category_rows=[];appearance_rows=[]
    split_rows=[]
    for s in samples:
        key=s['id'];item=entries[key];answer=assess(key,vectors,labels,groups);item['reference_review']=answer
        if answer['decision']=='unusable':item['risks'].append('与其他原片中的不通过案例相似')
        item['uncertain']=answer['decision']=='uncertain'
        if '包装' in s['category'] or '包装' in item.get('predicted_category','') or key in appearance_labels:
            appearance=assess(key,vectors,appearance_labels,groups);item['appearance_review']=appearance
            if appearance['decision']=='unusable':item['risks'].append('产品外观与不通过包装案例相似')
            elif appearance['decision']=='uncertain':item['risks'].append('产品外观缺少可区分证据，需核对包装')
            if key in appearance_labels:appearance_rows.append({'id':key,'expected':appearance_labels[key]['decision'],'predicted':appearance['decision']})
        if '分割错误' in labels.get(key,{}).get('note',''):split_rows.append({'id':key,'flagged':bool(item.get('cut_suspects'))})
        if key in labels:rows.append({'id':key,'expected':labels[key]['decision'],'predicted':answer['decision'],'group':groups[key]})
        # Approval confirms category. Rejection without an explicit corrected category does not.
        h=labels.get(key,{})
        if h.get('decision')=='usable' and item['state']=='checked':category_rows.append({'id':key,'expected':h['category'],'predicted':item['predicted_category'],'baseline':s['category']})
    m=metrics([(x['expected'],x['predicted']) for x in rows])
    report={'schema':1,'run_id':run.name,'signature':req['signature'],'method':METHOD,'policy':POLICY,'model':'OpenCLIP ViT-B-32 / laion2b_s34b_b79k',
      'media_stamp':req.get('media_stamp'),'model_sha256':weight_hash,'created':req['created'],'labels_revision':req['labels']['revision'],'auto_approval':False,
      'validation_passed':False,'decision_policy':'evidence_only',
      'samples':entries,'appearance_metrics':metrics([(x['expected'],x['predicted']) for x in appearance_rows]),'appearance_rows':appearance_rows,'split_cases':split_rows,'metrics':m,'validation_rows':rows,'category_rows':category_rows,
      'category_agreement':{'count':len(category_rows),'correct':sum(x['expected']==x['predicted'] for x in category_rows),'baseline_correct':sum(x['expected']==x['baseline'] for x in category_rows)},
      'source_groups':len(set(groups.values())),'labeled_source_groups':len({groups[k] for k in labels}), 'duplicate_links':len(pairs),
      'group_memberships':groups,'duplicate_pairs':pairs,
      'checked':sum(x['state']=='checked' for x in entries.values()),'failed':sum(x['state']=='failed' for x in entries.values()),
      'risk_samples':sum(bool(x['risks']) for x in entries.values()),'cache_hits':hits,'elapsed_seconds':round(time.monotonic()-started,2),
      'limitations':['每片5帧语义核验、逐帧自适应切口检测与最多每秒10帧颜色跳变检查；切口仅提示核查，不等于错切，不保证识别全部瞬间动作或品牌真伪。',
        '按同源和近重复画面整组排除后回测；当前标签来自辅助审核，不是独立盲测。',
        '分类一致率仅统计人工通过并确认分类的片段；拒绝但未填写正确分类的不算分类错误率分母。',
        '视觉相似不能证明可用，未知项保留人工审核；不自动改分类、审核状态、入库或母版。']}
    annotate_variation(report)
    progress('保存核验依据与回测结果',len(samples))
    atomic_json(run/'report.json',report);atomic_json(run.parent/'report.json',report)
    atomic_json(status,{'status':'ready','run_id':run.name,'message':f"视觉核验完成 {report['checked']} 条，失败 {report['failed']} 条；自动放行未启用",'done':len(samples),'total':len(samples)})


if __name__=='__main__':build(sys.argv[1])
