import base64,copy,hashlib,json,sqlite3,uuid
from concurrent.futures import ThreadPoolExecutor
import pytest
from test_workbench import context,PASSWORD
from test_framework_integration import payload,node_projection
from test_product_browser import product
from test_framework_editor import document
from workbench import native_library as library,library_migration,db,frameworks,publishing,service

@pytest.fixture
def bundle(payload):
    payload.update(is_demo=False,product_ids=['recProduct'])
    p=product();p['has_image']=True
    image=b'unit-test-image';segments=[{k:r[k] for k in ('role','original_language','script_original','script_zh','script_th','visual_description','replacement_description','material_description','edit_notes')}|{'key':r['requirement_id'],'start':r['reference']['start'],'end':r['reference']['end']} for r in payload['requirements']]
    doc={'product_id':p['product_id'],'framework_id':payload['framework_id'],'expected_revision':'b'*64,'name':payload['name'],'declared_version':'v1','source_url':'','source_note':'','segments':segments,'editable':True,'storage':'feishu','review_status':'pending'}
    return {'schema':1,'snapshot':{'tables':{'products':{'records':[{'recordId':p['product_id'],'fields':{}}]},'frameworks':{'records':[{'recordId':payload['framework_id'],'fields':{'原审核记录':'保持原样'}}]}}},'products':[p], 'frameworks':[{'projection':payload,'document':doc}], 'images':[{'product_id':p['product_id'],'mime':'image/png','data':base64.b64encode(image).decode(),'sha256':hashlib.sha256(image).hexdigest()}],'jobs':[]}

def disconnected(monkeypatch):
    monkeypatch.setattr(frameworks,'_client',lambda:(_ for _ in ()).throw(AssertionError('Feishu connection forbidden')))

def editable_body(bundle):
    value=copy.deepcopy(bundle['frameworks'][0]['document'])
    for k in ('editable','storage','review_status'):value.pop(k)
    return dict(value,request_id=str(uuid.uuid4()))

def test_migration_read_image_and_replay_without_source(context,bundle,monkeypatch):
    result=library_migration.import_bundle(bundle);disconnected(monkeypatch);client=context[0]
    assert result['products']==1 and library.enabled()
    assert library_migration.import_bundle(bundle)=={'already_imported':True}
    assert client.get('/api/browser/library/status').json()=={'authority':'workbench','feishu_required':False}
    data=client.get('/api/browser/products').json();assert data['source_kind']=='workbench' and not data['stale']
    assert client.get('/api/browser/products/recProduct/image').content==b'unit-test-image'
    actual=client.get('/api/browser/editor',params={'product_id':'recProduct','framework_id':bundle['frameworks'][0]['projection']['framework_id']}).json()
    assert actual['segments']==bundle['frameworks'][0]['document']['segments']
    assert json.loads(db.rows('SELECT content FROM library_archive')[0]['content'])['snapshot']==bundle['snapshot']

def test_atomic_save_idempotency_versions_and_conflict(context,bundle,monkeypatch):
    library_migration.import_bundle(bundle);disconnected(monkeypatch);client=context[0];body=editable_body(bundle)
    body['segments'][0]['script_zh']='用户新修改，保留泰文。'
    response=client.post('/api/browser/editor',json=body);assert response.status_code==200,response.text
    result=response.json();assert result['status']=='saved' and result['storage']=='workbench'
    assert client.post('/api/browser/editor',json=body).json()==result
    history=library.history(body['product_id'],body['framework_id'])['items'];assert len(history)==2
    assert history[0]['document']['segments'][0]['script_zh']==body['segments'][0]['script_zh']
    assert history[1]['document']['segments']==bundle['frameworks'][0]['document']['segments']
    stale={**body,'request_id':str(uuid.uuid4())};assert client.post('/api/browser/editor',json=stale).status_code==409
    state=client.get('/api/browser/production/'+stale['request_id'],params={'product_id':body['product_id']}).json();assert state['stage']=='save_failed'
    assert len(db.rows('SELECT * FROM library_versions'))==2
    assert library.framework(body['framework_id'])['review_status']=='pending'

def test_two_writers_cannot_overwrite_each_other(context,bundle):
    library_migration.import_bundle(bundle);body=editable_body(bundle)
    def submit(index):
        value=copy.deepcopy(body);value.update(request_id=str(uuid.uuid4()),name='并发稿'+str(index))
        try:return library.save(value,'test')['status']
        except service.DomainError as error:return error.status
    with ThreadPoolExecutor(2) as pool:results=list(pool.map(submit,[1,2]))
    assert sorted(map(str,results))==['409','saved']
    assert len(db.rows('SELECT * FROM library_versions'))==2

@pytest.mark.parametrize('kind',['image','segment','product','demo'])
def test_invalid_migration_leaves_no_half_import(context,bundle,kind):
    if kind=='image':bundle['images'][0]['sha256']='0'*64
    if kind=='segment':bundle['frameworks'][0]['document']['segments'][0]['script_zh']='incorrect'
    if kind=='product':bundle['products'].append(copy.deepcopy(bundle['products'][0]))
    if kind=='demo':bundle['frameworks'][0]['projection']['is_demo']=True
    with pytest.raises(service.DomainError):library_migration.import_bundle(bundle)
    assert not library.enabled() and not db.rows('SELECT * FROM library_products')

def test_backup_restore_preserves_images_archive_versions_and_authority(context,bundle,monkeypatch,tmp_path):
    library_migration.import_bundle(bundle);disconnected(monkeypatch);body=editable_body(bundle);body['name']='第二版';library.save(body,'operator')
    backup=publishing.backup()['path'];restored=tmp_path/'restored';restored.mkdir()
    with sqlite3.connect(backup) as a,sqlite3.connect(restored/'catalog.sqlite3') as b:a.backup(b)
    before=library.history(body['product_id'],body['framework_id'])
    config={**context[1],'data':restored};monkeypatch.setattr(db,'settings',lambda:config);monkeypatch.setattr(service,'settings',lambda:config)
    assert library.enabled() and library.history(body['product_id'],body['framework_id'])==before
    assert library.image('recProduct')[0]==b'unit-test-image' and len(db.rows('SELECT * FROM library_archive'))==1

def test_create_delete_reorder_wrong_product_and_permissions(context,bundle,monkeypatch):
    library_migration.import_bundle(bundle);disconnected(monkeypatch);client=context[0];body=document();body['segments'][0]['script_th']='ภาษาไทย'
    body['segments'].append(dict(body['segments'][0],key='new_two',script_zh='第二段'))
    result=client.post('/api/browser/editor',json=body).json();identifier=result['result']['framework_id']
    assert library.catalog('recProduct')['total']==2
    value=library.editor('recProduct',identifier)
    value.update(request_id=str(uuid.uuid4()),segments=[value['segments'][1]])
    for k in ('editable','storage','review_status'):value.pop(k)
    assert client.post('/api/browser/editor',json=value).json()['status']=='saved'
    assert library.editor('recProduct',identifier)['segments'][0]['script_zh']=='第二段'
    assert len(library.history('recProduct',identifier)['items'][1]['document']['segments'])==2
    assert client.get('/api/browser/library/history/'+identifier,params={'product_id':'other'}).status_code==409
    client.post('/api/users',json={'name':'viewer','password':PASSWORD,'role':'viewer'});client.post('/api/login',json={'name':'viewer','password':PASSWORD})
    assert client.post('/api/browser/editor',json=body).status_code==403
    assert client.get('/api/browser/library/history/'+identifier,params={'product_id':'recProduct'}).status_code==403

def test_missing_authority_data_never_silently_reconnects_feishu(context,bundle,monkeypatch):
    library_migration.import_bundle(bundle);disconnected(monkeypatch)
    with db.transaction() as c:c.execute("DELETE FROM library_meta WHERE key='authority'")
    response=context[0].get('/api/browser/products')
    assert response.status_code==503 and '不会退回飞书' in response.text
