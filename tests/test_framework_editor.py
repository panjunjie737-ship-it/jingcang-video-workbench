import copy
import json
import uuid
import httpx
import pytest
from test_workbench import context,PASSWORD
from test_framework_integration import dump_database
from workbench import frameworks

def document():
    return dict(request_id=str(uuid.uuid4()),product_id='recProduct',framework_id=None,expected_revision=None,name='真实录入测试',declared_version='v1',source_url='',source_note='',segments=[dict(key='new_1',role='钩子',original_language='',script_original='',script_zh='中文文案',script_th='',visual_description='',replacement_description='',material_description='产品使用画面',edit_notes='',start=None,end=None)])

@pytest.fixture
def source(monkeypatch):
    calls=[]
    def handle(request):
        calls.append(request)
        assert request.url.host=='127.0.0.1' and request.url.port==64329
        assert request.headers['Origin']=='http://127.0.0.1:64329'
        if request.url.path.endswith('/session'):return httpx.Response(200,json={'token':'f'*64})
        assert request.headers['X-Workbench-Token']=='f'*64
        return httpx.Response(202 if request.method=='POST' else 200,json={'status':'queued','request_id':'fixture','storage':'feishu'})
    monkeypatch.setattr(frameworks,'_client',lambda:httpx.Client(transport=httpx.MockTransport(handle),follow_redirects=False,trust_env=False))
    return calls

def test_controlled_write_bridge_no_mirror_mutation_or_token_leak(context,source):
    before=dump_database();body=document();response=context[0].post('/api/browser/editor',json=body)
    assert response.status_code==200,response.text
    assert 'f'*64 not in response.text and response.json()['storage']=='feishu'
    assert json.loads(source[-1].content)==body and source[-1].headers['X-Workbench-Actor']==context[2]
    assert context[0].get('/api/browser/editor/jobs/'+body['request_id'],params={'product_id':'recProduct'}).status_code==200
    assert dump_database()==before

@pytest.mark.parametrize('mutation',['empty','duplicate','time','extra','foreign_url','revision'])
def test_invalid_input_never_reaches_source(context,source,mutation):
    body=document()
    if mutation=='empty':body['segments'][0]['material_description']=' '
    if mutation=='duplicate':body['segments'].append(copy.deepcopy(body['segments'][0]))
    if mutation=='time':body['segments'][0].update(start=5,end=3)
    if mutation=='extra':body['actor']='pretend-admin'
    if mutation=='foreign_url':body['target_url']='https://example.invalid'
    if mutation=='revision':body['framework_id']='recExisting'
    assert context[0].post('/api/browser/editor',json=body).status_code==422
    assert source==[]

def test_editor_permissions_and_origin(context,source):
    client=context[0];body=document()
    assert client.post('/api/browser/editor',json=body,headers={'Origin':'https://untrusted.invalid'}).status_code==403
    client.post('/api/users',json={'name':'viewer','password':PASSWORD,'role':'viewer'})
    client.post('/api/login',json={'name':'viewer','password':PASSWORD})
    assert client.post('/api/browser/editor',json=body).status_code==403
    assert client.get('/api/browser/editor',params={'product_id':'recProduct','framework_id':'recFrame'}).status_code==403
    assert client.get('/api/browser/editor/jobs/'+body['request_id'],params={'product_id':'recProduct'}).status_code==403
    assert source==[]

def test_offline_reports_failure_and_never_falls_back_to_snapshot(context,monkeypatch):
    def handle(request):
        assert request.url.path.endswith('/editor/session')
        raise httpx.ConnectError('private detail',request=request)
    monkeypatch.setattr(frameworks,'_client',lambda:httpx.Client(transport=httpx.MockTransport(handle)))
    response=context[0].post('/api/browser/editor',json=document())
    assert response.status_code==503 and 'private detail' not in response.text
