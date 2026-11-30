import copy
from datetime import datetime, timezone

import httpx
import pytest

from test_workbench import context, asset_fixture, PASSWORD
from test_framework_integration import payload, node_projection, bind_source, body_for, dump_database
from workbench import db, frameworks, service
from workbench import framework_links

ROUTE = '/api/integrations/framework-links'


def save_body(context, payload, **changes):
    return dict(body_for(context, payload), mapping_confirmed=True, request_id='request-1',
                expected_selection_version=0, expected_material_revision=1, evidence='Explicit source record verified', **changes)


@pytest.fixture
def fresh(context, payload, monkeypatch):
    payload.update(is_demo=False, stale=False, source_updated_at=datetime.now(timezone.utc).isoformat())
    bind_source(monkeypatch, payload)
    return payload


def test_persist_restart_trace_and_no_business_writes(context, fresh):
    asset_fixture(context, status='approved')
    before = {table: db.rows('SELECT * FROM '+table) for table in ['products','assets','jobs','review_events','builds','sources']}
    result=context[0].post(ROUTE,json=save_body(context,fresh))
    assert result.status_code==200, result.text
    saved=result.json()
    assert saved['framework_revision']==fresh['revision']
    assert saved['mapping']['mapping_status']=='confirmed'
    assert saved['confirmed_by']==context[2]
    assert saved['selection_version']==1 and saved['persisted'] and not saved['can_start_processing']
    assert 'reference_verification_required' in saved['blockers_at_save']
    db.init()  # Idempotent startup with an existing database; no implicit migration of business data.
    again=context[0].get(ROUTE+'/request-1').json()
    assert again==saved
    assert context[0].get(ROUTE,params={'material_product_id':context[3]}).json()['total']==1
    assert before=={table:db.rows('SELECT * FROM '+table) for table in before}
    assert len(db.rows("SELECT * FROM audit WHERE action IN ('confirm_framework_mapping','save_framework_reference')"))==2


def test_duplicate_retry_is_idempotent_even_offline(context,fresh,monkeypatch):
    body=save_body(context,fresh)
    first=context[0].post(ROUTE,json=body).json()
    before=dump_database()
    def offline(*args,**kwargs):
        raise AssertionError('Idempotent replay must not need the upstream')
    monkeypatch.setattr(frameworks,'fetch_contract',offline)
    assert context[0].post(ROUTE,json=body).json()==first
    assert dump_database()==before
    body['evidence']='changed'
    assert context[0].post(ROUTE,json=body).status_code==409
    assert dump_database()==before


def test_same_name_distinct_ids_and_no_remapping(context,fresh):
    fresh['product_ids'].append('recProduct24')
    first=save_body(context,fresh)
    assert context[0].post(ROUTE,json=first).status_code==200
    second=dict(first,request_id='request-2',source_product_id='recProduct24')
    assert context[0].post(ROUTE,json=second).status_code==200
    assert len(db.rows('SELECT * FROM framework_mappings'))==2
    other=service.create_product('Other material product',service.template(),context[2])
    response=context[0].post(ROUTE,json=dict(first,request_id='request-3',material_product_id=other,expected_selection_version=1))
    assert response.status_code==409
    assert len(db.rows('SELECT * FROM framework_links'))==2


def test_versions_are_append_only_and_selection_has_optimistic_lock(context,fresh):
    body=save_body(context,fresh)
    first=context[0].post(ROUTE,json=body).json()
    fresh['revision']='e'*64
    before=dump_database()
    assert context[0].post(ROUTE+'/request-1/check',json={}).status_code==409
    assert dump_database()==before
    second=dict(body,request_id='request-2',expected_revision=fresh['revision'])
    assert context[0].post(ROUTE,json=second).status_code==409
    second['expected_selection_version']=1
    assert context[0].post(ROUTE,json=second).json()['selection_version']==2
    historical=context[0].get(ROUTE+'/request-1').json()
    assert historical['framework']==first['framework'] and not historical['is_selected']
    assert historical['mapping']['selection_version']==2
    assert context[0].get(ROUTE,params={'material_product_id':context[3],'limit':1}).json()['items'][0]['id']=='request-2'
    assert context[0].get(ROUTE,params={'material_product_id':context[3],'limit':1,'offset':1}).json()['items'][0]['id']=='request-1'


@pytest.mark.parametrize('change,status', [('stale',409),('demo',409),('version',409),('product',409),('confirmation',422),('evidence',422),('url',422),('source',409)])
def test_rejections_are_atomic(context,fresh,change,status):
    body=save_body(context,fresh)
    if change=='stale':fresh['source_updated_at']='2000-01-01T00:00:00Z'
    elif change=='demo':fresh['is_demo']=True
    elif change=='version':body['expected_revision']='d'*64
    elif change=='product':body['expected_material_revision']=99
    elif change=='confirmation':body['mapping_confirmed']=False
    elif change=='evidence':body['evidence']='  '
    elif change=='url':body['url']='http://example.invalid'
    elif change=='source':body['source_product_id']='recWrong'
    before=dump_database()
    response=context[0].post(ROUTE,json=body)
    assert response.status_code==status,response.text
    assert dump_database()==before


def test_offline_keeps_saved_history_and_recheck_does_not_write(context,fresh,monkeypatch):
    assert context[0].post(ROUTE,json=save_body(context,fresh)).status_code==200
    before=dump_database()
    def handle(request):raise httpx.ConnectError('offline',request=request)
    monkeypatch.setattr(frameworks,'_client',lambda:httpx.Client(transport=httpx.MockTransport(handle)))
    assert context[0].get(ROUTE+'/request-1').json()['source_state']=='not_checked'
    assert context[0].post(ROUTE+'/request-1/check',json={}).status_code==503
    assert context[0].post(ROUTE,json=dict(save_body(context,fresh),request_id='request-2')).status_code==503
    assert dump_database()==before


def test_recheck_keeps_review_history_time_and_material_blockers(context,fresh):
    fresh['is_current']=False
    saved=context[0].post(ROUTE,json=save_body(context,fresh)).json()
    assert {'historical_framework','framework_review_required','requirements_confirmation_required','reference_verification_required'}<=set(saved['blockers_at_save'])
    with db.transaction() as connection:
        connection.execute('UPDATE products SET revision=revision+1 WHERE id=?',(context[3],))
    fresh['source_updated_at']='2000-01-01T00:00:00Z'
    before=dump_database()
    result=context[0].post(ROUTE+'/request-1/check',json={}).json()
    assert {'source_stale','material_revision_changed'}<=set(result['blockers'])
    assert result['persisted'] and not result['can_start_processing']
    assert dump_database()==before


@pytest.mark.parametrize('role',['viewer','reviewer','anonymous','consumer'])
def test_permissions_and_request_origin(context,fresh,role):
    client=context[0]
    body=save_body(context,fresh)
    assert client.post(ROUTE,json=body,headers={'Origin':'https://untrusted.example'}).status_code==403
    assert client.post(ROUTE,json=body,headers={'X-Workbench':'0'}).status_code==403
    if role in {'viewer','reviewer'}:
        client.post('/api/users',json={'name':role,'password':PASSWORD,'role':role})
        client.post('/api/login',json={'name':role,'password':PASSWORD})
    elif role=='anonymous':client.cookies.clear()
    else:
        token=client.post('/api/tokens',json={'name':'test-only'}).json()['token']
        client.headers['Authorization']='Bearer '+token
    expected=200 if role=='reviewer' else 401 if role=='anonymous' else 403
    assert client.post(ROUTE,json=body).status_code==expected
    assert client.get(ROUTE,params={'material_product_id':context[3]}).status_code==expected
    assert client.get('/api/integrations/framework-mapping',params={'source_product_id':'recProduct'}).status_code==expected
    assert client.get(ROUTE+'/request-1').status_code==expected
    assert client.post(ROUTE+'/request-1/check',json={}).status_code==expected


def test_new_entry_is_enabled_only_by_new_backend(context):
    page=context[0].get('/')
    assert 'browse-app.js' in page.text and 'product-browser.css' in page.text
    assert context[0].get('/static/framework-links.js').status_code==200
    assert 'framework-links.js' not in context[0].get('/static/index.html').text


def test_parallel_retries_commit_once(context,fresh):
    from concurrent.futures import ThreadPoolExecutor
    body=framework_links.SaveInput.model_validate(save_body(context,fresh))
    with ThreadPoolExecutor(max_workers=4) as pool:
        results=list(pool.map(lambda _:framework_links.save(body,context[2]),range(4)))
    assert {item['id'] for item in results}=={'request-1'}
    assert len(db.rows('SELECT * FROM framework_links'))==1
    assert len(db.rows('SELECT * FROM framework_mappings'))==1
    assert len(db.rows("SELECT * FROM audit WHERE action='save_framework_reference'"))==1


def test_audit_failure_rolls_back_mapping_and_reference(context,fresh,monkeypatch):
    before=dump_database()
    def fail(*args):raise RuntimeError('synthetic audit failure')
    monkeypatch.setattr(db,'audit',fail)
    with pytest.raises(RuntimeError):
        framework_links.save(framework_links.SaveInput.model_validate(save_body(context,fresh)),context[2])
    assert dump_database()==before
