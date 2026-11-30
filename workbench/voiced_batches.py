"""Bounded narrated edit plans tied to verified audio and unchanged footage."""
import json
import itertools
import math
import random
import re
import time
from collections import Counter

from . import audio_fit, audio_timeline, batch_plans, db, frame_similarity
from . import material_plan, production, service

FPS = 30
METHOD = 'sample-bound-multi-shot-v1'
ASSET_FIELDS = ('id', 'source_id', 'source_name', 'start', 'end', 'sha256',
                'revision', 'category', 'status', 'quality', 'actual_duration')


def folder(identifier):
    return production.folder(identifier) / 'voiced-batches'


def options(body):
    result = dict(revision=body.get('revision'), count=body.get('count', 12),
        seed=body.get('seed', 1), minimum_clip_seconds=body.get('minimum_clip_seconds', 1),
        minimum_difference=body.get('minimum_difference', .4),
        max_source_share=body.get('max_source_share', .4),
        avoid_adjacent_source=body.get('avoid_adjacent_source', True),
        audio_signature=body.get('audio_signature'))
    for key, low, high in [('revision', 0, 2**53), ('count', 1, 100), ('seed', 0, 2147483647)]:
        if not isinstance(result[key], int) or not low <= result[key] <= high:
            raise service.DomainError('有声批次参数无效：' + key, 422)
    for key, low, high in [('minimum_clip_seconds', 0, 30), ('minimum_difference', .4, 1), ('max_source_share', .1, 1)]:
        value = result[key]
        if not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
            raise service.DomainError('有声批次参数无效：' + key, 422)
    if not isinstance(result['avoid_adjacent_source'], bool) or not re.fullmatch(r'[a-f0-9]{64}', result['audio_signature'] or ''):
        raise service.DomainError('请提供当前真实口播的签名与有效组合参数', 422)
    return result


def difference(left, right, equivalent):
    """Extra shots or reordered copies cannot hide containment of either cut."""
    denominator = min(len(left), len(right))
    return 1 - batch_plans.matching_count(left, right, equivalent) / denominator if denominator else 0


def partial_difference_upper_bound(selected_mask, remaining_groups, previous_mask):
    """Optimistic difference for this branch; exact IDs only, never near counts."""
    # Complete variants cannot repeat an asset, so slot-local minima of exact
    # reused IDs add safely. Ignoring cross-slot competition is optimistic.
    reused = (selected_mask & previous_mask).bit_count()
    maximum_shots = selected_mask.bit_count()
    for groups in remaining_groups:
        reused += min((group['mask'] & previous_mask).bit_count() for group in groups)
        maximum_shots += max(len(group['clips']) for group in groups)
    # A shorter eventual variant only makes the denominator smaller. Near
    # matches can only increase reuse and remain checked at complete leaves.
    denominator = min(previous_mask.bit_count(), maximum_shots)
    return max(0.0, 1 - reused / denominator) if denominator else 0.0


def asset_unchanged(asset, snapshot):
    if not asset or not material_plan.asset_view(asset)['available']:
        return False
    if any(asset.get(field) != snapshot.get(field) for field in ASSET_FIELDS if field != 'source_name'):
        return False
    try:
        return service.file_hash(service.data_path(asset['path'])) == snapshot['sha256']
    except (OSError, service.DomainError):
        return False


def diversity_upper_bound(candidate_count, minimum_shots):
    """For m<=n and m>=M: |A∩B|>=m+n-U, so difference<=(U-M)/M."""
    return min(1.0,max(0.0,(candidate_count-minimum_shots)/minimum_shots)) if minimum_shots else 0.0


def diversity_capacity(plan,owned,choices,audio,minimum_frames,target):
    # No sampled option domain, picture dedup, source limits or cross-slot
    # competition enters this proof: U is optimistic and M is a safe lower bound.
    universe=set();minimum_shots=0;slots=[];insufficient=[]
    for slot,keys,voice in zip(plan['slots'],choices,audio['slots']):
        needed=(voice['end_sample']*FPS+31999)//32000-(voice['start_sample']*FPS+31999)//32000
        eligible=[]
        for key in keys:
            frames=math.floor(material_plan.usable_range(slot,owned[key])['duration']*FPS+1e-6)
            if frames>=min(minimum_frames,needed):eligible.append((key,frames));universe.add(key)
        available=sorted((frames for _,frames in eligible),reverse=True)
        capacity=count=0
        for frames in available:
            count+=1;capacity+=frames
            if capacity>=needed:break
        if capacity<needed:
            insufficient.append(slot['id'])
            # No current complete solution exists; still record an optimistic
            # conditional count rather than fabricating zero-shot segments.
            count=max(1,count+1)
        minimum_shots+=count
        slots.append({'id':slot['id'],'required_frames':needed,'minimum_shots':count,'eligible_candidates':len(eligible),'capacity_sufficient':capacity>=needed})
    upper=diversity_upper_bound(len(universe),minimum_shots)
    required=math.ceil(minimum_shots*(1+target)-1e-9)
    return {'eligible_unique_candidates':len(universe),'minimum_shots_per_variant':minimum_shots,
        'pairwise_difference_upper_bound':upper,'target_difference':target,
        'target_possible_by_count':upper+1e-9>=target,
        'required_candidates_at_current_minimum':required,
        'additional_candidates_at_current_minimum':max(0,required-len(universe)),
        'insufficient_capacity_slots':insufficient,'slots':slots,
        'basis':'U为所有达到单镜头最短时长的候选并集；M按每段最长可用区间乐观相加，忽略重复、来源及争用。两套长度不同时仍以较少镜头数为分母，上界为min(1,max(0,(U-M)/M))。加入更长镜头后M及补料数量会重新计算。'}


def clip_options(slot, keys, owned, needed, blocked, bits, minimum, source_limit, deadline, rng):
    """Fair samples across shot counts; longer cuts do not monopolize a prefix."""
    values=[]
    for key in keys:
        span=material_plan.usable_range(slot,owned[key]);frames=math.floor(span['duration']*FPS+1e-6)
        if frames>=min(minimum,needed):
            values.append({'asset_id':key,'start':span['start'],'available_frames':frames})
    values.sort(key=lambda c:c['asset_id'])
    groups=[];best=0;capped=False;seen=set()
    max_shots=min(8,len(values),needed//min(minimum,needed))
    target=max(24,192//max(1,max_shots))
    for size in range(1,max_shots+1):
        combinations=math.comb(len(values),size)
        # Small sets are exhaustive. Large sets use rotating anchors and seeded
        # uniform samples, so the first candidate cannot occupy every option.
        exhaustive=combinations<=384
        candidates=itertools.combinations(range(len(values)),size) if exhaustive else (
            tuple(sorted([anchor%len(values)]+rng.sample([i for i in range(len(values)) if i!=anchor%len(values)],size-1)))
            for anchor in range(min(1024,len(values)*24)))
        accepted=0
        for indexes in candidates:
            if time.monotonic()>=deadline:capped=True;break
            if indexes in seen:continue
            seen.add(indexes);mask=forbidden=0;capacity=Counter();valid=True
            for i in indexes:
                key=values[i]['asset_id']
                if bits[key]&forbidden:valid=False;break
                mask|=bits[key];forbidden|=blocked[key]
                capacity[owned[key]['source_id']]+=values[i]['available_frames']
            if not valid:continue
            best=max(best,sum(capacity.values()))
            if sum(min(frames,source_limit) for frames in capacity.values())<needed:continue
            minimum_by_source=Counter(owned[values[i]['asset_id']]['source_id'] for i in indexes)
            if any(count*min(minimum,needed)>source_limit for count in minimum_by_source.values()):continue
            groups.append({'clips':[values[i] for i in indexes],'mask':mask,'blocked':forbidden,'capacity':capacity,'minimum':minimum_by_source})
            accepted+=1
            if not exhaustive and accepted>=target:capped=True;break
        if not exhaustive:capped=True
        if time.monotonic()>=deadline:break
    return groups,best,capped


def allocate(group,needed,minimum,owned,remaining,order=None):
    """Allocate exact frames using live source budgets, never extend footage."""
    clips=[dict(c,frames=min(minimum,needed)) for c in group['clips']]
    budget=Counter(remaining)
    for c in clips:budget[owned[c['asset_id']]['source_id']]-=c['frames']
    if any(v<0 for v in budget.values()):return None
    left=needed-sum(c['frames'] for c in clips)
    if left<0:return None
    while left:
        active=[i for i,c in enumerate(clips) if c['frames']<c['available_frames'] and budget[owned[c['asset_id']]['source_id']]>0]
        if not active:return None
        if order is not None:active.sort(key=lambda i:order.index(i))
        share=left if order is not None else max(1,math.ceil(left/len(active)))
        for i in active:
            c=clips[i];source=owned[c['asset_id']]['source_id']
            count=min(share,left,c['available_frames']-c['frames'],budget[source])
            c['frames']+=count;budget[source]-=count;left-=count
            if not left:break
    return clips


def arrangements(clips,owned,before,after,avoid,rng):
    if not avoid:return [clips]
    sources=[owned[c['asset_id']]['source_id'] for c in clips]
    result=[];visits=0
    def walk(order,left,last):
        nonlocal visits
        visits+=1
        if visits>160 or len(result)>=4:return
        if not left:
            if after is None or last!=after:result.append([clips[i] for i in order])
            return
        candidates=list(left);rng.shuffle(candidates)
        counts=Counter(sources[i] for i in left)
        candidates.sort(key=lambda i:-counts[sources[i]])
        for i in candidates:
            if sources[i]!=last:walk(order+[i],[q for q in left if q!=i],sources[i])
    walk([],list(range(len(clips))),before)
    return result


def generate(identifier, product_id, body, actor):
    if 'master_signature' in body:
        from . import master_batches
        return master_batches.generate(identifier, product_id, body, actor)
    body = options(body)
    with production.LOCK:
        from . import master_workspace
        master_workspace.ensure_batch_generation_allowed(identifier, product_id)
        state, _, audio, signature = audio_timeline.load(identifier, product_id)
        if signature != body['audio_signature']:
            raise service.DomainError('口播版本已变化，请刷新实际音轨后生成有声组合', 409)
        plan, owned, choices, _, excluded = batch_plans.inspect(identifier, product_id)
        if body['revision'] != plan['revision']:
            raise service.DomainError('素材安排已变化，请刷新后生成有声组合', 409)
        if plan['usage_status'] != 'ready':
            raise service.DomainError('先核对原片与候选的画面用途：' + plan['usage_reason'] + '。已有素材与历史成片保留。', 409)
        if len(plan['slots']) != len(audio['slots']) or not audio['slots']:
            raise service.DomainError('文案分段与真实口播分段不一致', 409)
        fingerprints, visual_signature = frame_similarity.snapshot(plan, owned)
        keys = sorted({key for group in choices for key in group})
        equivalent = {key: {other for other in keys if batch_plans.same_picture(owned[key], owned[other]) or
            (key in fingerprints and other in fingerprints and frame_similarity.near(fingerprints[key], fingerprints[other]))} for key in keys}
        started = time.monotonic()
        deadline = started + 8
        option_deadline = started + 3
        minimum_frames = max(1, math.ceil(body['minimum_clip_seconds'] * FPS))
        diversity_bound=diversity_capacity(plan,owned,choices,audio,minimum_frames,body['minimum_difference'])
        count_limited=body['count']>1 and not diversity_bound['target_possible_by_count']
        search_target=1 if count_limited else body['count']
        total_frames=(audio['total_samples']*FPS+31999)//32000
        source_limit=math.floor(total_frames*body['max_source_share']+1e-6)
        bits={key:1<<i for i,key in enumerate(keys)}
        blocked={key:sum(bits[other] for other in keys if other in equivalent[key] or batch_plans.overlap(owned[key],owned[other])) for key in keys}
        rng = random.Random(body['seed'])
        slots, groups, rows = [], [], []
        limited = False
        for index,(slot, candidates, voice) in enumerate(zip(plan['slots'], choices, audio['slots'])):
            if slot['id'] != voice['id']:
                raise service.DomainError('文案分段与真实口播分段不一致', 409)
            start = (voice['start_sample'] * FPS + 31999) // 32000
            end = (voice['end_sample'] * FPS + 31999) // 32000
            needed = end - start
            if needed < 1:
                raise service.DomainError(slot['id'] + '口播短于一帧，无法安排完整画面', 409)
            now=time.monotonic()
            slot_deadline=now+max(0,option_deadline-now)/(len(plan['slots'])-index)
            values, found, capped = clip_options(slot,candidates,owned,needed,blocked,bits,minimum_frames,source_limit,slot_deadline,rng)
            groups.append(values);limited |= capped
            capacity = 0
            for key in candidates:
                span = material_plan.usable_range(slot, owned[key])
                frames = math.floor(span['duration'] * FPS + 1e-6)
                if frames >= min(minimum_frames, needed): capacity += frames
                else: excluded.append({'slot': slot['id'], 'asset_id': key, 'reason': '使用区间短于本段最短镜头要求'})
            slots.append({k: slot[k] for k in ('id', 'speaker', 'zh', 'th', 'requirement')} |
                {k: voice[k] for k in ('start', 'end', 'start_sample', 'end_sample')} |
                {'start_frame': start, 'end_frame': end})
            rows.append({'id': slot['id'], 'speaker': slot['speaker'], 'zh': slot['zh'], 'th': slot['th'],
                'audio_start': voice['start'], 'audio_end': voice['end'],
                'audio_seconds': (voice['end_sample'] - voice['start_sample']) / 32000,
                'start_frame': start, 'end_frame': end, 'required_frames': needed,
                'candidate_count': len(candidates), 'fit_found': bool(values), 'search_limited': capped,
                'capacity_upper_bound_seconds': capacity / FPS,
                'missing_seconds_lower_bound': max(0, needed - capacity) / FPS,
                'found_capacity_seconds': found / FPS})
        usage, versions, variants, version_masks = Counter(), [], [], []
        attempts = visits = 0
        max_attempts = min(6000, max(200, body['count'] * 80))
        while all(groups) and len(variants) < search_target and attempts < max_attempts and time.monotonic() < deadline:
            attempts += 1
            chosen = {}
            attempt_visits = 0

            def choose(forbidden, source_frames, selected_mask=0):
                nonlocal visits, attempt_visits, limited
                visits += 1;attempt_visits += 1
                if attempt_visits > 5000 or time.monotonic() >= deadline:
                    limited = True;return False
                if len(chosen) == len(groups):
                    ids = [c['asset_id'] for index in range(len(groups)) for c in chosen[index]]
                    return all(difference(ids, other, equivalent) + 1e-9 >= body['minimum_difference'] for other in versions)
                remaining=Counter({source:source_limit-source_frames[source] for source in {a['source_id'] for a in owned.values()}})
                feasible=[]
                # Forward-check every unassigned slot; select the most constrained
                # slot rather than spending the budget on early flexible dialogue.
                for index,group_options in enumerate(groups):
                    if index in chosen:continue
                    needed=rows[index]['required_frames'];minimum=min(minimum_frames,needed)
                    viable=[g for g in group_options if not g['mask']&forbidden and
                        all(count*minimum<=remaining[source] for source,count in g['minimum'].items()) and
                        sum(min(frames,remaining[source]) for source,frames in g['capacity'].items())>=needed]
                    if not viable:return False
                    feasible.append((index,viable))
                if version_masks:
                    remaining_groups = [values for _, values in feasible]
                    if any(partial_difference_upper_bound(selected_mask, remaining_groups, previous) + 1e-9 < body['minimum_difference']
                           for previous in version_masks):
                        return False
                index,candidates=min(feasible,key=lambda pair:len(pair[1]))
                rng.shuffle(candidates)
                candidates.sort(key=lambda group:(sum(usage[c['asset_id']] for c in group['clips']),len(group['clips'])))
                needed=rows[index]['required_frames']
                before=owned[chosen[index-1][-1]['asset_id']]['source_id'] if index-1 in chosen else None
                after=owned[chosen[index+1][0]['asset_id']]['source_id'] if index+1 in chosen else None
                for group in candidates:
                    if time.monotonic()>=deadline:limited=True;return False
                    allocations=[]
                    orders=[None,list(range(len(group['clips']))),list(reversed(range(len(group['clips']))))]
                    for order in orders:
                        allocated=allocate(group,needed,minimum_frames,owned,remaining,order)
                        if allocated is not None and allocated not in allocations:allocations.append(allocated)
                    for allocated in allocations:
                        for clips in arrangements(allocated,owned,before,after,body['avoid_adjacent_source'],rng):
                            added=Counter()
                            for clip in clips:added[owned[clip['asset_id']]['source_id']]+=clip['frames']
                            chosen[index]=clips
                            if choose(forbidden|group['blocked'],source_frames+added,selected_mask|group['mask']):return True
                            chosen.pop(index,None)
                            if attempt_visits>5000 or time.monotonic()>=deadline:return False
                return False

            if not choose(0, Counter()):
                continue
            clips = []
            for index, slot in enumerate(slots):
                selected=chosen[index]
                cursor = slot['start_frame']
                for clip in selected:
                    clips.append({'slot_id': slot['id'], 'asset_id': clip['asset_id'],
                        'start': clip['start'], 'end': clip['start'] + clip['frames'] / FPS,
                        'frames': clip['frames'], 'timeline_start_frame': cursor,
                        'timeline_end_frame': cursor + clip['frames']})
                    cursor += clip['frames']
                assert cursor == slot['end_frame']
            ids = [c['asset_id'] for c in clips]
            versions.append(ids)
            version_masks.append(sum(bits[key] for key in ids))
            usage.update(ids)
            source_frames = Counter()
            for clip in clips:
                source_frames[owned[clip['asset_id']]['source_id']] += clip['frames']
            variants.append({'id': f'V{len(variants)+1:03d}', 'frames': total_frames,
                'duration': total_frames / FPS, 'clips': clips, 'asset_ids': ids,
                'source_count': len(source_frames), 'max_source_share_actual': max(source_frames.values()) / total_frames})
        limited |= len(variants) < search_target
        selected_keys = sorted({key for version in versions for key in version})
        assets = {key: {field: owned[key][field] for field in ASSET_FIELDS} for key in selected_keys}
        if any(not asset_unchanged(owned[key], snapshot) for key, snapshot in assets.items()):
            raise service.DomainError('选定镜头文件已变化，请重新处理素材后生成', 409)
        source_signature = batch_plans.source_signature(plan)
        minimum = min((difference(a, b, equivalent) for i, a in enumerate(versions) for b in versions[:i]), default=None)
        batch_id = batch_plans.digest({'method': METHOD, 'audio': signature, 'material': source_signature, 'usage': plan['usage_signature'],
            'visual': visual_signature, 'options': body, 'assets': assets, 'variants': variants})[:32]
        record = {'schema': 1, 'method': METHOD, 'kind': 'narrated_review_batch', 'final_video': False,
            'id': batch_id, 'production_id': identifier, 'product_id': product_id, 'name': state.get('name', ''),
            'created': db.now(), 'actor': actor, 'audio_signature': signature,
            'audio_identity': audio['audio_identity'], 'audio_sha256': audio['audio_sha256'],
            'audio_source': audio['audio_source'], 'subtitle_hashes': audio['subtitle_hashes'],
            'sample_rate': 32000, 'total_samples': audio['total_samples'], 'audio_duration': audio['total_samples'] / 32000,
            'fps': FPS, 'total_frames': total_frames, 'material_signature': source_signature,
            'material_revision': plan['revision'], 'framework_digest': plan['framework_digest'],
            'usage_schema': 1, 'usage_signature': plan['usage_signature'], 'usage_snapshot': plan['usage_snapshot'],
            'similarity_signature': visual_signature, 'similarity_method': frame_similarity.METHOD,
            'visual_fingerprinted_candidates': len(fingerprints), 'candidate_count': len(keys),
            'options': body, 'requested_count': body['count'], 'actual_count': len(variants),
            'attempts': attempts, 'visited': visits, 'search_limited': limited,
            'diversity_bound':diversity_bound,'count_limited_by_diversity':count_limited,'searched_count':search_target,
            'minimum_difference_actual': minimum, 'excluded': excluded, 'rows': rows,
            'assets': assets, 'slots': slots, 'variants': variants, 'timing_mode': 'actual_narration_samples',
            'difference_scope': '本批次两两比较实际选用镜头；同画面及调序不算替换，以两套中较少镜头数为分母。来源占比按视频帧计算。40%是内部组合要求，不是平台过审保证。',
            'capacity_note': '容量上限尚未扣除相同画面、重叠和跨段争用；缺秒下限只陈述可确定缺口。有限搜索没有找到安排不等于理论无解。'}
        target = folder(identifier) / (batch_id + '.json')
        if not target.exists():
            service.atomic_json(target, record)
        return get(identifier, product_id, batch_id)


def get(identifier, product_id, batch_id):
    production.read(identifier, product_id)
    if not re.fullmatch(r'[a-f0-9]{32}', batch_id):
        raise service.DomainError('有声批次编号无效', 422)
    try:
        record = json.loads((folder(identifier) / (batch_id + '.json')).read_text(encoding='utf-8'))
    except FileNotFoundError:
        raise service.DomainError('有声批次不存在', 404)
    if record['production_id'] != identifier or record['product_id'] != product_id:
        raise service.DomainError('有声批次不属于当前产品与框架', 409)
    if record.get('kind') == 'master_bound':
        from . import master_batches
        return master_batches.get(identifier, product_id, record)
    stale, warnings, changed = False, [], []
    try:
        _, _, _, signature = audio_timeline.load(identifier, product_id)
        if signature != record['audio_signature']:
            stale = True
            warnings.append('实际口播版本已变化，请重新生成有声组合。')
    except service.DomainError as error:
        stale = True
        warnings.append(str(error))
    owned = {}
    try:
        plan, owned, _, _, _ = batch_plans.inspect(identifier, product_id)
        record['current_material_revision'] = plan['revision']
        if not batch_plans.source_matches(record, plan):
            stale = True
            warnings.append('候选素材安排已变化，请重新生成有声组合。')
        if not batch_plans.usage_matches(record, plan):
            stale = True
            warnings.append('画面用途尚未核对或证据已变化；历史保留，不能按旧用途继续生成。')
        if frame_similarity.snapshot(plan, owned)[1] != record['similarity_signature']:
            stale = True
            warnings.append('画面近似检查索引已变化，请重新生成有声组合。')
        if any(s.get('observation') for s in plan['slots']):
            warnings.append('部分分镜有代表画面核对问题，请回素材页处理；时长匹配不代表语义匹配。')
    except service.DomainError as error:
        stale = True
        warnings.append(str(error))
    pending = 0
    for key, snapshot in record['assets'].items():
        asset = owned.get(key)
        if not asset_unchanged(asset, snapshot):
            changed.append(key)
        if asset and asset['status'] != 'approved':
            pending += 1
    if changed:
        stale = True
        warnings.append(f'{len(changed)}个选定镜头的文件、版本或审核状态已变化。')
    if pending:
        warnings.append(f'{pending}个选定镜头仍待审核；当前仅可作内部有声检查，不能视为合格发布成片。')
    warnings.append('字幕残留、品牌、画面与台词匹配及配音内容仍需核对；本批次不会改变素材审核状态。')
    if record['visual_fingerprinted_candidates'] < record['candidate_count']:
        warnings.append('部分候选没有有效代表帧指纹，跨文件近似检查尚未完整覆盖。')
    bound=record.get('diversity_bound')
    if bound and not bound['target_possible_by_count']:
        warnings.append(f"完整候选并集为{bound['eligible_unique_candidates']}个，每套至少需{bound['minimum_shots_per_variant']}个镜头；两套镜头差异即使乐观估计也最多{bound['pairwise_difference_upper_bound']:.1%}，达不到{bound['target_difference']:.0%}目标。按当前最少镜头数口径还需补{bound['additional_candidates_at_current_minimum']}个可用候选；加入更长镜头后会重新计算。当前最多先搜索1套，不会降低差异标准或复制凑数。")
    if record['actual_count'] < record.get('searched_count',record['requested_count']):
        warnings.append('本次有限搜索未找到足够完整安排，请查看逐段容量及跨段候选争用；单槽时长够不代表全局可用。')
    if stale:
        warnings.insert(0, '此有声批次已过期，保留历史供查看；不能继续按它导出。')
    return record | {'stale': stale, 'warnings': warnings, 'pending_assets': pending,
        'changed_assets': changed, 'render_ready': bool(record['variants']) and not stale}


def listing(identifier, product_id):
    production.read(identifier, product_id)
    values = []
    for path in folder(identifier).glob('*.json'):
        row = json.loads(path.read_text(encoding='utf-8'))
        if row['production_id'] == identifier and row['product_id'] == product_id:
            values.append({key: row[key] for key in ('id', 'created', 'actual_count', 'requested_count', 'material_revision', 'audio_duration')})
            values[-1].update({key: row.get(key) for key in ('kind','method','master_signature','picture_signature','finishing_signature','timing_mode')})
    return {'items': sorted(values, key=lambda row: row['created'], reverse=True)[:50]}
