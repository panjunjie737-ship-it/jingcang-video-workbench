import copy
from datetime import datetime, timezone
import httpx
import pytest
from test_workbench import context, asset_fixture, PASSWORD
from test_framework_integration import payload, node_projection, dump_database
from workbench import db, frameworks, service


def product(identifier='recProduct'):
    return dict(product_id=identifier,name='测试产品',category='日用',grade='A',description='',specification='',source_row=23 if identifier=='recProduct' else 24,has_image=True,revision='a'*64,framework_count=1,approved_framework_count=0)


@pytest.fixture
def source(monkeypatch,payload):
    metadata={key:payload[key] for key in ['protocol_version','source_system','source_kind','source_updated_at','stale','is_demo']}
    catalog=dict(metadata,total=2,offset=0,limit=100,items=[product(),product('recOtherProduct')])
    calls=[]
    def handle(request):
        calls.append(str(request.url))
        assert request.method=='GET' and request.url.host=='127.0.0.1' and request.url.port==64329
        path=request.url.path
        if path.endswith('/image'):return httpx.Response(200,content=b'png-test',headers={'Content-Type':'image/png'})
        if '/frameworks/' in path:return httpx.Response(200,json=payload)
        if path.endswith('/products'):return httpx.Response(200,json=catalog)
        return httpx.Response(200,json=dict(metadata,product=product(path.rsplit('/',1)[1])))
    monkeypatch.setattr(frameworks,'_client',lambda:httpx.Client(transport=httpx.MockTransport(handle)))
    return catalog,calls


def test_product_flow_uses_only_confirmed_identity_and_never_writes(context,source,payload):
    client=context[0]
    asset_fixture(context)
    before=dump_database()
    catalog=client.get('/api/browser/products').json()
    assert len(catalog['items'])==2 and all(p['material'] is None for p in catalog['items'])
    assert client.get('/api/browser/material-products').json()['items'][0]['id']==context[3]
    params=dict(source_product_id='recProduct',framework_id=payload['framework_id'],revision=payload['revision'])
    detail=client.get('/api/browser/framework',params=params)
    assert detail.status_code==200 and detail.json()['material'] is None
    assert not detail.json()['can_start_processing']
    assert client.get('/api/browser/products/recProduct/image').content==b'png-test'
    assert dump_database()==before
    # Only a synthetic, explicit mapping is installed in this disposable test database.
    with db.transaction() as connection:
        connection.execute('INSERT INTO framework_mappings VALUES(?,?,?,?,?,?,?,?)',('product-framework','recProduct',context[3],'confirmed',context[2],db.now(),'synthetic explicit identity',0))
    before=dump_database()
    first=client.get('/api/browser/products/recProduct').json()['product']
    second=client.get('/api/browser/products/recOtherProduct').json()['product']
    assert first['material']['id']==context[3] and first['material']['counts']['pending']==1
    assert second['material'] is None and client.get('/api/browser/material-products').json()['items']==[]
    assert client.get('/api/browser/framework',params=dict(params,source_product_id='recOtherProduct')).status_code==409
    assert client.get('/api/browser/framework',params=dict(params,revision='b'*64)).status_code==409
    assert dump_database()==before


@pytest.mark.parametrize('change',['duplicate','short_page','wrong_offset','extra_field','wrong_count'])
def test_rejects_bad_directory(context,source,change):
    catalog,_=source
    if change=='duplicate':catalog['items'][1]=copy.deepcopy(catalog['items'][0])
    if change=='short_page':catalog['items'].pop()
    if change=='wrong_offset':catalog['offset']=5
    if change=='extra_field':catalog['items'][0]['file_token']='private'
    if change=='wrong_count':catalog['items'][0]['approved_framework_count']=2
    response=context[0].get('/api/browser/products')
    assert response.status_code==502 and 'private' not in response.text


@pytest.mark.parametrize('kind,status',[('offline',503),('redirect',502),('html',502),('oversize',502),('empty',502)])
def test_bounded_image_proxy(context,monkeypatch,kind,status):
    def handle(request):
        if kind=='offline':raise httpx.ConnectError('private',request=request)
        if kind=='redirect':return httpx.Response(302,headers={'Location':'https://example.invalid'})
        return httpx.Response(200,content=b'x'*(3*1024*1024+1) if kind=='oversize' else b'' if kind=='empty' else b'<html>',headers={'Content-Type':'text/html' if kind=='html' else 'image/png'})
    monkeypatch.setattr(frameworks,'_client',lambda:httpx.Client(transport=httpx.MockTransport(handle),follow_redirects=False))
    assert context[0].get('/api/browser/products/recProduct/image').status_code==status


def test_source_down_keeps_local_materials_accessible(context,monkeypatch):
    def handle(request):raise httpx.ConnectError('private',request=request)
    monkeypatch.setattr(frameworks,'_client',lambda:httpx.Client(transport=httpx.MockTransport(handle)))
    assert context[0].get('/api/browser/products').status_code==503
    assert context[0].get('/api/browser/material-products').status_code==200


def test_browser_access_and_input_boundaries(context,source):
    client=context[0]
    assert client.get('/api/browser/products',params={'limit':101}).status_code==422
    assert client.get('/api/browser/products/bad.id').status_code==422
    client.post('/api/users',json={'name':'viewer','password':PASSWORD,'role':'viewer'})
    client.post('/api/login',json={'name':'viewer','password':PASSWORD})
    for route in ['/api/browser/products','/api/browser/material-products','/api/browser/products/recProduct','/api/browser/products/recProduct/image']:
        assert client.get(route).status_code==403
