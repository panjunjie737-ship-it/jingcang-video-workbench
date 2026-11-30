"""Product review evidence, not model training labels inferred from rejection notes."""
from collections import Counter

METHOD='product-human-cases-v1'


def build(report,labels,visual=None):
    if report['run_id']!=labels['run_id']:
        raise ValueError('Review batch mismatch')
    samples=report['samples'];ids=[s['id'] for s in samples]
    if len(ids)!=len(set(ids)):raise ValueError('Duplicate sample identity')
    known=set(ids)
    if not set(labels.get('items',{}))<=known:raise ValueError('Review outside batch')
    current=visual if visual and not visual.get('stale',True) else {}
    evidence=current.get('samples',{})
    cases=[];queue=[];quality=Counter();category_rows=[]
    for s in samples:
        key=s['id']
        if key in labels.get('deleted',{}):continue
        human=labels.get('items',{}).get(key);v=evidence.get(key,{})
        checked=v.get('state')=='checked'
        short=s['end']-s['start']<1.5
        cuts=bool(v.get('cut_suspects')) and checked
        technical=s.get('quality') not in {'ok','duration_exception'}
        dark=checked and any(f.get('brightness',255)<12 or f.get('contrast',255)<8 for f in v.get('frames',[]))
        variation=checked and len(set(v.get('frame_categories',[])))>1
        quality['short_clips']+=short
        quality['cut_suspects']+=cuts
        quality['technical_exceptions']+=technical
        quality['dark_suspects']+=dark
        quality['checked']+=checked
        if human:
            decision=human['decision'];category=human.get('category')
            if decision not in {'usable','unusable','uncertain'}:raise ValueError('Invalid human decision')
            # Rejection of the old category is not confirmation of that category.
            explicit=bool(category) and (decision=='usable' or decision=='unusable' and category!=s['category'])
            history=[x for x in labels.get('history',[]) if x.get('sample_id')==key]
            previous=history[-1].get('previous') if history else None
            case={'id':key,'source_id':s.get('source_id'),'source_group':s.get('source_group'),
                'original_category':s['category'],'recorded_category':category,
                'category_label':category if explicit else None,
                'category_basis':'approved' if explicit and decision=='usable' else 'explicit_correction' if explicit else 'unconfirmed',
                'usability':decision,'note':human.get('note',''),
                'review_mode':human.get('review_mode','unknown'),'recorded_actions':len(history),
                'previous_decision':previous.get('decision') if previous else None,
                'accepted_short':short and decision=='usable',
                'visual_state':'current' if checked else 'unavailable',
                'clip_sha256':v.get('sha256') if checked else None}
            cases.append(case)
            if explicit and checked and v.get('predicted_category'):
                category_rows.append({'id':key,'expected':category,'predicted':v['predicted_category'],
                    'correct':category==v['predicted_category'],'basis':case['category_basis']})
        # Human decisions are retained. Queue only unlabeled/uncertain clips.
        if not human or human['decision']=='uncertain':
            reasons=[];score=0
            for condition,label,weight in [(technical,'技术异常待核查',100),(v.get('state')=='failed','画面核验未完成',90),
                (cuts,'片内跳变待复核',60),(dark,'过暗或画面信息不足',50),(variation,'抽帧内容变化待复核',40),
                (short,'短片动作完整性待复核',10),(bool(human),'人工标记待核查',80)]:
                if condition:reasons.append(label);score+=weight
            if not checked:reasons.append('缺少当前视觉证据');score+=20
            queue.append({'id':key,'category':human.get('category') if human else s['category'],
                'source_id':s.get('source_id'),'source_group':s.get('source_group'),
                'reasons':reasons or ['常规抽检'],'priority':score})
    counts=Counter(c['usability'] for c in cases)
    categories=sorted({s['category'] for s in samples}|{c['category_label'] for c in cases if c['category_label']})
    per_category=[{'category':cat,'confirmed':sum(c['category_label']==cat for c in cases),
                   'usable':sum(c['category_label']==cat and c['usability']=='usable' for c in cases),
                   'sources':len({c['source_id'] for c in cases if c['category_label']==cat and c['source_id']})} for cat in categories]
    return {'method':METHOD,'run_id':report['run_id'],'revision':labels['revision'],
        'visual_run_id':current.get('run_id'),
        'auto_approval':False,'cases':cases,'summary':{'reviewed':len(cases),'usable':counts['usable'],
          'unusable':counts['unusable'],'uncertain':counts['uncertain'],
          'category_confirmed':sum(c['category_label'] is not None for c in cases),
          'category_unconfirmed':sum(c['usability']=='unusable' and c['category_label'] is None for c in cases),
          'accepted_short':sum(c['accepted_short'] for c in cases)},
        'categories':per_category,'quality':dict(quality),
        'review_queue':sorted(queue,key=lambda q:(-q['priority'],q['id'])),
        'classification_check':{'evaluated':len(category_rows),'correct':sum(r['correct'] for r in category_rows),
            'rows':category_rows,'independent_accuracy':False},
        'limitation':'案例与回测来自已有辅助审核；拒绝不代表分类已确认，切口提示不代表错切，不自动放行。'}
