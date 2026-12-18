import json
import sqlite3
import uuid
from pathlib import Path

import httpx

from test_workbench import context
from workbench import db, feishu_backflow as backflow, production, service


ENV = {
    'FEISHU_APP_ID':'cli_test','FEISHU_APP_SECRET':'secret-test-value',
    'FEISHU_BITABLE_APP_TOKEN':'app_test','FEISHU_FRAMEWORK_TABLE_ID':'tbl_framework',
    'FEISHU_DAILY_TABLE_ID':'tbl_daily',
}


def state(context):
    _,_,_,product_id=context;identifier=str(uuid.uuid4())
    directory=production.folder(identifier);directory.mkdir(parents=True,exist_ok=True)
    service.atomic_json(directory/'state.json',{
        'id':identifier,'product_id':product_id,'name':'适配器测试框架','stage':'voice_setup',
        'message':'','saved':{'framework_id':'fw','revision':'a'*64},'voices':{},
        'completed_segments':0,'document':{'segments':[]},'updated':0})
    return identifier,product_id


def configured(monkeypatch):
    for key,value in ENV.items():monkeypatch.setenv(key,value)


def verified_bridge(tmp_path, monkeypatch):
    root=tmp_path/'bridge';private=root/'.private';private.mkdir(parents=True)
    (root/'run.ps1').write_text('# verified bridge',encoding='utf-8')
    (private/'feishu_secret.dpapi').write_text('encrypted',encoding='utf-8')
    (private/'team-actors.json').write_text('{}',encoding='utf-8')
    monkeypatch.setenv('MATERIAL_FEISHU_BRIDGE_ROOT',str(root))
    for key in ENV:monkeypatch.delenv(key,raising=False)
    return root


def write_team_status(root, value):
    (root/'team_status.json').write_text(json.dumps(value),encoding='utf-8')


def test_configuration_reuses_verified_dpapi_bridge(tmp_path,monkeypatch):
    root=verified_bridge(tmp_path,monkeypatch)
    result=backflow.configuration()
    assert result['configured'] is True
    assert result['mode']=='verified_bridge'
    assert result['bridge_root']==str(root.resolve())


def test_configuration_reads_private_bridge_pointer(tmp_path,monkeypatch):
    root=verified_bridge(tmp_path,monkeypatch)
    monkeypatch.delenv('MATERIAL_FEISHU_BRIDGE_ROOT')
    pointer=tmp_path/'feishu-bridge.json'
    pointer.write_text(json.dumps({'bridge_root':str(root)}),encoding='utf-8')
    monkeypatch.setattr(backflow,'BRIDGE_POINTER',pointer)
    result=backflow.configuration()
    assert result['configured'] is True and result['mode']=='verified_bridge'


def test_verified_runner_prefers_pwsh_for_dpapi_module_loading(tmp_path,monkeypatch):
    root=verified_bridge(tmp_path,monkeypatch);seen=[]
    monkeypatch.setattr(backflow.shutil,'which',lambda name:'C:/runtime/pwsh.exe' if name=='pwsh.exe' else None)
    class Completed:
        returncode=0
        stdout='{"status":"waiting_for_personal_save"}\n'
        stderr=''
    monkeypatch.setattr(backflow.subprocess,'run',lambda command,**kwargs:(seen.append(command) or Completed()))
    result=backflow._run_verified_bridge(backflow.configuration())
    assert seen[0][0]=='C:/runtime/pwsh.exe'
    assert result['status']=='waiting_for_personal_save'


def test_unconfigured_sync_keeps_event_pending(context,monkeypatch):
    for key in ENV:monkeypatch.delenv(key,raising=False)
    monkeypatch.delenv('MATERIAL_FEISHU_BRIDGE_ROOT',raising=False)
    monkeypatch.setattr(backflow,'BRIDGE_POINTER',Path('missing-feishu-bridge.json'))
    identifier,product_id=state(context)
    event=backflow.enqueue('framework_saved',identifier,product_id,{'revision':1,'framework_name':'测试'})
    result=backflow.sync_event(event['id'])
    assert result['status']=='pending' and result['configured'] is False
    assert db.rows('SELECT status,attempts FROM feishu_outbox WHERE id=?',(event['id'],))[0]=={'status':'pending','attempts':0}


def test_verified_bridge_marks_matching_framework_save_synced(context,tmp_path,monkeypatch):
    root=verified_bridge(tmp_path,monkeypatch);identifier,product_id=state(context)
    event=backflow.enqueue('framework_saved',identifier,product_id,{'revision':1,'framework_name':'测试'})
    write_team_status(root,{
        'status':'team_synced','items':[{'production_id':identifier,'framework_id':'fw-1',
                                       'record_id':'rec-live','action':'created'}]})
    monkeypatch.setattr(backflow,'_run_verified_bridge',lambda *args,**kwargs:
        (_ for _ in ()).throw(AssertionError('central service must not decrypt the DPAPI bridge credential')))
    result=backflow.sync_event(event['id'])
    assert result['status']=='synced'
    assert result['remote_record_id']=='rec-live'
    assert result['configured'] is True


def test_verified_bridge_waits_for_personal_save_without_false_success(context,tmp_path,monkeypatch):
    root=verified_bridge(tmp_path,monkeypatch);identifier,product_id=state(context)
    event=backflow.enqueue('framework_saved',identifier,product_id,{'revision':1})
    write_team_status(root,{'status':'waiting_for_personal_save','created':0,'updated':0,'unchanged':0})
    result=backflow.sync_event(event['id'])
    assert result['status']=='pending'
    assert result['attempts']==1
    assert '个人账号' in result['last_error']


def test_status_reconciles_scheduled_bridge_result_without_running_credentials(context,tmp_path,monkeypatch):
    root=verified_bridge(tmp_path,monkeypatch);identifier,product_id=state(context)
    backflow.enqueue('framework_saved',identifier,product_id,{'revision':1})
    write_team_status(root,{'status':'team_synced','items':[{
        'production_id':identifier,'record_id':'rec-scheduled','action':'unchanged'}]})
    monkeypatch.setattr(backflow,'_run_verified_bridge',lambda *args,**kwargs:
        (_ for _ in ()).throw(AssertionError('status reconciliation must be credential-free')))
    result=backflow.status(identifier,product_id)
    assert result['counts']['synced']==1 and result['counts']['pending']==0
    assert result['items'][0]['remote_record_id']=='rec-scheduled'


def test_verified_bridge_does_not_enqueue_unmapped_milestones(context,tmp_path,monkeypatch):
    verified_bridge(tmp_path,monkeypatch);identifier,product_id=state(context)
    result=backflow.safe_enqueue('voice_ready',identifier,product_id,{'revision':1})
    assert result is None
    assert db.rows('SELECT id FROM feishu_outbox')==[]


def test_verified_bridge_feedback_keeps_only_management_fields(context,tmp_path,monkeypatch):
    verified_bridge(tmp_path,monkeypatch);identifier,product_id=state(context)
    event=backflow.enqueue('framework_saved',identifier,product_id,{'revision':1})
    with db.transaction() as connection:
        connection.execute("UPDATE feishu_outbox SET status='synced',remote_record_id='rec-live' WHERE id=?",(event['id'],))
    monkeypatch.setattr(backflow,'_run_verified_bridge',lambda config,**kwargs:{
        'owner':'剪辑甲','due_date':'','review_status':'需修改','management_note':'复核口型',
        'record_id':'rec-live','script_th':'禁止回写'})
    result=backflow.pull_feedback(identifier,product_id,'tester')
    assert result=={'owner':'剪辑甲','due_date':'','review_status':'需修改',
                   'management_note':'复核口型','revision':1}


def test_kick_skips_worker_when_outbox_has_nothing_to_drain(monkeypatch):
    monkeypatch.setattr(backflow,'configuration',lambda:{'configured':True})
    monkeypatch.setattr(backflow.db,'rows',lambda *args:[])
    monkeypatch.setattr(backflow.threading,'Thread',
        lambda *args,**kwargs:(_ for _ in ()).throw(AssertionError('worker must not start')))
    assert backflow.kick() is False


def test_background_worker_contains_database_lifecycle_errors(monkeypatch):
    monkeypatch.setattr(backflow,'sync_pending',
        lambda:(_ for _ in ()).throw(sqlite3.OperationalError('database was replaced')))
    backflow._sync_worker()
    assert backflow._SYNC_LOCK.acquire(blocking=False) is True
    backflow._SYNC_LOCK.release()


def test_sync_creates_framework_and_daily_records_idempotently(context,monkeypatch):
    configured(monkeypatch);identifier,product_id=state(context);requests=[]
    event=backflow.enqueue('framework_saved',identifier,product_id,{
        'revision':1,'framework_name':'测试','stage':'voice_setup','segment_count':3})
    def handler(request):
        requests.append(request)
        if request.url.path=='/oauth/v3/token':
            return httpx.Response(200,json={'code':0,'access_token':'t-test','expires_in':7200})
        body=json.loads(request.content)
        assert request.headers['Authorization']=='Bearer t-test'
        assert uuid.UUID(request.url.params['client_token']).version==4
        assert body['fields']['镜仓事件ID']==event['id']
        suffix='framework' if 'tbl_framework' in request.url.path else 'daily'
        return httpx.Response(200,json={'code':0,'data':{'record':{'record_id':'rec_'+suffix}}})
    client=httpx.Client(transport=httpx.MockTransport(handler))
    first=backflow.sync_event(event['id'],client)
    second=backflow.sync_event(event['id'],client)
    assert first['status']=='synced' and first['remote_record_id']=='rec_framework'
    assert second['status']=='synced'
    assert len(requests)==3
    assert ENV['FEISHU_APP_SECRET'] not in json.dumps([str(r.url) for r in requests])


def test_auth_failure_is_sanitized_and_retryable(context,monkeypatch):
    configured(monkeypatch);identifier,product_id=state(context)
    event=backflow.enqueue('voice_ready',identifier,product_id,{'revision':2})
    client=httpx.Client(transport=httpx.MockTransport(
        lambda request:httpx.Response(401,json={'code':20002,'error_description':'secret-test-value must not leak'})))
    result=backflow.sync_event(event['id'],client)
    assert result['status']=='failed' and result['attempts']==1
    assert 'secret-test-value' not in result['last_error']
    backflow.retry(event['id'],identifier,product_id,'tester')
    assert db.rows('SELECT status FROM feishu_outbox WHERE id=?',(event['id'],))[0]['status']=='pending'


def test_feedback_pull_ignores_production_fields(context,monkeypatch):
    configured(monkeypatch);identifier,product_id=state(context)
    event=backflow.enqueue('framework_saved',identifier,product_id,{'revision':1})
    with db.transaction() as connection:
        connection.execute("UPDATE feishu_outbox SET status='synced',remote_record_id='rec_framework' WHERE id=?",(event['id'],))
    def handler(request):
        if request.url.path=='/oauth/v3/token':
            return httpx.Response(200,json={'code':0,'access_token':'t-test','expires_in':7200})
        return httpx.Response(200,json={'code':0,'data':{'record':{'fields':{
            '负责人':'剪辑B','截止日期':'2026-12-31','审核状态':'已通过','管理备注':'每日抽查',
            '泰文口播':'禁止回写','画面安排':'禁止回写',
        }}}})
    result=backflow.pull_feedback(identifier,product_id,'tester',httpx.Client(transport=httpx.MockTransport(handler)))
    assert result=={'owner':'剪辑B','due_date':'2026-12-31','review_status':'已通过','management_note':'每日抽查','revision':1}
    assert '泰文口播' not in json.dumps(db.rows('SELECT content FROM feishu_management_feedback'),ensure_ascii=False)
