import copy
import pytest
from test_workbench import context, asset_fixture, PASSWORD
from test_production import saved
from workbench import material_plan as m, product_browser, production, service, db

def setup(context,monkeypatch):
    body=saved(monkeypatch,7)
    monkeypatch.setattr(product_browser,'association',lambda _:product_browser.materials(context[3]))
    return body,'/api/browser/production/'+body['request_id']+'/materials',{'product_id':body['product_id']}

def payload(plan):return {k:plan[k] for k in ('revision','framework_digest')}|{'slots':[{k:s[k] for k in ('id','category','asset_ids')} for s in plan['slots']]}

def test_integer_float_reference_times_share_identity():
    original={'segments':[{'start':0,'end':3}]};loaded={'segments':[{'start':0.0,'end':3.0}]}
    assert m.fingerprint(original)==m.fingerprint(loaded)

def test_no_voice_required_persistence_concurrency_and_ownership(context,monkeypatch):
    body,url,q=setup(context,monkeypatch);client=context[0]
    state=production.read(body['request_id'],body['product_id']);state.update(stage='failed',message='API余额不足');production.write(state)
    before=(production.folder(body['request_id'])/'state.json').read_bytes()
    plan=client.get(url,params=q).json();assert len(plan['slots'])==7 and not plan['audio_ready']
    data=payload(plan);response=client.put(url,params=q,json=data)
    assert response.status_code==200,response.text
    assert client.get(url,params=q).json()['revision']==1
    assert client.put(url,params=q,json=data).status_code==409
    assert client.get(url,params={'product_id':'wrong'}).status_code==409
    assert before==(production.folder(body['request_id'])/'state.json').read_bytes()
    assert client.get(url+'/export',params=q).headers['content-disposition'].startswith('attachment;')

def test_pending_is_not_approved_and_removed_file_is_not_ready(context,monkeypatch):
    body,url,q=setup(context,monkeypatch);asset=asset_fixture(context);client=context[0]
    plan=client.get(url,params=q).json();data=payload(plan);data['slots'][0]['asset_ids']=[asset['id']]
    result=client.put(url,params=q,json=data).json()
    assert result['summary']['with_candidates']==1 and result['summary']['with_eligible']==0
    assert not result['render_ready']
    with db.transaction() as c:c.execute("UPDATE assets SET status='approved' WHERE id=?",(asset['id'],))
    assert client.get(url,params=q).json()['summary']['with_eligible']==1
    service.data_path(asset['path']).unlink()
    result=client.get(url,params=q).json();assert result['summary']['with_eligible']==0
    assert client.put(url,params=q,json=payload(result)).status_code==409

def test_reject_cross_product_duplicates_quality_and_stale_script(context,monkeypatch):
    body,url,q=setup(context,monkeypatch);asset=asset_fixture(context);client=context[0]
    data=payload(client.get(url,params=q).json());data['slots'][0]['asset_ids']=['foreign']
    assert client.put(url,params=q,json=data).status_code==409
    data['slots'][0]['asset_ids']=[asset['id']]*2
    assert client.put(url,params=q,json=data).status_code==422
    data['slots'][0]['asset_ids']=[asset['id']]
    with db.transaction() as c:c.execute("UPDATE assets SET status='rejected' WHERE id=?",(asset['id'],))
    assert client.put(url,params=q,json=data).status_code==409
    saved.body['segments'][0]['script_zh']='modified by user'
    assert client.get(url,params=q).status_code==409

def test_proposal_does_not_overwrite_existing_or_save(context,monkeypatch):
    body,url,q=setup(context,monkeypatch);asset=asset_fixture(context);client=context[0]
    plan=client.get(url,params=q).json();data=payload(plan)
    for s in data['slots']:s['category']=asset['category']
    data['slots'][0]['asset_ids']=[asset['id']]
    client.put(url,params=q,json=data)
    p=m.path(body['request_id']);before=p.read_bytes()
    result=client.get(url+'/proposal',params=q).json()
    assert result['slots'][0]['asset_ids']==[asset['id']]
    assert all(not s['asset_ids'] for s in result['slots'][1:])
    assert result['picture_usage']['status']=='missing' and result['warnings']
    assert p.read_bytes()==before
    client.post('/api/users',json={'name':'viewer','password':PASSWORD,'role':'viewer'})
    client.post('/api/login',json={'name':'viewer','password':PASSWORD})
    assert client.get(url,params=q).status_code==403

def test_plan_can_be_saved_before_material_mapping(context,monkeypatch):
    body,url,q=setup(context,monkeypatch);client=context[0]
    monkeypatch.setattr(product_browser,'association',lambda _:None)
    plan=client.get(url,params=q).json();assert plan['material'] is None
    assert client.put(url,params=q,json=payload(plan)).status_code==200
    assert client.get(url+'/proposal',params=q).status_code==409
    monkeypatch.setattr(product_browser,'association',lambda _:product_browser.materials(context[3]))
    # Category assignments must be revised to the actual product vocabulary.
    data=payload(client.get(url,params=q).json())
    for s in data['slots']:s['category']=''
    assert client.put(url,params=q,json=data).status_code==200
