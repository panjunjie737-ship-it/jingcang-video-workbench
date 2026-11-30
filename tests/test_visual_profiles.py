import json
import sys
from types import SimpleNamespace
import pytest
from test_workbench import context, asset_fixture
from test_material_plan import setup
from test_material_taxonomy import EYE, BATH
from workbench import visual_match as v, service, db

def test_defaults_select_product_vocabulary_without_guessing_from_dialogue():
    assert v.defaults({'zh':'洗手池','requirement':'产品包装特写'},EYE)=={'object':'packaging','action':''}
    assert v.defaults({'zh':'','requirement':'贴敷眼膜并调整'},EYE)=={'object':'eye_area','action':'applying'}
    assert v.defaults({'zh':'','requirement':'包装特写'},['未定义产品','其他'])=={'object':'','action':''}
    assert v.defaults({'zh':'','requirement':'擦拭洗手池'},BATH)=={'object':'basin','action':'wiping'}
    assert v.defaults({'zh':'洗手池','requirement':'清理干净'})=={'object':'basin','action':'clean'}

def test_product_name_does_not_select_profile_and_changed_config_stales_index(context):
    product=context[3]; root=v.directory(product); root.mkdir(parents=True)
    profile=v.profile(EYE)
    service.atomic_json(root/'index.json',{'profile_signature':profile['signature'],'assets':{}})
    service.atomic_json(root/'status.json',{'status':'ready','profile_signature':profile['signature']})
    actual=v.status(product)
    assert actual['status']=='ready' and 'packaging' in actual['objects'] and 'basin' not in actual['objects']
    config=service.product(product)['config'];config['categories'].append({'name':'新类别','prompts':['new category'],'roles':[]})
    with db.transaction() as connection:
        connection.execute('UPDATE products SET name=?,config=? WHERE id=?',('浴室',service.json_text(config),product))
    actual=v.status(product)
    assert actual['status']=='stale' and 'basin' not in actual['objects']

def test_start_builds_eye_request_and_does_not_launch_remote_job(context,monkeypatch):
    asset_fixture(context)
    monkeypatch.setattr(v.threading,'Thread',lambda **kwargs:SimpleNamespace(start=lambda:None))
    actual=v.start(context[3]); request=json.loads((v.directory(context[3])/'request.json').read_text(encoding='utf-8'))
    assert actual['status']=='running'
    assert 'packaging' in request['objects'] and 'basin' not in request['objects']
    assert request['profile_signature']==actual['profile_signature']

def test_eye_search_rejects_bathroom_filters_and_legacy_index(context,monkeypatch):
    body,url,q=setup(context,monkeypatch); asset=asset_fixture(context);client=context[0]
    slot=client.get(url,params=q).json()['slots'][0]['id'];params=q|{'slot_id':slot}
    path=v.directory(context[3])/'index.json';path.parent.mkdir(parents=True)
    service.atomic_json(path,{'assets':{asset['id']:{'sha256':asset['sha256'],'frames':3,'objects':{},'actions':{}}}})
    assert client.get(url+'/search',params=params|{'object':'basin'}).status_code==422
    assert client.get(url+'/search',params=params).status_code==409

def test_eye_search_current_index_and_existing_availability_rules(context,monkeypatch):
    body,url,q=setup(context,monkeypatch);asset=asset_fixture(context);client=context[0]
    slot=client.get(url,params=q).json()['slots'][0]['id'];params=q|{'slot_id':slot,'object':'packaging'}
    profile=v.profile(EYE);path=v.directory(context[3])/'index.json';path.parent.mkdir(parents=True)
    entry={'sha256':asset['sha256'],'frames':3,'objects':{'packaging':{'support':3,'score':.3}},'actions':{}}
    service.atomic_json(path,{'profile_signature':profile['signature'],'assets':{asset['id']:entry}})
    result=client.get(url+'/search',params=params);assert result.status_code==200,result.text
    assert result.json()['total']==1
    with db.transaction() as connection:connection.execute("UPDATE assets SET quality='archived' WHERE id=?",(asset['id'],))
    assert client.get(url+'/search',params=params).json()['total']==0
    assert client.get(url+'/search',params=params|{'product_id':'wrong'}).status_code==409

def test_legacy_index_only_compatible_with_original_bathroom_vocabulary(context):
    config=service.product(context[3])['config'];config['categories']=[{'name':name,'prompts':['fixture'],'roles':[]} for name in BATH]
    with db.transaction() as connection:connection.execute('UPDATE products SET config=? WHERE id=?',(service.json_text(config),context[3]))
    root=v.directory(context[3]);root.mkdir(parents=True)
    service.atomic_json(root/'index.json',{'assets':{'x':{'objects':{k:{} for k in v.OBJECTS},'actions':{k:{} for k in v.ACTIONS}}}})
    service.atomic_json(root/'status.json',{'status':'ready'})
    assert v.status(context[3])['status']=='ready'
    config['categories']=config['categories'][:-1]
    with db.transaction() as connection:connection.execute('UPDATE products SET config=? WHERE id=?',(service.json_text(config),context[3]))
    assert v.status(context[3])['status']=='stale'

def test_engine_stamps_profile_on_finished_index(tmp_path,monkeypatch):
    from workbench import visual_match_engine
    # No assets: exercise the real request/result persistence without loading ML weights.
    monkeypatch.setitem(sys.modules,'torch',SimpleNamespace(__version__='fixture',set_num_threads=lambda n:None))
    engine=tmp_path/'engine';engine.mkdir();(engine/'models').mkdir()
    (engine/'material_engine.py').write_text('def load_openclip(config): return None\ndef category_vectors(*args): return []\n',encoding='utf-8')
    request={'engine':str(engine),'cache':str(tmp_path/'cache'),'status':str(tmp_path/'status.json'),'output':str(tmp_path/'index.json'),
             'assets':[],'objects':{'packaging':['产品包装','Packaging']},'actions':{'applying':['贴敷','Applying']},
             'profile_id':'eye_mask','profile_signature':'eye-signature'}
    visual_match_engine.build(request)
    index=json.loads((tmp_path/'index.json').read_text(encoding='utf-8'));status=json.loads((tmp_path/'status.json').read_text(encoding='utf-8'))
    assert index['profile_signature']=='eye-signature' and status['profile_signature']=='eye-signature'
