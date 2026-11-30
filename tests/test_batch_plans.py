import copy,json
import pytest
from test_workbench import context,asset_fixture,PASSWORD
from test_production import saved
from workbench import batch_plans as b,material_plan as m,production,product_browser,db,service

def setup(context,monkeypatch,options=4):
    # These legacy allocator fixtures use synthetic media/identities and do not
    # test visual-purpose evidence. Real manifests are tested independently in
    # test_picture_usage_integration.py; never add a production bypass for them.
    from workbench import picture_usage
    def usage_fixture(state,material,base=None):
        rows=db.rows('SELECT id,sha256 FROM assets WHERE product_id=?',(material['id'],)) if material else []
        signature=b.digest(rows)
        return {'status':'ready','signature':signature,'reason':'synthetic allocator fixture',
                'record':{'fixture':'allocator','signature':signature,'slots':[]},'context':{}}
    monkeypatch.setattr(m,'usage_snapshot',usage_fixture)
    class AllocatorEvidence:
        def check_pool(self,*args):
            return {'allowed':True,'code':'compatible','reason':'synthetic allocator fixture'}
        def check_clip(self,*args):
            return {'allowed':True,'code':'compatible','reason':'synthetic allocator fixture'}
    monkeypatch.setattr(picture_usage,'checker',lambda snapshot:AllocatorEvidence())
    body=saved(monkeypatch,6);monkeypatch.setattr(product_browser,'association',lambda _:product_browser.materials(context[3]))
    original=asset_fixture(context);slots=[]
    with db.transaction() as c:
        for j in range(options):
            c.execute('INSERT INTO sources VALUES(?,?,?,?,?,?)',(f'source{j}',original['path'],'fixture',f'source{j}',10,db.now()))
        for i in range(6):
            ids=[]
            for j in range(options):
                a=dict(original);a.update(id=f'clip{i}-{j}',source_id=f'source{j}',sha256=f'content{i}-{j}',start=i*4,end=i*4+3)
                c.execute('INSERT INTO assets ('+','.join('"'+k+'"' for k in a)+') VALUES('+','.join('?' for _ in a)+')',list(a.values()));ids.append(a['id'])
            slots.append({'id':f'S{i+1:03d}','category':original['category'],'asset_ids':ids})
    plan=m.get(body['request_id'],body['product_id']);m.save(body['request_id'],body['product_id'],{'revision':0,'framework_digest':plan['framework_digest'],'slots':slots},context[2])
    return body,{'revision':1,'count':12,'seed':7,'minimum_difference':.4,'max_source_share':.4,'avoid_adjacent_source':True}

def test_generation_constraints_persistence_and_no_audio_side_effects(context,monkeypatch):
    body,options=setup(context,monkeypatch);identifier=body['request_id'];product=body['product_id'];before=(production.folder(identifier)/'state.json').read_bytes()
    result=b.generate(identifier,product,options,context[2])
    assert result['actual_count']==12 and not result['render_ready'] and not result['stale']
    assert result['minimum_difference_actual']>=.4 and result['pending_assets']>0
    for v in result['variants']:
        source=[result['assets'][k]['source_id'] for k in v['asset_ids']]
        assert all(x!=y for x,y in zip(source,source[1:]))
        assert max(source.count(s) for s in source)<=2
        assert len(set(v['asset_ids']))==6
    assert b.generate(identifier,product,options,context[2])['id']==result['id']
    assert len(b.listing(identifier,product)['items'])==1
    assert before==(production.folder(identifier)/'state.json').read_bytes()
    with db.transaction() as c:c.execute("UPDATE assets SET status='rejected',revision=revision+1 WHERE id=?",(result['variants'][0]['asset_ids'][0],))
    assert b.get(identifier,product,result['id'])['stale']

def test_shuffle_same_content_and_source_overlap_not_counted():
    assets=[{'sha256':'a','source_id':'s','start':0,'end':3},{'sha256':'b','source_id':'s','start':.2,'end':3.2},{'sha256':'c','source_id':'s','start':5,'end':8}]
    assert b.same_picture(assets[0],assets[1]) and not b.same_picture(assets[0],assets[2])
    equivalent={'a':{'a','b'},'b':{'a','b'},'c':{'c'}}
    assert b.matching_count(['a','c'],['c','b'],equivalent)==2
    assert b.overlap(assets[0],assets[1])

def test_shortage_never_duplicates_and_missing_candidate_blocks(context,monkeypatch):
    body,options=setup(context,monkeypatch,options=1);options.update(max_source_share=1,avoid_adjacent_source=False)
    result=b.generate(body['request_id'],body['product_id'],options,context[2])
    assert result['actual_count']==1 and result['search_limited'] and len(result['variants'])==1
    plan=m.get(body['request_id'],body['product_id']);data={'revision':plan['revision'],'framework_digest':plan['framework_digest'],'slots':[{k:s[k] for k in ('id','category','asset_ids')} for s in plan['slots']]};data['slots'][0]['asset_ids']=[]
    m.save(body['request_id'],body['product_id'],data,context[2])
    assert b.get(body['request_id'],body['product_id'],result['id'])['stale']
    options['revision']=2
    with pytest.raises(service.DomainError,match='缺少'):b.generate(body['request_id'],body['product_id'],options,context[2])

def test_api_permissions_limits_and_stale_versions(context,monkeypatch):
    body,options=setup(context,monkeypatch);client=context[0];url='/api/browser/production/'+body['request_id']+'/batches';q={'product_id':body['product_id']}
    assert client.post(url,params=q,json={**options,'count':101}).status_code==422
    assert client.post(url,params=q,json={**options,'minimum_difference':.2}).status_code==422
    assert client.post(url,params=q,json={**options,'revision':0}).status_code==409
    assert client.post(url,params={'product_id':'wrong'},json=options).status_code==409
    r=client.post(url,params=q,json=options);assert r.status_code==200,r.text
    bid=r.json()['id'];assert client.get(url+'/'+bid+'/export',params=q).status_code==200
    assert client.get(url+'/'+bid,params={'product_id':'wrong'}).status_code==409
    saved.body['segments'][0]['script_zh']='new script'
    assert client.get(url+'/'+bid,params=q).json()['stale']
    client.post('/api/users',json={'name':'viewer','password':PASSWORD,'role':'viewer'});client.post('/api/login',json={'name':'viewer','password':PASSWORD})
    assert client.get(url,params=q).status_code==403

def test_frame_observations_bound_to_exact_candidate_context(context,monkeypatch):
    body,options=setup(context,monkeypatch);identifier=body['request_id'];product=body['product_id']
    plan=m.save_observations(identifier,product,1,[{'slot_id':'S001','note':'代表帧没有展示要求的动作。'}],context[2]);assert plan['slots'][0]['observation']
    result=b.generate(identifier,product,options,context[2]);assert any('代表帧' in w for w in result['warnings'])
    data={'revision':plan['revision'],'framework_digest':plan['framework_digest'],'slots':[{k:s[k] for k in ('id','category','asset_ids')} for s in plan['slots']]};data['slots'][0]['asset_ids']=data['slots'][0]['asset_ids'][1:]
    changed=m.save(identifier,product,data,context[2]);assert changed['slots'][0]['observation'] is None
    assert b.get(identifier,product,result['id'])['stale']
    with pytest.raises(service.DomainError):m.save_observations(identifier,product,1,[{'slot_id':'S001','note':'stale'}],context[2])

def test_noop_material_save_keeps_revision_and_batch_usable(context,monkeypatch):
    body,options=setup(context,monkeypatch);args=(body['request_id'],body['product_id'])
    result=b.generate(*args,options,context[2]);plan=m.get(*args);original=m.path(args[0]).read_bytes()
    request={'revision':plan['revision'],'framework_digest':plan['framework_digest'],
        'slots':[{k:s[k] for k in ('id','category','asset_ids','ranges')} for s in plan['slots']]}
    saved=m.save(*args,request,context[2])
    assert saved['revision']==plan['revision'] and m.path(args[0]).read_bytes()==original
    assert not b.get(*args,result['id'])['stale']
    # Older clients omit ranges. This also preserves the effective plan.
    for slot in request['slots']:slot.pop('ranges')
    assert m.save(*args,request,context[2])['revision']==plan['revision']

def test_legacy_revision_only_changes_revalidated_but_real_changes_stale(context,monkeypatch):
    body,options=setup(context,monkeypatch);args=(body['request_id'],body['product_id']);record=b.generate(*args,options,context[2])
    batchfile=b.folder(args[0])/(record['id']+'.json');original=batchfile.read_bytes()
    raw=json.loads(m.path(args[0]).read_text(encoding='utf-8'));raw['revision']+=4;service.atomic_json(m.path(args[0]),raw)
    r=b.get(*args,record['id']);assert not r['stale'] and r['unchanged_material_resave'] and r['current_material_revision']==5
    assert batchfile.read_bytes()==original
    raw['slots'][0]['asset_ids']=raw['slots'][0]['asset_ids'][1:];service.atomic_json(m.path(args[0]),raw)
    assert b.get(*args,record['id'])['stale']

def test_revalidated_batch_still_checks_asset_review_and_clip_range(context,monkeypatch):
    body,options=setup(context,monkeypatch);args=(body['request_id'],body['product_id']);record=b.generate(*args,options,context[2])
    raw=json.loads(m.path(args[0]).read_text(encoding='utf-8'));raw['revision']+=4;service.atomic_json(m.path(args[0]),raw)
    key=record['variants'][0]['asset_ids'][0]
    with db.transaction() as c:c.execute("UPDATE assets SET status='rejected',revision=revision+1 WHERE id=?",(key,))
    assert b.get(*args,record['id'])['stale']
    raw['slots'][0]['ranges']={raw['slots'][0]['asset_ids'][0]:{'start':.2,'end':1.5}}
    assert not b.source_matches(record,m.present(*m.context(*args),raw))
