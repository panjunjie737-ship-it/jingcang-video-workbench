"""Fixed, conservative visual reference rule and grouped evaluation; no writes."""
import math

METHOD = 'clip-five-frames-source-excluded-v1'
POLICY = {'minimum_similarity': .80, 'minimum_margin': .03, 'independent_neighbors': 3,
          'internal_cut_hsv': 31., 'frames': 5, 'temporal_detector': 'pyscenedetect-adaptive-default-v1'}


def annotate_variation(report):
    for item in report['samples'].values():
        item['semantic_variation']=len(set(item.get('frame_categories',[])))>1
        reason='抽查帧分类不一致，检查是否混入其他内容（不是已定位切口）'
        if item['semantic_variation'] and reason not in item['risks']:item['risks'].append(reason)
    for row in report['split_cases']:
        row['semantic_flagged']=report['samples'][row['id']]['semantic_variation']


def group_sources(samples, duplicate_pairs):
    parents={s['id']:s['id'] for s in samples}
    def find(x):
        while parents[x]!=x:
            parents[x]=parents[parents[x]];x=parents[x]
        return x
    def join(a,b):parents[find(b)]=find(a)
    sources={}
    for s in samples:
        source=s.get('source_id') or s.get('source_group') or s['id']
        if source in sources:join(s['id'],sources[source])
        else:sources[source]=s['id']
    for a,b in duplicate_pairs:join(a,b)
    return {key:find(key) for key in parents}


def cosine(a,b):
    norm=math.sqrt(sum(x*x for x in a)*sum(x*x for x in b))
    return sum(x*y for x,y in zip(a,b))/norm if norm else 0.


def holdout_plan(samples, duplicate_pairs, exposed_ids):
    """Exclude entire previously inspected source/near-duplicate clusters.

    This selects evidence, not labels or an approval decision. Missing provenance
    fails closed rather than treating an unidentified video as an independent one.
    """
    ids=[]
    for sample in samples:
        key=sample.get('id');source=sample.get('source_id')
        if not isinstance(key,str) or not key or not isinstance(source,str) or not source:
            raise ValueError('holdout requires sample and source identities')
        ids.append(key)
    known=set(ids)
    if len(known)!=len(ids):raise ValueError('duplicate sample identity')
    exposed=set(exposed_ids)
    if not exposed<=known:raise ValueError('exposure identity outside this batch')
    for pair in duplicate_pairs:
        if not isinstance(pair,(tuple,list)) or len(pair)!=2 or any(k not in known for k in pair):
            raise ValueError('invalid duplicate link')
    groups=group_sources(samples,duplicate_pairs)
    blocked={groups[k] for k in exposed}
    eligible=sorted(k for k in known if groups[k] not in blocked)
    return {'group_memberships':groups,'exposed_ids':sorted(exposed),
            'excluded_ids':sorted(known-set(eligible)),'eligible_ids':eligible,
            'eligible_groups':len({groups[k] for k in eligible}),'auto_approval':False}


def assess(key,vectors,labels,groups):
    # One vote per independent source cluster, excluding the entire target cluster.
    neighbors={}
    if key not in vectors:return {'decision':'uncertain','references':[], 'margin':None}
    for other,h in labels.items():
        if other not in vectors or h.get('decision') not in {'usable','unusable'} or groups[other]==groups[key]:continue
        score=cosine(vectors[key],vectors[other]);group=groups[other]
        if group not in neighbors or score>neighbors[group]['similarity']:
            neighbors[group]={'id':other,'similarity':score,'decision':h['decision']}
    ranked=sorted(neighbors.values(),key=lambda x:(-x['similarity'],x['id']))
    refs=ranked[:POLICY['independent_neighbors']];decision='uncertain';margin=None
    if len(refs)==3 and len({x['decision'] for x in refs})==1 and refs[-1]['similarity']>=POLICY['minimum_similarity']:
        opposite=max((x['similarity'] for x in ranked if x['decision']!=refs[0]['decision']),default=None)
        # Both classes must be represented, otherwise no defensible separation.
        if opposite is not None:
            margin=refs[-1]['similarity']-opposite
            if margin>=POLICY['minimum_margin']:decision=refs[0]['decision']
    return {'decision':decision,'references':refs,'margin':margin}


def metrics(rows):
    valid=[(a,b) for a,b in rows if a in {'usable','unusable'}]
    decided=[(a,b) for a,b in valid if b in {'usable','unusable'}]
    tp=sum(a==b=='usable' for a,b in decided);fp=sum(a=='unusable' and b=='usable' for a,b in decided)
    tn=sum(a==b=='unusable' for a,b in decided);fn=sum(a=='usable' and b=='unusable' for a,b in decided)
    n=tp+fp;p=tp/n if n else None;z=1.96
    lower=(p+z*z/(2*n)-z*math.sqrt(p*(1-p)/n+z*z/(4*n*n)))/(1+z*z/n) if n else None
    return {'labeled':len(valid),'decided':len(decided),'abstained':len(valid)-len(decided),
            'coverage':len(decided)/len(valid) if valid else None,
            'accuracy':(tp+tn)/len(decided) if decided else None,'precision':p,
            'precision_lower_95':lower,'true_pass':tp,'false_pass':fp,'true_reject':tn,'false_reject':fn}
