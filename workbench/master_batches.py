"""Bounded batch plans on the complete, sample-exact master axis.

This is deliberately separate from the historical narration-only solver. Fixed
story footage counts towards both whole-film diversity denominators. Evidence,
review and saved edit decisions are prerequisites, never solver side effects.
"""
import copy
import json
import math
import random
import re
import time
from collections import Counter

from . import batch_plans, db, frame_similarity, material_plan, picture_usage
from . import production, service

METHOD = 'master-bound-v1'
KIND = 'master_bound'
RATE, FPS = 32000, 30


def frame(sample):
    return (sample * FPS + RATE - 1) // RATE


def _inputs(identifier, product_id, master):
    if not production.read(identifier, product_id).get('saved'):
        raise service.DomainError('先完成框架保存，再准备完整母版批次',409)
    plan, owned, choices, _, excluded = batch_plans.inspect(identifier, product_id)
    state, material = material_plan.context(identifier, product_id)
    usage = material_plan.usage_snapshot(state, material, master)
    return plan, owned, choices, excluded, usage


def _retained_drama(segment, master, usage):
    """A confirmed original locked shot is preservation, never an auto replacement.

    Permit only the exact original source-to-master mapping in validated observed
    drama evidence. A shifted reference trim or an asset must still fail closed.
    """
    if segment['kind'] != 'reference':
        return False
    decision = next((s for s in master['slots'] if s['id']==segment['slot_id']),{})
    if decision.get('mode')!='locked' or not decision.get('confirmed'):
        return False
    evidence=next((s for s in usage['record']['slots'] if s['id']==segment['slot_id']),{})
    for span in evidence.get('subspans',[]):
        a,b=span.get('target_start_sample'),span.get('target_end_sample')
        if (span.get('purpose')=='locked_drama' and span.get('observation',{}).get('status')=='observed'
            and type(a) is int and type(b) is int and a<=segment['start_sample']<segment['end_sample']<=b):
            start=span['reference_start']+(segment['start_sample']-a)/RATE
            end=start+(segment['end_sample']-segment['start_sample'])/RATE
            if abs(segment['source_start']-start)<1e-9 and abs(segment['source_end']-end)<1e-9 and end<=span['reference_end']+1e-9:
                return True
    return False


def _readiness(master, compiled, plan, owned, choices, usage):
    reasons = list(compiled.get('blocking_reasons', []))
    if [s['id'] for s in plan['slots']] != [s['id'] for s in master['slots']] or len(choices)!=len(plan['slots']):
        reasons.append('素材候选段落与完整母版不一致')
    if master.get('audio_edit_reviews'):
        reasons.append('口播时长调整后尚未重新核对音画')
    if not master.get('master_audio', {}).get('ready'):
        reasons.append('完整母版音轨尚未就绪')
    if master.get('policy', {}).get('stale') or master.get('stale'):
        reasons.append('母版保留/替换标记已过期')
    group_ids = {key for group in master.get('master_structure', {}).get('picture_groups', []) for key in group['slot_ids']}
    undecided = [s['id'] for s in master['slots'] if s['id'] not in group_ids and
                 (not s.get('confirmed') or s.get('mode') not in {'locked', 'replaceable'})]
    if undecided:
        reasons.append('尚未确认保留或替换：' + '、'.join(undecided))
    if usage.get('status') != 'ready':
        reasons.append('画面用途证据未就绪：' + usage.get('reason', '缺少当前完整母版绑定'))
    modes = {s['id']: s.get('mode') for s in master['slots']}
    replaceable = {key for key, mode in modes.items() if mode == 'replaceable' and key not in group_ids}
    fixed = [s for s in compiled.get('segments', []) if s.get('group_id') or s['slot_id'] not in replaceable]
    pending_fixed = sorted({s['asset_id'] for s in fixed if s['kind'] == 'asset' and
                            (owned.get(s['asset_id'], {}).get('status') != 'approved')})
    if pending_fixed:
        reasons.append(f'{len(pending_fixed)} 个保留采用镜头尚未审核通过')
    checks = picture_usage.checker(usage)
    if usage.get('status') == 'ready':
        for s in fixed:
            # Compiled continuous story / explicit silent insertion is immutable;
            # its editorial ownership is the saved structure, not a replacement.
            if s.get('group_id') or s['slot_id'].startswith('I'):
                continue
            if _retained_drama(s,master,usage):
                continue
            media = owned.get(s.get('asset_id')) if s['kind'] == 'asset' else {'kind':'reference', **master['reference']}
            verdict = checks.check_clip(s['slot_id'], media, s['source_start'], s['source_end'],
                                        s['start_sample'], s['end_sample'], usage['context'])
            if not verdict['allowed']:
                reasons.append(s['slot_id'] + '保留画面用途未通过：' + verdict['reason'])
    eligible = []
    rows = []
    for slot, values in zip(plan['slots'], choices):
        approved = [key for key in values if owned[key].get('status') == 'approved' and owned[key].get('quality') == 'ok']
        eligible.append(approved)
        pending = sum(owned.get(k, {}).get('status') != 'approved' for k in slot.get('asset_ids', []) if k in owned)
        rows.append({'id': slot['id'], 'mode': modes.get(slot['id'], 'review'),
                     'approved_candidates': len(approved), 'pending_candidates': pending})
        if slot['id'] in replaceable and not approved:
            reasons.append(slot['id'] + '没有用途匹配且审核通过的候选')
    if not replaceable:
        reasons.append('尚未确认可替换的画面段落，不能复制固定母版凑成批次')
    return {'method': METHOD, 'requires_master_binding': True,
            'blocked': bool(reasons), 'reason': '；'.join(dict.fromkeys(reasons)),
            'blocking_reasons': list(dict.fromkeys(reasons)), 'rows': rows,
            'usage_status': usage.get('status'), 'pending_fixed_assets': len(pending_fixed),
            'replaceable_slots': sorted(replaceable)}, eligible


def capability(identifier, product_id, master):
    """Read-only public explanation; no full render context/import recursion."""
    from . import master_render_plan
    try:
        plan, owned, choices, _, usage = _inputs(identifier, product_id, master)
        return _readiness(master, master_render_plan.compile(master), plan, owned, choices, usage)[0]
    except service.DomainError as error:
        return {'method': METHOD, 'requires_master_binding': True, 'blocked': True,
                'reason': str(error), 'blocking_reasons': [str(error)], 'rows': []}


def context(identifier, product_id):
    from . import master_render
    master, compiled, binding, signature = master_render.context(identifier, product_id)
    plan, owned, choices, excluded, usage = _inputs(identifier, product_id, master)
    ready, choices = _readiness(master, compiled, plan, owned, choices, usage)
    return master, compiled, binding, signature, plan, owned, choices, excluded, usage, ready


def bindings(master, compiled, signature):
    return {'audio_signature': master['audio_signature'],
            'master_signature': master['master_audio'].get('signature'),
            'picture_signature': master.get('picture_plan', {}).get('signature'),
            'finishing_signature': (compiled.get('finishing') or {}).get('signature'),
            'master_context_signature': signature}


def _identity(segment):
    return segment['asset_id'] if segment['kind'] == 'asset' else 'reference:' + batch_plans.digest(
        [segment.get('variant_id'), segment.get('variant_sha256'),
         segment['source_start'], segment['source_end']])


def diversity(left, right, equivalent):
    """Whole-film shot count and conservative frame-weighted picture novelty.

    A matching picture anywhere in the other film counts as reuse (reordering
    cannot help). The weighted bound may overcount shared frames, never inflate
    novelty. Locked story segments participate exactly like all other footage.
    """
    from . import voiced_batches
    ids = lambda clips: [_identity(s) for s in clips]
    count = voiced_batches.difference(ids(left), ids(right), equivalent)
    def shared(a, b):
        return sum(min(s['end_frame'] - s['start_frame'], sum(t['end_frame'] - t['start_frame']
            for t in b if _identity(t) in equivalent.get(_identity(s), {_identity(s)}))) for s in a)
    denominator = min(sum(s['end_frame']-s['start_frame'] for s in left),
                      sum(s['end_frame']-s['start_frame'] for s in right))
    return count, max(0, 1 - max(shared(left, right), shared(right, left)) / denominator) if denominator else 0


def _segments(slot, allocated, owned, checks, usage_context):
    """Convert frame allocation to one authoritative sample axis, no stretching."""
    cursor, sample = slot['start_frame'], slot['start_sample']
    output = []
    for index, clip in enumerate(allocated):
        end_frame = cursor + clip['frames']
        end_sample = slot['end_sample'] if index == len(allocated)-1 else end_frame * RATE // FPS
        if end_sample <= sample or frame(end_sample) != end_frame:
            return None
        asset = owned[clip['asset_id']]
        end = clip['start'] + (end_sample-sample) / RATE
        if end > clip['start'] + clip.get('available_frames', clip['frames']) / FPS + 1e-9 or end > float(asset['actual_duration']) + 1e-9:
            return None
        verdict = checks.check_clip(slot['id'], asset, clip['start'], end, sample, end_sample, usage_context)
        if not verdict['allowed']:
            return None
        output.append({'slot_id': slot['id'], 'kind': 'asset', 'asset_id': asset['id'],
            'asset_sha256': asset['sha256'], 'pending_review': False,
            'source_start': clip['start'], 'source_end': end,
            'start_sample': sample, 'end_sample': end_sample, 'start': sample/RATE, 'end': end_sample/RATE,
            'start_frame': cursor, 'end_frame': end_frame})
        cursor, sample = end_frame, end_sample
    return output if cursor == slot['end_frame'] and sample == slot['end_sample'] else None


def generate(identifier, product_id, body, actor):
    from . import voiced_batches
    opts = voiced_batches.options(body)
    for key in ('master_signature', 'picture_signature', 'finishing_signature'):
        value = body.get(key)
        if (value is None and key != 'finishing_signature') or (value is not None and not re.fullmatch('[a-f0-9]{64}', str(value))):
            raise service.DomainError('请提供当前完整母版绑定：' + key, 422)
        opts[key] = value
    with production.LOCK:
        master, compiled, _, signature, plan, owned, choices, excluded, usage, ready = context(identifier, product_id)
        bound = bindings(master, compiled, signature)
        if any(opts[k] != bound[k] for k in ('audio_signature','master_signature','picture_signature','finishing_signature')):
            raise service.DomainError('母版、画面或声音字幕包装版本已变化，请刷新后生成', 409)
        if opts['revision'] != plan['revision']:
            raise service.DomainError('素材安排已变化，请刷新后生成', 409)
        if ready['blocked']:
            raise service.DomainError(ready['reason'], 409)
        fingerprints, visual_signature = frame_similarity.snapshot(plan, owned)
        replaceable = set(ready['replaceable_slots'])
        fixed = [copy.deepcopy(s) for s in compiled['segments'] if s.get('group_id') or s['slot_id'] not in replaceable]
        keys = sorted({key for s, group in zip(plan['slots'],choices) if s['id'] in replaceable for key in group})
        all_asset_keys = sorted(set(keys) | {s['asset_id'] for s in fixed if s['kind']=='asset'})
        equivalent = {key: {other for other in all_asset_keys if batch_plans.same_picture(owned[key],owned[other]) or
            (key in fingerprints and other in fingerprints and frame_similarity.near(fingerprints[key],fingerprints[other]))} for key in all_asset_keys}
        for s in fixed:
            equivalent.setdefault(_identity(s), {_identity(s)})
        bits = {key:1<<i for i,key in enumerate(keys)}
        blocked = {key:sum(bits[k] for k in keys if k in equivalent[key] or batch_plans.overlap(owned[key],owned[k])) for key in keys}
        forbidden = sum(bits[key] for key in keys if any(s['kind']=='asset' and
            (s['asset_id'] in equivalent[key] or batch_plans.overlap(owned[key], owned[s['asset_id']])) for s in fixed))
        total_frames = compiled['frames']; limit = math.floor(total_frames * opts['max_source_share'] + 1e-6)
        minimum = max(1, math.ceil(opts['minimum_clip_seconds']*FPS))
        rng = random.Random(opts['seed']); started=time.monotonic(); deadline=started+8
        groups, slots, rows = [], [], []
        timeline_slots = {s['id']:s for s in compiled['slots']}
        checks = picture_usage.checker(usage)
        for slot, candidates in zip(plan['slots'],choices):
            voice=timeline_slots[slot['id']]
            a,b=voice['start_sample'],voice['end_sample']; start,end=frame(a),frame(b); needed=end-start
            row={'id':slot['id'],'speaker':slot.get('speaker',''),'zh':slot.get('zh',''),'th':slot.get('th',''),
                'audio_start':a/RATE,'audio_end':b/RATE,'audio_seconds':(b-a)/RATE,
                'start_frame':start,'end_frame':end,'required_frames':needed,'candidate_count':len(candidates),
                'mode':'replaceable' if slot['id'] in replaceable else 'locked','search_limited':False,
                'capacity_upper_bound_seconds':0,'missing_seconds_lower_bound':0,'found_capacity_seconds':0,'fit_found':True}
            if slot['id'] in replaceable:
                values, found, capped=voiced_batches.clip_options(slot,candidates,owned,needed,blocked,bits,minimum,limit,min(deadline,started+3),rng)
                groups.append(values);slots.append(dict(voice,start_frame=start,end_frame=end))
                capacity=sum(math.floor(material_plan.usable_range(slot,owned[k])['duration']*FPS+1e-6) for k in candidates)
                row.update(fit_found=bool(values),search_limited=capped,capacity_upper_bound_seconds=capacity/FPS,
                           missing_seconds_lower_bound=max(0,needed-capacity)/FPS,found_capacity_seconds=found/FPS)
            rows.append(row)
        source=lambda s: owned[s['asset_id']]['source_id'] if s['kind']=='asset' else 'reference:'+master['reference']['intake_id']
        fixed_usage=Counter()
        for s in fixed:fixed_usage[source(s)]+=s['end_frame']-s['start_frame']
        variants=[];attempts=0;visits=0
        if max(fixed_usage.values(),default=0)>limit:
            excluded.append({'slot':'fixed','reason':'保留剧情/固定画面已超过来源占比限制，未自动放宽'})
        while all(groups) and max(fixed_usage.values(),default=0)<=limit and len(variants)<opts['count'] and attempts<min(6000,max(200,opts['count']*80)) and time.monotonic()<deadline:
            attempts+=1;chosen={}
            def choose(index, used, source_frames):
                nonlocal visits
                visits+=1
                if time.monotonic()>=deadline:return None
                if index==len(groups):
                    result=sorted(fixed+[s for group in chosen.values() for s in group],key=lambda s:s['start_sample'])
                    if opts['avoid_adjacent_source'] and any(source(a)==source(b) and
                        (a['slot_id'] in replaceable or b['slot_id'] in replaceable) for a,b in zip(result,result[1:])):return None
                    if any(min(diversity(result,v['segments'],equivalent))+1e-9<opts['minimum_difference'] for v in variants):return None
                    return result
                candidates=list(groups[index]);rng.shuffle(candidates)
                remaining=Counter({a['source_id']:limit-source_frames[a['source_id']] for a in owned.values()})
                for group in candidates:
                    if group['mask']&used:continue
                    allocated=voiced_batches.allocate(group,slots[index]['end_frame']-slots[index]['start_frame'],minimum,owned,remaining)
                    if not allocated:continue
                    for arranged in voiced_batches.arrangements(allocated,owned,None,None,opts['avoid_adjacent_source'],rng):
                        segments=_segments(slots[index],arranged,owned,checks,usage['context'])
                        if segments is None:continue
                        added=Counter()
                        for s in segments:added[source(s)]+=s['end_frame']-s['start_frame']
                        chosen[index]=segments
                        value=choose(index+1,used|group['blocked'],source_frames+added)
                        if value is not None:return value
                chosen.pop(index,None)
                return None
            segments=choose(0,forbidden,fixed_usage)
            if segments is None:break
            amounts=Counter()
            for s in segments:amounts[source(s)]+=s['end_frame']-s['start_frame']
            variants.append({'id':f'V{len(variants)+1:03d}','frames':total_frames,'duration':total_frames/FPS,
                'segments':segments,'clips':[dict(s,frames=s['end_frame']-s['start_frame'],timeline_start_frame=s['start_frame'],timeline_end_frame=s['end_frame'],start=s['source_start'],end=s['source_end']) for s in segments],
                'asset_ids':[_identity(s) for s in segments],'source_count':len(amounts),
                'max_source_share_actual':max(amounts.values())/total_frames})
        selected={s['asset_id'] for v in variants for s in v['segments'] if s['kind']=='asset'}
        assets={key:{field:owned[key][field] for field in voiced_batches.ASSET_FIELDS} for key in selected}
        if any(not voiced_batches.asset_unchanged(owned[key],snapshot) for key,snapshot in assets.items()):
            raise service.DomainError('采用镜头文件或审核版本发生变化',409)
        pairs=[diversity(a['segments'],b['segments'],equivalent) for i,a in enumerate(variants) for b in variants[:i]]
        record={'schema':1,'kind':KIND,'method':METHOD,'final_video':False,'production_id':identifier,'product_id':product_id,
            'name':master.get('name',''),'created':db.now(),'actor':actor,**bound,'options':opts,
            'requested_count':opts['count'],'actual_count':len(variants),'searched_count':opts['count'],
            'attempts':attempts,'visited':visits,'search_limited':len(variants)<opts['count'],
            'sample_rate':RATE,'fps':FPS,'total_samples':compiled['total_samples'],'total_frames':total_frames,
            'audio_duration':compiled['total_samples']/RATE,'timing_mode':'complete_master_samples',
            'material_revision':plan['revision'],'material_signature':batch_plans.source_signature(plan),
            'framework_digest':plan['framework_digest'],'usage_schema':1,'usage_signature':usage['signature'],
            'similarity_signature':visual_signature,'visual_fingerprinted_candidates':len(fingerprints),'candidate_count':len(keys),
            'minimum_difference_actual':min((p[0] for p in pairs),default=None),
            'minimum_frame_difference_actual':min((p[1] for p in pairs),default=None),
            'fixed_frames':sum(s['end_frame']-s['start_frame'] for s in fixed),
            'difference_scope':'两套完整成片比较：固定剧情计入镜头数及全片帧时长分母；近似画面和调序计复用，两项均须至少40%。内部组合要求不代表平台过审。',
            'capacity_note':'有限搜索未找到不代表理论无解；不缩短母版、不降低差异、不复制凑数。',
            'excluded':excluded,'rows':rows,'slots':compiled['slots'],'assets':assets,'variants':variants}
        record['id']=batch_plans.digest(record)[:32]
        # An edit during expensive file/solver work must not publish a stale plan.
        latest=context(identifier,product_id)
        if (bindings(*_binding_args(latest))!=bound or latest[-1]['blocked'] or
            not batch_plans.source_matches(record,latest[4]) or latest[8]['signature']!=record['usage_signature'] or
            frame_similarity.snapshot(latest[4],latest[5])[1]!=visual_signature or
            any(not voiced_batches.asset_unchanged(latest[5].get(k),v) for k,v in assets.items())):
            raise service.DomainError('生成期间母版或包装发生变化，请刷新后重试',409)
        service.atomic_json(voiced_batches.folder(identifier)/(record['id']+'.json'),record)
        return get(identifier,product_id,record)


def _binding_args(ctx):
    return ctx[0],ctx[1],ctx[3]


def get(identifier, product_id, record):
    from . import voiced_batches
    warnings=[];changed=[]
    if record.get('id') != batch_plans.digest({k:v for k,v in record.items() if k!='id'})[:32]:
        warnings.append('完整母版批次记录内容发生变化，请重新生成')
    try:
        master,compiled,_,signature,plan,owned,_,_,usage,ready=context(identifier,product_id)
        if bindings(master,compiled,signature)!={k:record.get(k) for k in bindings(master,compiled,signature)}:
            warnings.append('完整母版、画面或声音字幕包装已变化，请重新生成')
        if ready['blocked']:warnings.extend(ready['blocking_reasons'])
        if not batch_plans.source_matches(record,plan) or record['usage_signature']!=usage['signature']:
            warnings.append('素材安排或画面用途证据已变化')
        if frame_similarity.snapshot(plan,owned)[1]!=record['similarity_signature']:
            warnings.append('画面近似检查索引已变化')
        changed=[k for k,s in record['assets'].items() if not voiced_batches.asset_unchanged(owned.get(k),s)]
        if changed:warnings.append(f'{len(changed)} 个镜头的文件、版本或审核状态已变化')
    except service.DomainError as error:warnings.append(str(error))
    stale=bool(warnings)
    if record['actual_count']<record['requested_count']:
        warnings.append('当前条件下未找到足量完整组合；请查看逐段候选、全片40%差异和来源约束。未降低规则或复制成片。')
    warnings.append('完整母版内部批量检查片；内容、品牌和投流适配仍需成片验收。')
    return record|{'stale':stale,'render_ready':bool(record['variants']) and not stale,'pending_assets':0,
                   'changed_assets':changed,'warnings':list(dict.fromkeys(warnings))}
