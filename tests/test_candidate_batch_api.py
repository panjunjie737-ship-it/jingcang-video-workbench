from test_candidate_audio_api import client
from workbench import api, service
from types import SimpleNamespace
import pytest
URL='/api/browser/production/test/master/candidate-batch'
Q='?product_id=product'
B={'plan_id':'a'*64,'document_digest':'b'*64,'items':[{'slot_id':'S003','candidate_id':'c'*32,'revision':1}]}
def test_start_and_get_are_separate_and_validate_input(client,monkeypatch):
    calls=[]
    monkeypatch.setattr(api,'candidate_batch',SimpleNamespace(get=lambda *a:{'job':None},start=lambda *a:calls.append(a) or {'status':'running'}),raising=False)
    assert client.get(URL+Q).status_code==200
    r=client.post(URL+Q,json=B);assert r.status_code==200
    assert calls==[('test','product',B,'human')]
    for extra in ({'actor':'fake'},{'items':[]},{'text':'override'},{'items':[B['items'][0]|{'revision':True}]}):
        assert client.post(URL+Q,json=B|extra).status_code==422
    assert len(calls)==1
def test_review_adopt_restore_routes_do_not_allow_implicit_approval(client,monkeypatch):
    calls=[]
    monkeypatch.setattr(api,'candidate_batch',SimpleNamespace(decide=lambda *a:calls.append(a) or {}),raising=False)
    monkeypatch.setattr(api,'candidate_adoption',SimpleNamespace(apply=lambda *a:calls.append(a) or {},restore=lambda *a:calls.append(a) or {}),raising=False)
    job='a'*64
    assert client.post(URL+'/'+job+'/review'+Q,json={'slot_id':'S003','action':'audition'}).status_code==200
    assert client.post(URL+'/'+job+'/adopt'+Q,json={'slot_ids':['S003']}).status_code==200
    assert client.post(URL+'/restore'+Q,json={'operation_id':'d'*32,'direction':'undo'}).status_code==200
    assert all(a[-1]=='human' for a in calls)
    assert client.post(URL+'/'+job+'/review'+Q,json={'slot_id':'S003','action':'approve','auditioned':True}).status_code==422
@pytest.mark.parametrize('status',[403,409,422,503])
def test_failed_upstream_remains_failure(client,monkeypatch,status):
    def fail(*a):raise service.DomainError('controlled failure',status)
    monkeypatch.setattr(api,'candidate_batch',SimpleNamespace(start=fail),raising=False)
    assert client.post(URL+Q,json=B).status_code==status
