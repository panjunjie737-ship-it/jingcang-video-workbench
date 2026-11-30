from types import SimpleNamespace
from fastapi.testclient import TestClient
import pytest
from workbench import api, service

URL = '/api/browser/production/test/master/review/candidates/S038/audio'
QUERY = '?product_id=product'
BODY = {'plan_id': 'a'*64, 'document_digest': 'b'*64,
        'candidate_id': 'c'*32, 'revision': 2}

@pytest.fixture
def client(monkeypatch):
    cfg = dict(api.settings()); cfg['local_no_auth'] = False
    monkeypatch.setattr(api, 'settings', lambda: cfg)
    api.app.dependency_overrides[api.reviewer] = lambda: {'id': 'human', 'role': 'reviewer'}
    value = TestClient(api.app, base_url='http://127.0.0.1', headers={'X-Workbench': '1'})
    yield value
    value.close()
    api.app.dependency_overrides.clear()

def install(monkeypatch, **methods):
    # Boundary double: real request schema/route/error handling, external synthesis isolated.
    monkeypatch.setattr(api, 'candidate_audio', SimpleNamespace(**methods), raising=False)

def test_get_never_generates_audio(client, monkeypatch):
    calls=[]
    install(monkeypatch, get=lambda *args: calls.append(args) or {'status':'missing'},
        generate=lambda *args: pytest.fail('GET cannot spend TTS credit'))
    result=client.get(URL+QUERY)
    assert result.status_code==200 and result.json()['status']=='missing'
    assert calls==[('test','product','S038')]

def test_post_preserves_binding_and_server_actor_only(client, monkeypatch):
    calls=[]
    install(monkeypatch, generate=lambda *args: calls.append(args) or {'status':'ready','duration_sec':2.5})
    result=client.post(URL+QUERY,json=BODY)
    assert result.status_code==200 and result.json()['duration_sec']==2.5
    assert calls==[('test','product','S038',BODY,'human')]
    for extra in ({'text':'replacement'}, {'voice':'other'}, {'actor':'approved'},
                  {'revision':0}, {'candidate_id':'bad'}, {'apply':True}, {'plan_id':'bad'}):
        assert client.post(URL+QUERY,json=BODY|extra).status_code==422
    assert len(calls)==1

@pytest.mark.parametrize('status,message',[(409,'候选已变化'),(403,'语音访问受限'),(503,'语音服务暂时不可用'),(422,'完整候选超过试听长度')])
def test_failure_is_not_success_or_adoption(client,monkeypatch,status,message):
    def fail(*args): raise service.DomainError(message,status)
    install(monkeypatch,generate=fail)
    monkeypatch.setattr(api.master_alignment,'apply',lambda *a:pytest.fail('Audition cannot adopt'))
    result=client.post(URL+QUERY,json=BODY)
    assert result.status_code==status
    assert message in result.json()['detail']

def test_artifact_uses_validated_task_scope(client,monkeypatch,tmp_path):
    path=tmp_path/'voice.wav';path.write_bytes(b'RIFF-test')
    calls=[]
    install(monkeypatch,artifact=lambda *args:calls.append(args) or path)
    result=client.get(URL+'/'+'d'*64+QUERY)
    assert result.status_code==200 and result.content==b'RIFF-test'
    assert result.headers['content-type']=='audio/wav'
    assert calls==[('test','product','S038','d'*64)]
