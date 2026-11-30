"""Bounded, persisted edit-order proposals. These are not rendered videos."""
import hashlib,json,math,random,re,time
from collections import Counter
from . import db,service,production,material_plan,frame_similarity,picture_usage

def folder(identifier):return production.folder(identifier)/'batch-plans'
def digest(value):return hashlib.sha256(service.json_text(value).encode()).hexdigest()
def source_signature(plan):
    return digest({'revision':plan['revision'],'framework':plan['framework_digest'],
        'material_product':plan['material']['id'] if plan['material'] else None,
        'slots':[{k:s.get(k) for k in ('id','category','asset_ids','observation','ranges')} for s in plan['slots']]})

def source_matches(record,plan):
    # Earlier versions incremented revision even for a no-op save. Revalidate the
    # entire captured input using its original revision; never rewrite history.
    return source_signature(plan | {'revision':record['material_revision']})==record['material_signature']

def usage_matches(record,plan):
    """Old batches stay readable, but never acquire unperformed purpose checks."""
    return (record.get('usage_schema')==1 and plan.get('usage_status')=='ready'
        and bool(record.get('usage_signature'))
        and record['usage_signature']==plan.get('usage_signature'))

def overlap(a,b):
    return a['source_id']==b['source_id'] and min(a['end'],b['end'])>max(a['start'],b['start'])+.001

def same_picture(a,b):
    if a['sha256']==b['sha256']:return True
    shared=min(a['end'],b['end'])-max(a['start'],b['start'])
    return a['source_id']==b['source_id'] and shared>=.5*min(a['end']-a['start'],b['end']-b['start'])

def matching_count(left,right,equivalent):
    """Maximum overlap independent of ordering; shuffling is not replacement."""
    assigned={}
    def find(key,seen):
        for j,other in enumerate(right):
            if j in seen or other not in equivalent[key]:continue
            seen.add(j)
            if j not in assigned or find(assigned[j],seen):assigned[j]=key;return True
        return False
    return sum(find(key,set()) for key in left)

def inspect(identifier,product_id):
    with production.LOCK:
        state,material=material_plan.context(identifier,product_id)
        if not material:raise service.DomainError('先关联同产品素材库',409)
        usage=material_plan.usage_snapshot(state,material)
        plan=material_plan.present(state,material,material_plan.read(state,material),usage)
    plan.update(usage_status=usage['status'],usage_signature=usage.get('signature'),
                usage_schema=1,usage_snapshot=usage.get('record'),usage_reason=usage['reason'])
    checks=picture_usage.checker(usage)
    owned={a['id']:a for a in db.rows('SELECT a.*,s.name AS source_name FROM assets a JOIN sources s ON s.id=a.source_id WHERE a.product_id=?',(plan['material']['id'],))}
    choices=[];gaps=[];excluded=[]
    for slot in plan['slots']:
        values=[]
        for key in slot['asset_ids']:
            a=owned.get(key)
            if not a or not material_plan.asset_view(a)['available'] or a['status']=='rejected' or a['quality']!='ok':
                excluded.append({'slot':slot['id'],'asset_id':key,'reason':'镜头缺失、被拒绝或质量异常'});continue
            try:interval=material_plan.usable_range(slot,a)
            except service.DomainError as e:
                excluded.append({'slot':slot['id'],'asset_id':key,'reason':str(e)});continue
            verdict=checks.check_pool(slot['id'],a,interval['start'],interval['end'])
            if not verdict['allowed']:
                excluded.append({'slot':slot['id'],'asset_id':key,**verdict});continue
            values.append(key)
        if not values:gaps.append(slot['id'])
        choices.append(values)
    return plan,owned,choices,gaps,excluded

def generate(identifier,product_id,body,actor):
    # Serialize with candidate edits, but never alter production/audio/review state.
    with production.LOCK:
        plan,owned,choices,gaps,excluded=inspect(identifier,product_id)
        if body['revision']!=plan['revision']:raise service.DomainError('素材安排已变化，请刷新后生成',409)
        if plan['usage_status']!='ready':
            raise service.DomainError('先核对原片与候选的画面用途：'+plan['usage_reason']+'。已有素材选择和历史成片保留。',409)
        minimum_seconds=body.get('minimum_clip_seconds',0)
        for i,(slot,options) in enumerate(zip(plan['slots'],choices)):
            allowed=[]
            for key in options:
                if material_plan.usable_range(slot,owned[key])['duration']+.000001 < minimum_seconds:
                    excluded.append({'slot':slot['id'],'asset_id':key,'reason':f'选用区间短于{minimum_seconds:g}秒'})
                else:allowed.append(key)
            choices[i]=allowed
            if not allowed and slot['id'] not in gaps:gaps.append(slot['id'])
        if gaps:raise service.DomainError('这些分镜缺少用途与时长均符合的可用候选：'+', '.join(gaps)+'。请补齐同用途素材、核对使用区间或调整最短镜头时长，不能用产品展示填补清洁动作。',409)
        desired=body['count'];minimum=body['minimum_difference'];seed=body['seed']
        fingerprints,similarity_signature=frame_similarity.snapshot(plan,owned)
        rng=random.Random(seed);keys=sorted({k for group in choices for k in group});equivalent={k:{q for q in keys if same_picture(owned[k],owned[q]) or (k in fingerprints and q in fingerprints and frame_similarity.near(fingerprints[k],fingerprints[q]))} for k in keys}
        needed=math.ceil(len(choices)*minimum-1e-9);limit=math.floor(len(choices)*body['max_source_share']+1e-9)
        limit=max(1,limit);versions=[];usage=Counter();attempts=0;start=time.monotonic();exhausted=False
        max_attempts=min(6000,max(400,desired*80))
        while len(versions)<desired and attempts<max_attempts:
            if time.monotonic()-start>8:exhausted=True;break
            attempts+=1;selected=[];sources=Counter()
            for options in choices:
                viable=[k for k in options if sources[owned[k]['source_id']]<limit and
                    not any(q in equivalent[k] or overlap(owned[k],owned[q]) for q in selected) and
                    (not selected or not body['avoid_adjacent_source'] or owned[k]['source_id']!=owned[selected[-1]]['source_id'])]
                if not viable:break
                rng.shuffle(viable);viable.sort(key=lambda k:usage[k]);chosen=viable[0]
                selected.append(chosen);sources[owned[chosen]['source_id']]+=1
            if len(selected)!=len(choices):continue
            if any(len(choices)-matching_count(selected,other,equivalent)<needed for other in versions):continue
            versions.append(selected);usage.update(selected)
        minimum_actual=min((len(choices)-matching_count(a,b,equivalent) for i,a in enumerate(versions) for b in versions[:i]),default=None)
        asset_keys=sorted({k for v in versions for k in v})
        assets={k:{field:owned[k][field] for field in ('id','source_id','source_name','start','end','sha256','revision','category','status','quality','actual_duration')} for k in asset_keys}
        identifier_hash=digest({'visual':similarity_signature,'source':source_signature(plan),'usage':plan['usage_signature'],'options':body,'assets':assets,'versions':versions})[:32]
        record={'schema':3,'similarity_signature':similarity_signature,'visual_fingerprinted_candidates':len(fingerprints),'candidate_count':len(keys),'similarity_method':frame_similarity.METHOD,'id':identifier_hash,'product_id':product_id,'production_id':identifier,
            'created':db.now(),'actor':actor,'material_signature':source_signature(plan),'material_revision':plan['revision'],
            'usage_schema':1,'usage_signature':plan['usage_signature'],'usage_snapshot':plan['usage_snapshot'],
            'framework_digest':plan['framework_digest'],'options':body,'requested_count':desired,'actual_count':len(versions),
            'attempts':attempts,'search_limited':exhausted or len(versions)<desired,'minimum_changed_shots':minimum_actual,
            'minimum_difference_actual':minimum_actual/len(choices) if minimum_actual is not None else None,
            'excluded':excluded,'assets':assets,'slots':[{k:s[k] for k in ('id','zh','th','requirement','speaker')} for s in plan['slots']],
            'variants':[{'id':f'V{i:03d}','asset_ids':v,'source_count':len({owned[k]['source_id'] for k in v}),
                         'clips':[{'asset_id':k,**material_plan.usable_range(plan['slots'][j],owned[k])} for j,k in enumerate(v)],
                         'footage_seconds':round(sum(material_plan.usable_range(plan['slots'][j],owned[k])['duration'] for j,k in enumerate(v)),3)} for i,v in enumerate(versions,1)],
            'render_ready':False,'timing_mode':'untimed_material_order',
            'difference_scope':'本批次方案两两对比，不计纯调序；相同内容及同源重叠≥较短片段50%按相同画面计。裁剪同一镜头不计作新增差异，近似检查仍保守使用整段指纹。另将至少2个代表帧按顺序近似匹配的镜头保守计为相同画面；存在漏检和误判，不是平台查重或过审保证。'}
        target=folder(identifier)/(identifier_hash+'.json')
        if not target.exists():service.atomic_json(target,record)
        return get(identifier,product_id,identifier_hash)

def get(identifier,product_id,batch_id):
    if not re.fullmatch(r'[a-f0-9]{32}',batch_id):raise service.DomainError('批次编号无效',422)
    production.read(identifier,product_id)
    try:record=json.loads((folder(identifier)/(batch_id+'.json')).read_text(encoding='utf-8'))
    except FileNotFoundError:raise service.DomainError('批次不存在',404)
    if record['product_id']!=product_id:raise service.DomainError('批次不属于此产品',409)
    warnings=['缺少新口播实际时长与逐段音画匹配，当前仅为镜头排列方案。','候选画面与台词、字幕残留和品牌仍需核对。']
    stale=False
    try:
        plan,owned,_,_,_=inspect(identifier,product_id)
        stale=not source_matches(record,plan)
        if not usage_matches(record,plan):
            stale=True;warnings.append('本批未核对当前原片与候选的画面用途，或用途证据已变化；仅保留历史查看，不自动沿用。')
        record['current_material_revision']=plan['revision']
        record['unchanged_material_resave']=not stale and plan['revision']!=record['material_revision']
        if record['unchanged_material_resave']:
            warnings.append(f'素材保存版本已到v{plan["revision"]}，选用内容与本批v{record["material_revision"]}完全一致，继续复用此批安排。')
        current_fingerprints,current_signature=frame_similarity.snapshot(plan,owned)
        if record.get('similarity_signature')!=current_signature:
            stale=True;warnings.append('画面近似检查规则或索引已更新，请重新生成组合；旧差异值未包含当前检查。')
        if not stale:
            from . import material_quality
            qr=material_quality.status(identifier,product_id).get('report')
            if not qr or qr.get('stale'):
                warnings.append('候选画面文字检查尚未完成或已过期，请在素材页检查；不能据此认定无字幕或品牌一致。')
            else:
                qs=qr['summary']
                warnings.append(f"当前候选池抽样文字检查：{qs['with_text']}个区间识别到文字，{qs['subtitle_suspects']}个疑似字幕位置，{qs['failed_ranges']}个区间有识别失败；请在素材页逐项核对。该统计覆盖整个候选池，不是当前单套成片的审核结论。")
        issues=[s['id'] for s in plan['slots'] if s.get('observation')]
        if issues:warnings.append('代表帧核对发现待处理问题：'+', '.join(issues)+'；请返回分镜素材页查看。')
    except service.DomainError as e:
        # Retain readable history even after framework edits.
        if e.status!=409:raise
        stale=True;warnings.append(str(e));owned={a['id']:a for a in db.rows('SELECT * FROM assets WHERE id IN ('+','.join('?' for _ in record['assets'])+')',list(record['assets']))} if record['assets'] else {}
    if record.get('visual_fingerprinted_candidates',0)<record.get('candidate_count',len(record['assets'])):warnings.append('部分候选没有有效画面指纹；先在素材页更新本地索引，才能覆盖这些镜头的跨文件近似检查。')
    changed=[];pending=set()
    for key,snapshot in record['assets'].items():
        a=owned.get(key)
        if not a or not material_plan.asset_view(a)['available'] or any(a[f]!=snapshot[f] for f in ('revision','sha256','status','quality')):
            changed.append(key)
        if a and a['status']!='approved':pending.add(key)
    if changed:stale=True;warnings.append(f'{len(changed)} 个镜头的文件、审核或版本状态已变化，请重新生成方案。')
    if stale:warnings.insert(0,'此批次依据旧素材安排生成，当前仅可查看历史。')
    if any(clip['duration']<1 for variant in record['variants'] for clip in variant.get('clips',[])):warnings.append('部分选定区间不足1秒，仍需按真实口播时长拼接其他画面；不会拉长或循环冒充时长已足够。')
    if pending:warnings.append(f'{len(pending)} 个镜头仍未通过素材审核。')
    if record['actual_count']<record['requested_count']:warnings.append('在本次搜索预算与组合约束内未凑足数量；可增加不同来源候选后重试，不会复制已有方案凑数。')
    record.update(stale=stale,warnings=warnings,changed_assets=changed,pending_assets=len(pending),render_ready=False)
    return record

def listing(identifier,product_id):
    production.read(identifier,product_id)
    result=[]
    for p in folder(identifier).glob('*.json'):
        r=json.loads(p.read_text(encoding='utf-8'))
        if r['product_id']==product_id:result.append({k:r[k] for k in ('id','created','actual_count','requested_count','material_revision')})
    return {'items':sorted(result,key=lambda r:r['created'],reverse=True)[:50]}
