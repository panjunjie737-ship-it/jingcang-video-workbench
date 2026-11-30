import math,json
import pytest
from test_workbench import context
from test_batch_plans import setup
from workbench import batch_render as r,batch_plans as b,material_plan as m,production,service

def generated(context,monkeypatch):
    body,options=setup(context,monkeypatch)
    batch=b.generate(body['request_id'],body['product_id'],options,context[2])
    return body,batch

def test_frame_quantization_no_lengthening_and_no_private_status(context,monkeypatch):
    body,batch=generated(context,monkeypatch);plan,owned,*_=b.inspect(body['request_id'],body['product_id'])
    clips,variants=r.prepare(batch,owned)
    assert all(v['frames']==sum(s['frames'] for s in v['timeline']) for v in variants)
    for v in variants:
        assert all(s['frames']/30<=s['selected_end']-s['source_start']+.000001 for s in v['timeline'])
        assert v['timeline'][-1]['timeline_end_frame']==v['frames']
    assert len(clips)<=24 and all(len(k)==64 for k in clips)

def test_start_duplicate_cancel_and_recovery_no_production_change(context,monkeypatch):
    body,batch=generated(context,monkeypatch);args=(body['request_id'],body['product_id'],batch['id'])
    original=(production.folder(args[0])/'state.json').read_bytes();plan=m.path(args[0]).read_bytes()
    monkeypatch.setattr(r.threading.Thread,'start',lambda self:None)
    started=r.start(*args);assert started['status']=='running' and not started['final_video']
    assert r.start(*args)['run_id']==started['run_id']
    assert 'path' not in str(started)
    assert r.cancel(*args)['status']=='cancelling'
    assert r.load(r.folder(args[0],args[2])/'cancel.json')['run_id']==started['run_id']
    r.recover();assert r.get(*args)['status']=='failed'
    assert original==(production.folder(args[0])/'state.json').read_bytes() and plan==m.path(args[0]).read_bytes()

def test_stale_and_foreign_batch_blocked_and_artifacts_allowlisted(context,monkeypatch):
    body,batch=generated(context,monkeypatch);args=(body['request_id'],body['product_id'],batch['id']);root=r.folder(args[0],args[2])
    with pytest.raises(service.DomainError):r.artifact(*args,'../../state.json')
    root.mkdir(parents=True);service.atomic_json(root/'status.json',{'status':'ready','outputs':[{'name':'V001-picture-check.mp4'}]})
    (root/'V001-picture-check.mp4').write_bytes(b'fixture')
    assert r.artifact(*args,'V001-picture-check.mp4').is_file()
    assert r.get(*args)['status']=='failed'  # Missing bundle is recoverable, not permanently ready.
    with pytest.raises(service.DomainError):r.get(args[0],'foreign',args[2])
    plan=m.get(args[0],args[1]);plan['revision']+=1;plan['slots'][0]['asset_ids']=plan['slots'][0]['asset_ids'][1:];service.atomic_json(m.path(args[0]),plan)
    assert r.get(*args)['stale']
    with pytest.raises(service.DomainError,match='过期'):r.start(*args)

def test_minimum_duration_filters_without_erasing_saved_candidates(context,monkeypatch):
    body,options=setup(context,monkeypatch);identifier=body['request_id'];product=body['product_id'];plan=m.get(identifier,product)
    data={k:plan[k] for k in ('revision','framework_digest')};data['slots']=[{k:s[k] for k in ('id','category','asset_ids','ranges')} for s in plan['slots']]
    for s in data['slots']:s['ranges']={s['asset_ids'][0]:{'start':0,'end':.3}}
    m.save(identifier,product,data,context[2]);before=m.path(identifier).read_bytes();options.update(revision=2,minimum_clip_seconds=.5)
    batch=b.generate(identifier,product,options,context[2]);assert len(batch['excluded'])==6 and batch['actual_count']>0
    assert all(c['duration']>=.5 for v in batch['variants'] for c in v['clips'])
    assert m.path(identifier).read_bytes()==before
    options['minimum_clip_seconds']=30
    with pytest.raises(service.DomainError,match='最短镜头'):b.generate(identifier,product,options,context[2])

def test_render_endpoints_permissions(context,monkeypatch):
    body,batch=generated(context,monkeypatch);url=f"/api/browser/production/{body['request_id']}/batches/{batch['id']}/render";params={'product_id':body['product_id']}
    c=context[0];assert c.get(url,params=params).json()['status']=='not_started'
    assert c.get(url+'/files/missing.mp4',params=params).status_code==404
    assert c.post(url,params={'product_id':'foreign'}).status_code==409
