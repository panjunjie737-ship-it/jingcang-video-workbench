import copy
from test_workbench import context,asset_fixture
from test_material_plan import setup,payload
from workbench import material_quality as q,material_plan as m,production,service,db

def selected(context,monkeypatch):
    body,url,params=setup(context,monkeypatch);a=asset_fixture(context);c=context[0]
    p=payload(c.get(url,params=params).json())
    for s in p['slots'][:2]:s['asset_ids']=[a['id']]
    result=c.put(url,params=params,json=p);assert result.status_code==200
    return body,url,params,a,result.json()

def test_snapshot_dedup_range_and_staleness(context,monkeypatch):
    body,url,params,a,plan=selected(context,monkeypatch)
    entries,signature=q.snapshot(plan);assert len(entries)==1
    assert next(iter(entries.values()))['slots']==['S001','S002']
    report={'signature':signature,'entries':entries}
    root=q.directory(body['request_id']);service.atomic_json(root/'report.json',report)
    assert not context[0].get(url+'/quality',params=params).json()['report']['stale']
    p=payload(plan);p['slots'][0]['ranges']={a['id']:{'start':.2,'end':.7}}
    result=context[0].put(url,params=params,json=p);assert result.status_code==200
    assert len(q.snapshot(result.json())[0])==2
    assert context[0].get(url+'/quality',params=params).json()['report']['stale']
    with db.transaction() as conn:conn.execute('UPDATE assets SET sha256=? WHERE id=?',('f'*64,a['id']))
    assert context[0].get(url+'/quality',params=params).json()['report']['stale']

def test_start_scoped_no_review_or_plan_mutation_and_revision_guard(context,monkeypatch):
    body,url,params,a,plan=selected(context,monkeypatch);identifier=body['request_id']
    before=m.path(identifier).read_bytes();state=(production.folder(identifier)/'state.json').read_bytes()
    monkeypatch.setattr(q.threading.Thread,'start',lambda self:None)
    assert context[0].post(url+'/quality',params=params,json={'revision':0}).status_code==409
    result=context[0].post(url+'/quality',params=params,json={'revision':plan['revision']});assert result.status_code==200,result.text
    task=result.json();assert task['status']=='running' and task['total']==4
    duplicate=context[0].post(url+'/quality',params=params,json={'revision':plan['revision']}).json()
    assert duplicate['run_id']==task['run_id']
    assert before==m.path(identifier).read_bytes() and state==(production.folder(identifier)/'state.json').read_bytes()
    assert db.rows('SELECT status FROM assets WHERE id=?',(a['id'],))[0]['status']==a['status']
    assert 'path' not in str(task)
    q.recover();assert q.status(identifier,body['product_id'])['status']=='failed'

def test_frames_authorized_and_export(context,monkeypatch):
    body,url,params,a,plan=selected(context,monkeypatch);run='a'*32;name='b'*32+'-0.jpg'
    p=q.directory(body['request_id'])/run/name;p.parent.mkdir(parents=True);p.write_bytes(b'image')
    r=context[0].get(url+'/quality/frames/'+run+'/'+name,params=params);assert r.status_code==200
    assert context[0].get(url+'/quality/frames/'+run+'/'+name,params={'product_id':'foreign'}).status_code in (404,409)
    assert context[0].get(url+'/quality/frames/bad/'+name,params=params).status_code==422
    export=context[0].get(url+'/quality/export',params=params);assert export.status_code==200 and export.headers['content-disposition']

def test_no_text_and_failure_never_pass():
    report={'entries':{'a':{'start':0,'end':.5,'frames':[{'lines':[]},{'lines':[],'error':'failed'}]},
                       'b':{'start':0,'end':2,'frames':[{'lines':[{'subtitle_zone':True}]}]}}}
    assert q.summary(report)=={'ranges':2,'frames':3,'with_text':1,'subtitle_suspects':1,'failed_ranges':1,'short_ranges':1,'brand_review_ranges':0}

def test_brand_requirement_flag_even_when_ocr_finds_nothing(context,monkeypatch):
    body,url,params,a,plan=selected(context,monkeypatch)
    plan['slots'][0]['requirement']='核对品牌瓶身和包装'
    entries,sig=q.snapshot(plan)
    assert next(iter(entries.values()))['brand_review_slots']==['S001']
    plan['slots'][0]['requirement']='清洗地板'
    assert q.snapshot(plan)[1]!=sig
