import uuid

from test_workbench import context
from workbench import production, service


def state(context, stage='saving'):
    _,_,_,product_id=context
    identifier=str(uuid.uuid4())
    directory=production.folder(identifier);directory.mkdir(parents=True,exist_ok=True)
    service.atomic_json(directory/'state.json',{
        'id':identifier,'product_id':product_id,'name':'里程碑框架','stage':stage,'message':'',
        'saved':None,'voices':{},'completed_segments':0,
        'document':{'segments':[]},'updated':0,
    })
    return identifier,product_id


def test_saved_framework_enqueues_non_blocking_milestone(context,monkeypatch):
    identifier,product_id=state(context)
    calls=[]
    monkeypatch.setattr('workbench.feishu_backflow.safe_enqueue',lambda *args: calls.append(args))
    production.observe(identifier,product_id,{'status':'saved','result':{
        'framework_id':'fw-1','revision':'a'*64,'product_id':product_id}})
    assert calls[0][0:3]==('framework_saved',identifier,product_id)
    assert calls[0][3]['revision']=='a'*64
    assert calls[0][3]['framework_name']=='里程碑框架'


def test_master_and_capcut_endpoints_enqueue_only_after_success(context,monkeypatch):
    client=context[0];identifier,product_id=state(context,stage='audio_ready')
    calls=[]
    monkeypatch.setattr('workbench.feishu_backflow.safe_enqueue',lambda *args: calls.append(args))
    monkeypatch.setattr('workbench.api.master_alignment.apply',lambda *args:{'applied':{'plan_id':'b'*64}})
    response=client.post(f'/api/browser/production/{identifier}/master/alignment/apply',
        params={'product_id':product_id},json={'plan_id':'b'*64})
    assert response.status_code==200,response.text
    assert calls[-1][0]=='master_ready' and calls[-1][3]['revision']=='b'*64

    monkeypatch.setattr('workbench.api.native_framework_export.start',lambda *args:{
        'status':'ready','export_id':'c'*32,'render_signature':'d'*64})
    response=client.post(f'/api/browser/production/{identifier}/master/native-export',
        params={'product_id':product_id},json={'expected_signature':'d'*64})
    assert response.status_code==200,response.text
    assert calls[-1][0]=='capcut_exported' and calls[-1][3]['revision']=='d'*64
