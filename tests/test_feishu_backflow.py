import json
import uuid
import pytest

from test_workbench import context
from workbench import db, production, service


def production_state(context):
    _,_,_,product_id=context
    identifier=str(uuid.uuid4())
    directory=production.folder(identifier);directory.mkdir(parents=True,exist_ok=True)
    service.atomic_json(directory/'state.json',{
        'id':identifier,'product_id':product_id,'name':'回流测试框架','stage':'voice_setup',
        'message':'','saved':{'framework_id':'fw-test','revision':'a'*64,'product_id':product_id},
        'voices':{},'completed_segments':0,'document':{'segments':[]},'updated':0,
    })
    return identifier,product_id


def test_outbox_is_idempotent_and_conflicting_same_revision_is_rejected(context):
    from workbench import feishu_backflow as backflow
    identifier,product_id=production_state(context)
    payload={'revision':1,'framework_name':'回流测试框架','stage':'voice_setup'}
    first=backflow.enqueue('framework_saved',identifier,product_id,payload)
    second=backflow.enqueue('framework_saved',identifier,product_id,payload)
    assert first['id']==second['id'] and first['status']=='pending'
    assert len(db.rows('SELECT * FROM feishu_outbox'))==1
    with pytest.raises(service.DomainError,match='内容发生变化'):
        backflow.enqueue('framework_saved',identifier,product_id,payload|{'stage':'changed'})


def test_management_feedback_accepts_only_confirmed_boundary(context):
    identifier,product_id=production_state(context);client=context[0]
    url=f'/api/browser/production/{identifier}/management-feedback?product_id={product_id}'
    body={'owner':'剪辑A','due_date':'2026-12-20','review_status':'需修改','management_note':'检查口型'}
    response=client.put(url,json=body)
    assert response.status_code==200,response.text
    assert response.json()['feedback']==body|{'revision':1}
    rejected=client.put(url,json=body|{'script_th':'禁止覆盖'})
    assert rejected.status_code==422
    stored=db.rows('SELECT * FROM feishu_management_feedback')
    assert len(stored)==1 and json.loads(stored[0]['content'])['management_note']=='检查口型'


def test_outbox_status_and_retry_are_product_scoped(context,monkeypatch):
    from workbench import feishu_backflow as backflow
    identifier,product_id=production_state(context);client=context[0]
    kicked=[]
    monkeypatch.setattr(backflow,'kick',lambda:kicked.append(True) or True)
    event=backflow.enqueue('framework_saved',identifier,product_id,{'revision':1})
    with db.transaction() as connection:
        connection.execute("UPDATE feishu_outbox SET status='failed',last_error='脱敏错误' WHERE id=?",(event['id'],))
    status=client.get(f'/api/browser/production/{identifier}/feishu-sync',params={'product_id':product_id})
    assert status.status_code==200 and status.json()['counts']['failed']==1
    retried=client.post(f"/api/browser/production/{identifier}/feishu-sync/{event['id']}/retry",params={'product_id':product_id},json={})
    assert retried.status_code==200 and retried.json()['status']=='pending'
    assert kicked==[True]
    other=service.create_product('其他产品',service.template(),context[2])
    assert client.get(f'/api/browser/production/{identifier}/feishu-sync',params={'product_id':other}).status_code==409
