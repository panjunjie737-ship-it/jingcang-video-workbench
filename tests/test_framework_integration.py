import copy
import json
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from test_workbench import context
from workbench import db, frameworks


@pytest.fixture(scope='module')
def node_projection():
    node = Path.home()/'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin/node.exe'
    root = Path.home()/'Documents'/'产品框架表 2'
    module = root/'scripts/lib/framework-integration.mjs'
    fixture = root/'scripts/fixtures/framework-integration-fixture.mjs'
    if not all(path.is_file() for path in [node, module, fixture]):
        pytest.skip('Cross-project Node runtime and integration fixture required')
    script = (
        f'import {{projectFramework}} from {json.dumps(module.as_uri())};'
        f'import {{fixtureSnapshot}} from {json.dumps(fixture.as_uri())};'
        'process.stdout.write(JSON.stringify(projectFramework(fixtureSnapshot(),"recFramework")));'
    )
    result = subprocess.run([str(node), '--input-type=module', '-e', script], capture_output=True, encoding='utf-8', check=True, timeout=15)
    return json.loads(result.stdout)


@pytest.fixture
def payload(node_projection):
    return copy.deepcopy(node_projection)


def bind_source(monkeypatch, payload, status=200, headers=None):
    calls = []
    def handle(request):
        calls.append(request)
        assert request.method == 'GET'
        assert request.url.host == '127.0.0.1'
        assert request.url.port == 64329
        assert request.url.path.startswith('/api/integration/v1/frameworks')
        return httpx.Response(status, json=payload, headers=headers)
    monkeypatch.setattr(frameworks, '_client', lambda: httpx.Client(transport=httpx.MockTransport(handle), trust_env=False, follow_redirects=False))
    return calls


def body_for(context, payload):
    return {'material_product_id': context[3], 'source_product_id': 'recProduct', 'framework_id': payload['framework_id'], 'expected_revision': payload['revision']}


def dump_database():
    connection = db.connect()
    try:
        return '\n'.join(connection.iterdump())
    finally:
        connection.close()


def test_node_export_is_accepted_without_writes_or_false_approval(context, payload, monkeypatch):
    client = context[0]
    calls = bind_source(monkeypatch, payload)
    before = dump_database()
    for unused in range(2):
        response = client.post('/api/integrations/frameworks/preview', json=body_for(context, payload))
        assert response.status_code == 200
        result = response.json()
        assert result['status'] == 'blocked'
        assert result['persisted'] is False
        assert result['can_start_processing'] is False
        assert {'mapping_required', 'demo_not_production', 'framework_review_required', 'requirements_confirmation_required', 'reference_verification_required'} <= set(result['blockers'])
        assert result['framework']['requirements'][0]['script_zh'] == '测试中文'
        assert 'do-not-export' not in response.text
    assert len(calls) == 2
    assert dump_database() == before


def test_mapping_is_explicit_not_name_based(context, payload, monkeypatch):
    bind_source(monkeypatch, payload)
    body = body_for(context, payload)
    body.update(source_product_id='recOtherProduct', mapping_confirmed=True)
    assert context[0].post('/api/integrations/frameworks/preview', json=body).status_code == 409
    body['source_product_id'] = 'recProduct'
    response = context[0].post('/api/integrations/frameworks/preview', json=body)
    assert 'mapping_required' not in response.json()['blockers']
    assert response.json()['mapping_scope'] == 'this_preview_only'


def test_historical_framework_cannot_be_used_for_new_processing(context, payload, monkeypatch):
    payload['is_current'] = False
    bind_source(monkeypatch, payload)
    result = context[0].post('/api/integrations/frameworks/preview', json=body_for(context, payload))
    assert result.status_code == 200
    assert 'historical_framework' in result.json()['blockers']


@pytest.mark.parametrize('change', ['revision', 'identity', 'duplicate_segment', 'wrong_source', 'secret', 'nan', 'timezone', 'bounds', 'duration_order'])
def test_contract_rejects_invalid_or_conflicting_payload(context, payload, monkeypatch, change):
    body = body_for(context, payload)
    expected = 502
    requirement = payload['requirements'][0]
    if change == 'revision':
        payload['revision'] = 'f'*64
        expected = 409
    elif change == 'identity':
        payload['framework_id'] = 'recOther'
        expected = 409
    elif change == 'duplicate_segment':
        payload['requirements'].append(copy.deepcopy(requirement))
    elif change == 'wrong_source':
        requirement['reference']['source_id'] = 'recOtherSource'
    elif change == 'secret':
        payload['token'] = 'must-not-leak'
    elif change == 'nan':
        requirement['reference']['start'] = float('nan')
        with pytest.raises(ValidationError):
            frameworks.Framework.model_validate(payload)
        return
    elif change == 'timezone':
        payload['source_updated_at'] = '2026-09-24T12:00:00'
    elif change == 'bounds':
        requirement['reference'].update(status='verified', duration=2, start=0, end=3)
    else:
        requirement.update(minimum_seconds=6, target_seconds=3, maximum_seconds=4)
    bind_source(monkeypatch, payload)
    response = context[0].post('/api/integrations/frameworks/preview', json=body)
    assert response.status_code == expected
    assert 'must-not-leak' not in response.text


@pytest.mark.parametrize('stamp', [None, '2000-01-01T00:00:00Z', '2999-01-01T00:00:00Z'])
def test_consumer_rechecks_staleness(context, payload, monkeypatch, stamp):
    payload.update(stale=False, source_updated_at=stamp)
    bind_source(monkeypatch, payload)
    result = context[0].post('/api/integrations/frameworks/preview', json=body_for(context, payload)).json()
    assert 'source_stale' in result['blockers']


def test_validated_preview_still_cannot_execute_or_persist(context, payload, monkeypatch):
    payload.update(is_demo=False, stale=False, review_status='approved', source_updated_at=datetime.now(timezone.utc).isoformat())
    requirement = payload['requirements'][0]
    requirement.update(confirmed=True, completeness='动作起止完整')
    requirement['reference'].update(status='verified', duration=3)
    bind_source(monkeypatch, payload)
    body = dict(body_for(context, payload), mapping_confirmed=True)
    before = dump_database()
    result = context[0].post('/api/integrations/frameworks/preview', json=body).json()
    assert result['status'] == 'validated_preview'
    assert result['blockers'] == []
    assert result['persisted'] is False and result['can_start_processing'] is False
    assert dump_database() == before


@pytest.mark.parametrize('status,expected', [(302,502),(401,502),(403,502),(404,404),(409,409),(500,502),(503,502)])
def test_upstream_errors_do_not_fallback_to_unsafe_routes(context, payload, monkeypatch, status, expected):
    calls = bind_source(monkeypatch, {'detail': 'private-server-message'}, status, {'Location': 'http://example.invalid'})
    response = context[0].post('/api/integrations/frameworks/preview', json=body_for(context, payload))
    assert response.status_code == expected
    assert 'private-server-message' not in response.text
    assert len(calls) == 1


def test_unreachable_source(context, payload, monkeypatch):
    def handle(request):
        raise httpx.ConnectError('private-error', request=request)
    monkeypatch.setattr(frameworks, '_client', lambda: httpx.Client(transport=httpx.MockTransport(handle)))
    response = context[0].post('/api/integrations/frameworks/preview', json=body_for(context, payload))
    assert response.status_code == 503
    assert 'private-error' not in response.text


def test_response_size_and_content_type(context, payload, monkeypatch):
    for content, content_type in [(b' '* (1024*1024+1), 'application/json'), (b'<html>error</html>', 'text/html'), (b'{', 'application/json')]:
        def handle(request):
            return httpx.Response(200, content=content, headers={'Content-Type': content_type})
        monkeypatch.setattr(frameworks, '_client', lambda: httpx.Client(transport=httpx.MockTransport(handle)))
        assert context[0].post('/api/integrations/frameworks/preview', json=body_for(context, payload)).status_code == 502


def test_catalog_validates_pagination_and_product(context, payload, monkeypatch):
    catalog = {key: payload[key] for key in ['protocol_version','source_system','source_kind','source_updated_at','stale','is_demo']}
    catalog.update(product_id='recProduct', total=1, offset=0, limit=20, items=[{'framework_id': payload['framework_id'], 'name': payload['name'], 'revision': payload['revision'], 'review_status': 'pending', 'requirement_count': 1}])
    calls = bind_source(monkeypatch, catalog)
    route = '/api/integrations/frameworks?source_product_id=recProduct'
    assert context[0].get(route).status_code == 200
    assert calls[0].url.params['product_id'] == 'recProduct'
    catalog['product_id'] = 'recOtherProduct'
    assert context[0].get(route).status_code == 502
    catalog['product_id'] = 'recProduct'
    catalog['items'] = []
    assert context[0].get(route).status_code == 502


def test_no_arbitrary_url_invalid_ids_or_unapproved_access(context, payload, monkeypatch):
    client = context[0]
    calls = bind_source(monkeypatch, payload)
    body = body_for(context, payload)
    assert client.post('/api/integrations/frameworks/preview', json=dict(body, url='http://example.invalid')).status_code == 422
    assert client.post('/api/integrations/frameworks/preview', json=dict(body, framework_id='../secret')).status_code == 422
    assert client.post('/api/integrations/frameworks/preview', json=dict(body, material_product_id='absent')).status_code == 404
    assert client.get('/api/integrations/frameworks?source_product_id=recProduct&limit=21').status_code == 422
    assert client.post('/api/integrations/frameworks/preview', json=body, headers={'Origin': 'http://attacker.invalid'}).status_code == 403
    client.cookies.clear()
    assert client.post('/api/integrations/frameworks/preview', json=body).status_code == 401
    assert not calls


def test_viewer_cannot_access_framework_details(context, payload, monkeypatch):
    client = context[0]
    calls = bind_source(monkeypatch, payload)
    password = 'integration-test-password'
    assert client.post('/api/users', json={'name':'integration-viewer','password':password,'role':'viewer'}).status_code == 200
    assert client.post('/api/login', json={'name':'integration-viewer','password':password}).status_code == 200
    assert client.get('/api/integrations/frameworks?source_product_id=recProduct').status_code == 403
    assert client.post('/api/integrations/frameworks/preview', json=body_for(context, payload)).status_code == 403
    assert not calls


def test_real_node_http_export_to_material_preview(context, payload, monkeypatch, tmp_path):
    node = Path.home()/'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin/node.exe'
    source = Path.home()/'Documents'/'产品框架表 2'
    module = (source/'scripts/lib/framework-integration.mjs').as_uri()
    fixture = (source/'scripts/fixtures/framework-integration-fixture.mjs').as_uri()
    root = tmp_path/'http-contract'
    root.mkdir()
    script = (
        'import {createServer} from "node:http";'
        'import {mkdir,writeFile} from "node:fs/promises";'
        'import path from "node:path";'
        f'import {{integrationResponse}} from {json.dumps(module)};'
        f'import {{fixtureSnapshot}} from {json.dumps(fixture)};'
        'const root=process.argv[1];'
        'await mkdir(path.join(root,"runtime"));'
        'await writeFile(path.join(root,"runtime/base-snapshot.json"),JSON.stringify(fixtureSnapshot()));'
        'const server=createServer(async(request,response)=>{'
        'try{const result=await integrationResponse(request.method,new URL(request.url,"http://127.0.0.1"),root);'
        'response.writeHead(200,{"Content-Type":"application/json"});response.end(JSON.stringify(result));}'
        'catch(error){response.writeHead(error.status||500,{"Content-Type":"application/json"});response.end(JSON.stringify({error:"source rejected"}));}});'
        'server.listen(0,"127.0.0.1",async()=>{await writeFile(path.join(root,"port.json"),JSON.stringify(server.address().port));});'
    )
    process = subprocess.Popen([str(node), '--input-type=module', '-e', script, str(root)], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        handshake = root/'port.json'
        deadline = time.monotonic()+10
        while not handshake.exists() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        assert handshake.exists(), 'isolated Node source did not become ready'
        port = json.loads(handshake.read_text())
        cache = root/'runtime/base-snapshot.json'
        before = cache.read_bytes(), cache.stat().st_mtime_ns
        with httpx.Client(trust_env=False, timeout=5, follow_redirects=False) as network:
            def forward(request):
                assert request.url.host == '127.0.0.1' and request.url.port == 64329
                upstream = network.get(f'http://127.0.0.1:{port}' + request.url.raw_path.decode('ascii'))
                return httpx.Response(upstream.status_code, content=upstream.content, headers={'Content-Type': 'application/json'})
            monkeypatch.setattr(frameworks, '_client', lambda: httpx.Client(transport=httpx.MockTransport(forward), trust_env=False, follow_redirects=False))
            catalog = context[0].get('/api/integrations/frameworks?source_product_id=recProduct')
            assert catalog.status_code == 200 and catalog.json()['total'] == 1
            request = dict(body_for(context, payload), expected_revision=catalog.json()['items'][0]['revision'])
            result = context[0].post('/api/integrations/frameworks/preview', json=request)
            assert result.status_code == 200
            assert result.json()['status'] == 'blocked'
            assert result.json()['framework']['requirements'][0]['material_description'] == '可见喷洒过程'
        assert (cache.read_bytes(), cache.stat().st_mtime_ns) == before
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        process.stderr.close()
