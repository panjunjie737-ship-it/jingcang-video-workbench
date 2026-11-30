from fastapi.testclient import TestClient
import pytest
from workbench import api

@pytest.fixture
def client(monkeypatch):
    cfg=dict(api.settings());cfg['local_no_auth']=False
    monkeypatch.setattr(api,'settings',lambda:cfg)
    api.app.dependency_overrides[api.reviewer] = lambda: {'id': 'test-editor', 'role': 'reviewer'}
    value = TestClient(api.app, base_url='http://127.0.0.1', headers={'X-Workbench': '1'})
    yield value
    value.close()
    api.app.dependency_overrides.clear()

PREFIX='/api/browser/production/test/master/alignment/'
QUERY='?product_id=product'


def test_batch_review_route_validates_and_forwards_actor(client, monkeypatch):
    calls = []
    monkeypatch.setattr(api.master_alignment, 'review_batch', lambda *args: calls.append(args) or {'plan': {}})
    body = {'plan_id': 'a'*64, 'slot_ids': ['S001', 'S002'], 'auditioned_slot_ids': ['S001', 'S002']}
    assert client.post(PREFIX+'review-batch'+QUERY, json=body).status_code == 200
    assert calls == [('test', 'product', 'a'*64, ['S001', 'S002'], ['S001', 'S002'], 'test-editor')]
    for extra in ({'actor': 'fake'}, {'slot_ids': []}, {'slot_ids': ['bad']}, {'slot_ids': ['S001']*501}):
        assert client.post(PREFIX+'review-batch'+QUERY, json=body | extra).status_code == 422
    assert len(calls) == 1

def test_plan_forwards_only_selected_slot_and_bounded_options(client, monkeypatch):
    calls=[]
    def plan(*args, **kwargs):
        calls.append((args,kwargs));return {'plan_id':'a'*64}
    monkeypatch.setattr(api.master_alignment,'plan',plan)
    response=client.post(PREFIX+'plan'+QUERY,json={'slot_id':'S002','mode':'align','options':{'voice_speed':1.5,'picture_speed':.8}})
    assert response.status_code==200
    assert calls==[(('test','product'),{'slot_id':'S002','mode':'align','options':{'voice_speed':1.5,'picture_speed':.8},'expected_plan_id':None})]
    for options in ({'voice_speed':1.51},{'picture_speed':.79},{'audio_offset_seconds':3},{'skip_review':True}):
        assert client.post(PREFIX+'plan'+QUERY,json={'slot_id':'S002','options':options}).status_code==422
    assert len(calls)==1

def test_silence_mode_and_legacy_empty_body_are_distinct(client,monkeypatch):
    calls=[]
    monkeypatch.setattr(api.master_alignment,'plan',lambda *a,**kw:calls.append(kw) or {})
    assert client.post(PREFIX+'plan'+QUERY,json={'slot_id':'S003','mode':'silence'}).status_code==200
    assert calls[-1]['mode']=='silence' and calls[-1]['slot_id']=='S003'
    assert client.post(PREFIX+'plan'+QUERY).status_code==200
    assert calls[-1]['mode']=='align' and calls[-1]['slot_id'] is None

def test_review_and_history_do_not_accept_client_actor_or_unbounded_actions(client,monkeypatch):
    calls=[]
    monkeypatch.setattr(api.master_alignment,'review',lambda *a:calls.append(a) or {'plan_id':'b'*64})
    body={'plan_id':'a'*64,'slot_id':'S002','action':'confirm'}
    assert client.post(PREFIX+'review'+QUERY,json=body).status_code==200
    assert calls[-1][-1]=='test-editor'
    assert client.post(PREFIX+'review'+QUERY,json=body|{'actor':'human-approved'}).status_code==422
    assert client.post(PREFIX+'review'+QUERY,json=body|{'action':'force'}).status_code==422
    monkeypatch.setattr(api.master_alignment,'history',lambda *a,**kw:{'expected':kw['expected_plan_id']})
    response=client.post(PREFIX+'history'+QUERY,json={'direction':'undo','expected_plan_id':'a'*64})
    assert response.status_code==200 and response.json()['expected']=='a'*64
    assert client.post(PREFIX+'history'+QUERY,json={'direction':'reset'}).status_code==422

def test_old_single_audio_api_stays_capped_at_125(client):
    response=client.post('/api/browser/production/test/master/audio/S002/preview'+QUERY,
        json={'source_signature':'a'*64,'candidate_ids':[],'speed':1.5})
    assert response.status_code==422
