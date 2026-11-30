import json
from test_workbench import context,asset_fixture,PASSWORD
from test_material_plan import setup
from workbench import visual_match as v,service,db,material_plan

def indexed(context):
    # This suite exercises the legacy bathroom index. The shared default
    # product template is eye-mask; explicitly scope this fixture to bathroom.
    with db.transaction() as conn:
        conn.execute('UPDATE products SET config=? WHERE id=?',(service.json_text(material_plan.proposed_config()),context[3]))
    a=asset_fixture(context)
    entry={'sha256':a['sha256'],'frames':3,'objects':{k:{'support':3 if k=='basin' else 0,'score':.3} for k in v.OBJECTS},'actions':{k:{'support':3 if k=='clean' else 0,'score':.3} for k in v.ACTIONS}}
    p=v.directory(context[3])/'index.json';p.parent.mkdir(parents=True,exist_ok=True)
    service.atomic_json(p,{'schema':1,'assets':{a['id']:entry}})
    return a,p,entry

def test_specific_search_missing_scenes_and_ownership(context,monkeypatch):
    body,url,q=setup(context,monkeypatch);a,p,e=indexed(context);c=context[0]
    slot=c.get(url,params=q).json()['slots'][0]['id'];params=q|{'slot_id':slot,'object':'basin','action':'clean'}
    r=c.get(url+'/search',params=params);assert r.status_code==200,r.text
    assert r.json()['total']==1 and r.json()['items'][0]['status']=='pending'
    assert c.get(url+'/search',params=params|{'object':'toilet'}).json()['total']==0
    assert c.get(url+'/search',params=params|{'object':'laundry'}).json()['total']==0
    assert c.get(url+'/search',params=params|{'offset':1}).json()['items']==[]
    assert c.get(url+'/search',params=params|{'object':'bogus'}).status_code==422
    assert c.get(url+'/search',params=params|{'product_id':'wrong'}).status_code==409
    assert c.get(url+'/search',params=params|{'slot_id':'wrong'}).status_code==404

def test_changed_rejected_missing_and_weak_evidence_excluded(context,monkeypatch):
    body,url,q=setup(context,monkeypatch);a,p,e=indexed(context);c=context[0]
    slot=c.get(url,params=q).json()['slots'][0]['id'];params=q|{'slot_id':slot,'object':'basin'}
    e['objects']['basin']['support']=1;service.atomic_json(p,{'assets':{a['id']:e}})
    assert c.get(url+'/search',params=params).json()['total']==0
    e['objects']['basin']['support']=3;e['sha256']='changed';service.atomic_json(p,{'assets':{a['id']:e}})
    assert c.get(url+'/search',params=params).json()['unindexed']==1
    e['sha256']=a['sha256'];service.atomic_json(p,{'assets':{a['id']:e}})
    with db.transaction() as conn:conn.execute("UPDATE assets SET status='rejected' WHERE id=?",(a['id'],))
    assert c.get(url+'/search',params=params).json()['total']==0
    with db.transaction() as conn:conn.execute("UPDATE assets SET status='pending' WHERE id=?",(a['id'],))
    service.data_path(a['path']).unlink()
    assert c.get(url+'/search',params=params).json()['total']==0

def test_status_recovery_and_roles(context,monkeypatch):
    body,url,q=setup(context,monkeypatch);c=context[0]
    assert c.get(url+'/visual',params=q).json()['status']=='not_started'
    a,p,e=indexed(context);service.atomic_json(p.parent/'status.json',{'status':'running'})
    v.recover();assert c.get(url+'/visual',params=q).json()['status']=='failed'
    assert p.exists()
    c.post('/api/users',json={'name':'viewerv','password':PASSWORD,'role':'viewer'})
    c.post('/api/login',json={'name':'viewerv','password':PASSWORD})
    assert c.get(url+'/visual',params=q).status_code==403
    assert c.post(url+'/visual',params=q).status_code==403

def test_defaults_are_object_specific():
    assert v.defaults({'zh':'洗手池','requirement':'清理干净'})=={'object':'basin','action':'clean'}
    assert v.defaults({'zh':'衣服到处乱放','requirement':'收衣服'})['object']=='laundry'
    assert v.defaults({'zh':'瓷砖缝发黑','requirement':''})['object']=='grout'
