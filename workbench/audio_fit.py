"""Read-only bounded fitting draft; never lengthens, loops, or approves footage."""
import math
import time
from . import service, production, audio_timeline, batch_plans, material_plan, frame_similarity

FPS=30

def options_for(slot,keys,owned,needed,equivalent,minimum_frames,deadline):
    values=[]
    for key in keys:
        r=material_plan.usable_range(slot,owned[key]);frames=math.floor(r['duration']*FPS+1e-6)
        if frames>=min(minimum_frames,needed):values.append({'asset_id':key,'start':r['start'],'available_frames':frames})
    values.sort(key=lambda c:(-c['available_frames'],c['asset_id']))
    options=[];best=0;visited=0
    def walk(index,selected,capacity):
        nonlocal best,visited
        visited+=1;best=max(best,capacity)
        if visited>4000 or time.monotonic()>deadline or len(options)>=128:return
        if capacity>=needed:
            # Reserve at least the configured duration for every chosen shot.
            if len(selected)*min(minimum_frames,needed)>needed:return
            remaining=needed;clips=[]
            for i,clip in enumerate(selected):
                frames=min(clip['available_frames'],remaining-(len(selected)-i-1)*min(minimum_frames,needed))
                clips.append({**clip,'frames':frames,'end':clip['start']+frames/FPS});remaining-=frames
            options.append(clips);return
        if len(selected)>=8:return
        for j in range(index,len(values)):
            candidate=values[j];key=candidate['asset_id']
            if any(c['asset_id'] in equivalent[key] or batch_plans.overlap(owned[key],owned[c['asset_id']]) for c in selected):continue
            walk(j+1,selected+[candidate],capacity+candidate['available_frames'])
    walk(0,[],0)
    options.sort(key=lambda clips:(len(clips),sum(c['available_frames'] for c in clips)))
    return options,best,visited>4000 or time.monotonic()>deadline or len(options)>=128

def fit(plan,owned,choices,audio,fingerprints,minimum_seconds=1):
    keys=sorted({key for group in choices for key in group})
    equivalent={k:{q for q in keys if batch_plans.same_picture(owned[k],owned[q]) or
        (k in fingerprints and q in fingerprints and frame_similarity.near(fingerprints[k],fingerprints[q]))} for k in keys}
    deadline=time.monotonic()+3;groups=[];rows=[];limited=False;minimum_frames=math.ceil(minimum_seconds*FPS)
    for slot,keys,voice in zip(plan['slots'],choices,audio['slots']):
        # Ceil cumulative sample positions once. Drift is <1 frame over the entire voice track.
        start=(voice['start_sample']*FPS+31999)//32000;end=(voice['end_sample']*FPS+31999)//32000
        options,capacity,capped=options_for(slot,keys,owned,end-start,equivalent,minimum_frames,deadline)
        groups.append(options);limited|=capped
        rows.append({'id':slot['id'],'speaker':slot['speaker'],'zh':slot['zh'],'th':slot['th'],
            'audio_start':voice['start'],'audio_end':voice['end'],'audio_seconds':voice['end']-voice['start'],
            'start_frame':start,'end_frame':end,'required_frames':end-start,'fit_found':bool(options),
            'found_capacity_seconds':capacity/FPS,'missing_seconds':max(0,end-start-capacity)/FPS,
            'candidate_count':len(keys),'clips':[]})
    ordered=sorted(range(len(groups)),key=lambda i:len(groups[i]));selected={};visited=0
    def choose(depth,used):
        nonlocal visited,limited
        visited+=1
        if visited>20000 or time.monotonic()>deadline:limited=True;return False
        if depth==len(ordered):return True
        index=ordered[depth]
        for clips in groups[index]:
            ids=[c['asset_id'] for c in clips]
            if any(q in equivalent[k] or batch_plans.overlap(owned[k],owned[q]) for k in ids for q in used):continue
            selected[index]=clips
            if choose(depth+1,used+ids):return True
            selected.pop(index,None)
        return False
    complete=all(groups) and choose(0,[])
    if complete:
        for i,clips in selected.items():
            cursor=rows[i]['start_frame']
            for clip in clips:
                clip.update(timeline_start_frame=cursor,timeline_end_frame=cursor+clip['frames'],
                            video_url='/api/media/'+clip['asset_id'],source_name=owned[clip['asset_id']]['source_name'])
                cursor+=clip['frames']
            rows[i]['clips']=clips
    return {'rows':rows,'fit_found':bool(complete),'search_limited':limited,'visited':visited,
        'total_frames':rows[-1]['end_frame'] if rows else 0,'fps':FPS,
        'message':('已找到一套按实际口播时长拼接的画面草案。' if complete else '本次搜索未找到整条可用安排；请补充缺段或相互占用的候选。'),
        'limitations':'单段最多8个不同镜头；有限搜索不代表理论最大容量。此处检查时长与重复，不代表画面语义、品牌或字幕审核通过；尚未批量生成有声成片。',
        'render_ready':False,'kind':'narration_fit_draft'}

def get(identifier,product_id):
    production.read(identifier,product_id)
    try:
        state,root,audio,signature=audio_timeline.load(identifier,product_id)
    except service.DomainError as error:
        return {'audio_ready':False,'fit_found':False,'rows':[],'message':str(error),'render_ready':False}
    with production.LOCK:
        plan,owned,choices,gaps,excluded=batch_plans.inspect(identifier,product_id)
        fingerprints,_=frame_similarity.snapshot(plan,owned)
        result=fit(plan,owned,choices,audio,fingerprints)
    return result|{'audio_ready':True,'audio_signature':signature,'material_revision':plan['revision'],
                   'audio_duration':audio['total_samples']/32000,'excluded':excluded}
