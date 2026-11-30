import pytest
from test_workbench import context
from workbench import api


def capture(monkeypatch):
    calls=[]
    def begin(identifier,product,revision,mode,line_ids=None):
        calls.append({'identifier':identifier,'product':product,'revision':revision,'mode':mode,'line_ids':line_ids})
        return {'ok':True}
    monkeypatch.setattr(api.copy_workflow,'begin',begin)
    return calls


@pytest.mark.parametrize('mode',['translate','repair_translation'])
def test_current_sentence_is_forwarded_without_expanding_targets(context,monkeypatch,mode):
    client,_,_,product=context;calls=capture(monkeypatch)
    response=client.post('/api/browser/intake/current/copy/action',params={'product_id':product},json={'revision':9,'mode':mode,'line_ids':['L2']})
    assert response.status_code==200
    assert calls==[{'identifier':'current','product':product,'revision':9,'mode':mode,'line_ids':['L2']}]


def test_batch_preserves_target_order_and_revision(context,monkeypatch):
    client,_,_,product=context;calls=capture(monkeypatch)
    response=client.post('/api/browser/intake/current/copy/action',params={'product_id':product},json={'revision':11,'mode':'translate','line_ids':['L4','L9']})
    assert response.status_code==200 and calls[0]['line_ids']==['L4','L9'] and calls[0]['revision']==11


@pytest.mark.parametrize('mode',['prepare','translate','classify'])
def test_legacy_request_without_targets_remains_supported(context,monkeypatch,mode):
    client,_,_,product=context;calls=capture(monkeypatch)
    response=client.post('/api/browser/intake/current/copy/action',params={'product_id':product},json={'revision':3,'mode':mode})
    assert response.status_code==200 and calls[0]['line_ids'] is None


@pytest.mark.parametrize('targets',[[],['L1',7],'L1',{'id':'L1'}])
def test_malformed_targets_rejected_before_worker(context,monkeypatch,targets):
    client,_,_,product=context;calls=capture(monkeypatch)
    response=client.post('/api/browser/intake/current/copy/action',params={'product_id':product},json={'revision':3,'mode':'translate','line_ids':targets})
    assert response.status_code==422 and calls==[]
