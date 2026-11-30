import pytest
from test_workbench import context
from workbench import api


def test_complete_master_api_preserves_all_signatures(context,monkeypatch):
    client,_,actor,product=context
    calls=[]
    def generate(identifier,product_id,body,user):
        calls.append((identifier,product_id,body,user))
        return {'kind':'master_bound','actual_count':0}
    monkeypatch.setattr(api.voiced_batches,'generate',generate)
    body={'revision':20,'audio_signature':'a'*64,'master_signature':'b'*64,
          'picture_signature':'c'*64,'finishing_signature':'d'*64}
    response=client.post('/api/browser/production/test/voiced-batches',params={'product_id':product},json=body)
    assert response.status_code==200
    sent=calls[0][2]
    assert all(sent[k]==v for k,v in body.items())
    assert calls[0][3]==actor
    assert sent['minimum_clip_seconds']==0


def test_historical_api_does_not_invent_master_binding(context,monkeypatch):
    client,_,_,product=context
    calls=[]
    monkeypatch.setattr(api.voiced_batches,'generate',lambda i,p,b,a:calls.append(b) or {'ok':True})
    response=client.post('/api/browser/production/test/voiced-batches',params={'product_id':product},json={'revision':1,'audio_signature':'a'*64})
    assert response.status_code==200
    assert calls[0]['count']==12 and calls[0]['minimum_clip_seconds']==0
    assert not {'master_signature','picture_signature','finishing_signature'}&calls[0].keys()


def test_explicit_null_is_not_silently_omitted(context,monkeypatch):
    client,_,_,product=context
    calls=[]
    monkeypatch.setattr(api.voiced_batches,'generate',lambda i,p,b,a:calls.append(b) or {'ok':True})
    response=client.post('/api/browser/production/test/voiced-batches',params={'product_id':product},json={'revision':1,'audio_signature':'a'*64,'master_signature':None,'finishing_signature':None})
    assert response.status_code==200
    assert 'master_signature'in calls[0] and calls[0]['master_signature'] is None
    assert 'finishing_signature'in calls[0] and calls[0]['finishing_signature'] is None


@pytest.mark.parametrize('field',['master_signature','picture_signature','finishing_signature'])
def test_bad_binding_rejected_before_solver(context,monkeypatch,field):
    client,_,_,product=context
    calls=[]
    monkeypatch.setattr(api.voiced_batches,'generate',lambda *args:calls.append(args) or {})
    response=client.post('/api/browser/production/test/voiced-batches',params={'product_id':product},json={'revision':1,'audio_signature':'a'*64,field:'../not-a-signature'})
    assert response.status_code==422
    assert calls==[]
