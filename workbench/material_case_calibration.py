"""Fixed nearest-case diagnostic; source-group exclusion, never approval."""
import math
from collections import Counter
from .material_visual_metrics import holdout_plan

METHOD='explicit-category-source-excluded-nearest-v1'


def for_product(product_id,report,casebook,visual):
    from .material_case_features import current_evidence
    evidence=current_evidence(product_id,visual)
    if evidence['status']!='ready':return evidence
    try:
        # Group the entire batch, including deleted intermediates, before excluding any labels.
        expected={s['id']:s.get('source_id') for s in report['samples']}
        if evidence['sample_sources']!=expected:raise ValueError('Source identities changed')
        baseline={key:v.get('predicted_category') for key,v in (visual or {}).get('samples',{}).items() if v.get('state')=='checked'}
        value=compare(report['samples'],casebook['cases'],evidence['vectors'],evidence['duplicate_pairs'],baseline)
        value['sample_plan']=sample_plan(report['samples'],casebook['cases'],evidence['duplicate_pairs'],casebook['review_queue'])
        value['feature_count']=len(evidence['vectors'])
        return value
    except (ValueError,KeyError,TypeError):
        return {'status':'unavailable','reason':'案例特征或来源身份校验未通过，未生成对照；原审核保持。'}


def groups_for(samples,pairs):
    return holdout_plan(samples,pairs,[])['group_memberships']


def compare(samples,cases,vectors,pairs,baseline):
    groups=groups_for(samples,pairs);known=set(groups)
    if not set(vectors)<=known or any(c['id'] not in known for c in cases):
        raise ValueError('Case or feature outside batch')
    if len({c['id'] for c in cases})!=len(cases):raise ValueError('Duplicate case')
    dimensions={len(v) for v in vectors.values()}
    if len(dimensions)>1 or (dimensions and not min(dimensions)):raise ValueError('Feature dimensions differ')
    normalized={}
    for key,v in vectors.items():
        if not all(isinstance(x,(int,float)) and not isinstance(x,bool) and math.isfinite(x) for x in v):
            raise ValueError('Invalid feature')
        norm=math.sqrt(sum(x*x for x in v))
        if not norm or not math.isfinite(norm):raise ValueError('Invalid feature norm')
        normalized[key]=[x/norm for x in v]
    labels={c['id']:c['category_label'] for c in cases if c.get('category_label')}
    rows=[]
    for key,expected in sorted(labels.items()):
        refs=[]
        if key in normalized:
            for other,label in labels.items():
                if other in normalized and groups[other]!=groups[key]:
                    similarity=sum(x*y for x,y in zip(normalized[key],normalized[other]))
                    refs.append({'id':other,'category':label,'similarity':similarity,'group':groups[other]})
        refs.sort(key=lambda r:(-r['similarity'],r['id']))
        categories={r['category'] for r in refs};prediction=None
        reason='missing_features' if key not in normalized else 'no_competing_categories' if len(categories)<2 else 'predicted'
        if reason=='predicted':prediction=refs[0]['category']
        rows.append({'id':key,'group':groups[key],'expected':expected,'prediction':prediction,
            'correct':prediction==expected,'category_supported':expected in categories,'reason':reason,
            'reference_ids':[r['id'] for r in refs],'nearest':refs[:3],
            'baseline':baseline.get(key),'baseline_correct':baseline.get(key)==expected})
    paired=[r for r in rows if r['reason']!='missing_features' and r['baseline']]
    metrics={'labeled':len(rows),'predicted':sum(r['prediction'] is not None for r in rows),
        'correct':sum(r['correct'] for r in rows),'unsupported':sum(not r['category_supported'] for r in rows if r['reason']!='missing_features'),
        'missing_features':sum(r['reason']=='missing_features' for r in rows),
        'paired_count':len(paired),'baseline_correct':sum(r['baseline_correct'] for r in paired),
        'candidate_paired_correct':sum(r['correct'] for r in paired)}
    categories=[]
    for cat in sorted({s['category'] for s in samples}|set(labels.values())):
        subset=[r for r in rows if r['expected']==cat]
        categories.append({'category':cat,'labeled':len(subset),'groups':len({r['group'] for r in subset}),
            'correct':sum(r['correct'] for r in subset),'unsupported':sum(not r['category_supported'] for r in subset)})
    return {'method':METHOD,'status':'ready','auto_approval':False,'independent_accuracy':False,
        'group_count':len(set(groups.values())),'duplicate_pairs':len(pairs),'metrics':metrics,'categories':categories,'rows':rows,
        'limitation':'同源和近重复整组排除的已有反馈对照，不是独立盲测；相似画面不能证明动作完整、品牌一致或素材可用。'}


def sample_plan(samples,cases,pairs,queue,limit=12):
    if not 1<=limit<=100:raise ValueError('Invalid sample limit')
    groups=groups_for(samples,pairs);reviewed={c['id'] for c in cases if c.get('usability')!='uncertain'}
    seen={groups[c['id']] for c in cases}
    counts=Counter(c['category_label'] for c in cases if c.get('category_label'))
    available=[dict(q,new_source_group=groups[q['id']] not in seen,group=groups[q['id']])
               for q in queue if q['id'] not in reviewed]
    categories=sorted({q['category'] for q in available},key=lambda c:(counts[c],c))
    rank=lambda q:(not q['new_source_group'],-q['priority'],q['id'])
    choices={cat:sorted([q for q in available if q['category']==cat],key=rank) for cat in categories}
    assigned={};owners={}
    def assign(cat,visited):
        for q in choices[cat]:
            group=q['group']
            if group in visited:continue
            visited.add(group);previous=owners.get(group)
            if previous is None or assign(previous,visited):
                owners[group]=cat;assigned[cat]=q;return True
        return False
    # Matching may reassign an earlier category rather than consuming another's only source.
    for cat in categories:
        if len(assigned)==limit:break
        assign(cat,set())
    result=list(assigned.values());used={r['group'] for r in result}
    for q in sorted(available,key=rank):
        if len(result)==limit:break
        if q['group'] not in used:result.append(q);used.add(q['group'])
    return sorted(result,key=rank)
