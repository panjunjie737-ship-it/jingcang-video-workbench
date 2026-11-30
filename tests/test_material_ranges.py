import copy
from test_workbench import context,asset_fixture
from test_material_plan import setup,payload
from test_batch_plans import setup as batch_setup
from workbench import material_plan as m,batch_plans as b,db,production

def test_range_roundtrip_old_clients_and_per_slot_independence(context,monkeypatch):
    body,url,q=setup(context,monkeypatch);a=asset_fixture(context);c=context[0]
    plan=c.get(url,params=q).json();data=payload(plan)
    for s in data['slots'][:2]:s['asset_ids']=[a['id']]
    data['slots'][0]['ranges']={a['id']:{'start':.2,'end':.7,'note':'只取结果'}}
    r=c.put(url,params=q,json=data);assert r.status_code==200,r.text
    result=r.json();assert result['slots'][0]['candidates'][0]['usable_range']['duration']==.5
    assert result['slots'][1]['candidates'][0]['usable_range']['start']==0
    assert result['slots'][0]['ranges'][a['id']]['asset_sha256']==a['sha256']
    # A still-open older page omits ranges; its normal save must not erase them.
    old=payload(result);r=c.put(url,params=q,json=old);assert r.status_code==200,r.text
    assert r.json()['slots'][0]['ranges'][a['id']]['start']==.2
    data=payload(r.json());data['slots'][0]['ranges']={}
    assert c.put(url,params=q,json=data).json()['slots'][0]['ranges']=={}

def test_invalid_ranges_rejected_without_mutation(context,monkeypatch):
    body,url,q=setup(context,monkeypatch);a=asset_fixture(context);c=context[0]
    data=payload(c.get(url,params=q).json());data['slots'][0]['asset_ids']=[a['id']]
    for start,end in [(-1,.7),(.7,.7),(.7,.71),(0,999)]:
        data['slots'][0]['ranges']={a['id']:{'start':start,'end':end}}
        assert c.put(url,params=q,json=data).status_code==422
    data['slots'][0]['ranges']={'foreign':{'start':0,'end':.5}}
    assert c.put(url,params=q,json=data).status_code==422
    assert c.get(url,params=q).json()['revision']==0

def test_changed_content_invalidates_range_and_batch(context,monkeypatch):
    body,url,q=setup(context,monkeypatch);a=asset_fixture(context);c=context[0]
    data=payload(c.get(url,params=q).json());data['slots'][0].update(asset_ids=[a['id']],ranges={a['id']:{'start':.2,'end':.7}})
    r=c.put(url,params=q,json=data);assert r.status_code==200
    with db.transaction() as conn:conn.execute('UPDATE assets SET sha256=? WHERE id=?',('f'*64,a['id']))
    current=c.get(url,params=q).json();assert current['slots'][0]['candidates'][0]['range_valid'] is False
    assert c.put(url,params=q,json=payload(current)).status_code==409

def test_batch_exports_exact_ranges_and_does_not_invent_variance(context,monkeypatch):
    body,opts=batch_setup(context,monkeypatch);identifier=body['request_id'];product=body['product_id']
    before=(production.folder(identifier)/'state.json').read_bytes();plan=m.get(identifier,product);data=payload(plan)
    for s in data['slots']:s['ranges']={key:{'start':.2,'end':.7} for key in s['asset_ids']}
    m.save(identifier,product,data,context[2]);opts['revision']=2
    result=b.generate(identifier,product,opts,context[2]);assert result['actual_count']==12
    assert all(v['footage_seconds']==3 for v in result['variants'])
    assert all(c['start']==.2 and c['end']==.7 for v in result['variants'] for c in v['clips'])
    assert any('不足1秒' in w for w in result['warnings'])
    data=payload(m.get(identifier,product));data['slots'][0]['ranges']={}
    m.save(identifier,product,data,context[2]);assert b.get(identifier,product,result['id'])['stale']
    assert before==(production.folder(identifier)/'state.json').read_bytes()
