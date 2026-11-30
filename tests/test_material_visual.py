import copy
import json
from types import SimpleNamespace
import pytest
from test_workbench import context, asset_fixture
from test_material_evaluation import sample
from workbench import material_visual as visual, material_evaluation as evaluation, db, service
from workbench.material_visual_metrics import assess, group_sources, metrics, annotate_variation


def test_validation_excludes_whole_source_and_near_duplicate_group():
    samples=[{'id':str(i),'source_id':str(i//2)} for i in range(8)]
    groups=group_sources(samples,[('1','2')])
    assert groups['0']==groups['3'] and groups['4']!=groups['0']
    vectors={str(i):[1.,0.] for i in range(8)}
    labels={str(i):{'decision':'usable'} for i in range(8)}
    result=assess('0',vectors,labels,groups)
    assert all(groups[x['id']]!=groups['0'] for x in result['references'])
    assert result['decision']=='uncertain' # only two independent groups remain


def test_no_labels_unknown_or_failed_images_never_pass():
    assert assess('x',{'x':[1,0]}, {}, {'x':'a'})['decision']=='uncertain'
    assert assess('x',{}, {'x':{'decision':'usable'}}, {'x':'a'})['decision']=='uncertain'
    assert metrics([])['accuracy'] is None


def test_precision_counts_false_pass_and_abstention():
    result=metrics([('usable','usable'),('unusable','usable'),('unusable','unusable'),('usable','uncertain')])
    assert result['precision']==.5 and result['false_pass']==1
    assert result['coverage']==.75 and result['accuracy']==2/3
    assert result['precision_lower_95']<.5


def test_semantic_variation_is_not_reported_as_a_located_cut():
    report={'samples':{'x':{'frame_categories':['包装','包装','人物'],'risks':[],'cut_suspects':[]}},'split_cases':[{'id':'x','flagged':False}]}
    annotate_variation(report)
    assert report['samples']['x']['semantic_variation']
    assert report['split_cases'][0]['semantic_flagged'] and not report['split_cases'][0]['flagged']
    annotate_variation(report)
    assert len(report['samples']['x']['risks'])==1


def test_visual_read_staleness_and_frame_path_isolation(context,sample):
    base,r=sample; h=evaluation.labels(context[3],r['run_id'])
    root=base/'visual';root.mkdir()
    cfg=service.product(context[3])['config']
    report={'signature':visual.signature(r,h,cfg),'samples':{'s1':{'risks':['分类需核查']}},'metrics':{},'run_id':'a'*32}
    service.atomic_json(root/'report.json',report)
    assert not visual.status(context[3])['report']['stale']
    h['revision']=1;service.atomic_json(base/'labels.json',h)
    assert visual.status(context[3])['report']['stale']
    with pytest.raises(service.DomainError):visual.frame(context[3],'a'*32,'../../secret')
    with pytest.raises(service.DomainError):visual.frame(context[3],'../x','s1-0.jpg')


def test_start_api_preserves_labels_and_assets_conflicts_and_viewer(context,sample,monkeypatch):
    client,_,actor,product=context[:4];asset_fixture(context)
    before=db.rows('SELECT * FROM assets');base,r=sample
    monkeypatch.setattr(visual,'launch',lambda *args:None)
    body={'run_id':'pilot1','revision':0,'sample_ids':[]}
    url=f'/api/products/{product}/evaluation/visual'
    assert client.post(url,json=body|{'revision':5}).status_code==409
    response=client.post(url,json=body);assert response.status_code==200
    assert response.json()['status']=='running'
    assert client.post(url,json=body).status_code==200
    assert not (base/'labels.json').exists() and db.rows('SELECT * FROM assets')==before
    with db.transaction() as conn:conn.execute("UPDATE users SET role='viewer' WHERE id=?",(actor,))
    assert client.post(url,json=body).status_code==403


def test_worker_failure_exposes_no_raw_exception_or_success(context,sample,monkeypatch):
    base,_=sample;root=base/'visual';run=root/('a'*32);run.mkdir(parents=True)
    service.atomic_json(root/'status.json',{'run_id':run.name,'status':'running'})
    monkeypatch.setattr(visual.subprocess,'run',lambda *a,**k:(_ for _ in ()).throw(RuntimeError('secret')))
    visual.run_worker(run)
    result=json.loads((root/'status.json').read_text(encoding='utf-8'))
    assert result['status']=='failed' and 'secret' not in json.dumps(result)


def test_unchanged_completed_visual_reuses_evidence_not_another_job(context,sample,monkeypatch):
    base,r=sample; product=context[3];root=base/'visual';root.mkdir()
    h=evaluation.labels(product,r['run_id']);cfg=service.product(product)['config']
    value={'signature':visual.signature(r,h,cfg),'media_stamp':visual.media_stamp(product,r),
           'method':visual.METHOD,'checked':len(r['samples']),'failed':0,'model_sha256':'verified-model',
           'run_id':'a'*32,'samples':{x['id']:{'state':'checked'} for x in r['samples']}}
    service.atomic_json(root/'report.json',value)
    service.atomic_json(root/'status.json',{'status':'ready','run_id':'a'*32})
    monkeypatch.setattr(visual,'current_model_hash',lambda:'verified-model',raising=False)
    launched=[];monkeypatch.setattr(visual,'launch',lambda run:launched.append(run))
    result=visual.start(product,SimpleNamespace(run_id=r['run_id'],revision=0),context[2])
    assert result.get('reused') is True and not launched
    assert result['report']['run_id']=='a'*32
    monkeypatch.setattr(visual,'current_model_hash',lambda:'changed-model')
    visual.start(product,SimpleNamespace(run_id=r['run_id'],revision=0),context[2])
    assert len(launched)==1


def test_experiment_is_readonly_and_stale_after_basis_changes(context,sample):
    base,r=sample;root=base/'visual';root.mkdir();product=context[3]
    h=evaluation.labels(product,r['run_id']);cfg=service.product(product)['config']
    service.atomic_json(root/'report.json',{'signature':visual.signature(r,h,cfg),'run_id':'a'*32})
    service.atomic_json(root/'experiment.json',{'schema':1,'source_run':'a'*32,'labels_revision':0,'auto_approval':False,'samples':{}})
    assert not visual.status(product)['experiment']['stale']
    h['revision']=1;service.atomic_json(base/'labels.json',h)
    assert visual.status(product)['experiment']['stale']


@pytest.mark.parametrize('cause',['failed','incomplete','media','labels'])
def test_cache_does_not_reuse_failed_partial_or_changed_basis(context,sample,monkeypatch,cause):
    base,r=sample;product=context[3];root=base/'visual';root.mkdir()
    h=evaluation.labels(product,r['run_id']);cfg=service.product(product)['config']
    result={'signature':visual.signature(r,h,cfg),'media_stamp':visual.media_stamp(product,r),
            'method':visual.METHOD,'checked':len(r['samples']),'failed':0,'model_sha256':'m',
            'run_id':'a'*32,'samples':{s['id']:{'state':'checked'} for s in r['samples']}}
    if cause=='failed':result['failed']=1
    if cause=='incomplete':result['samples']={}
    if cause=='media':result['media_stamp']='old'
    if cause=='labels':result['signature']='old'
    service.atomic_json(root/'report.json',result);service.atomic_json(root/'status.json',{'status':'ready'})
    monkeypatch.setattr(visual,'current_model_hash',lambda:'m')
    calls=[];monkeypatch.setattr(visual,'launch',lambda run:calls.append(run))
    visual.start(product,SimpleNamespace(run_id=r['run_id'],revision=0),context[2])
    assert len(calls)==1
