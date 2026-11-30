import copy
from fastapi.testclient import TestClient
import pytest
from test_master_picture import env, body, asset, slot, ID, PRODUCT
from workbench import api, master_picture, service


@pytest.fixture
def client(env, monkeypatch):
    cfg = api.settings()
    cfg['local_no_auth'] = False
    cfg['data'] = env['data']
    monkeypatch.setattr(api, 'settings', lambda: cfg)
    api.app.dependency_overrides[api.reviewer] = lambda: {'id':'ai:test', 'role':'reviewer'}
    # Do not run the unrelated app startup recovery/worker against fixture files.
    value = TestClient(api.app, base_url='http://127.0.0.1', headers={'X-Workbench':'1'})
    try: yield value
    finally:
        value.close()
        api.app.dependency_overrides.clear()


def url(suffix='pictures', product=PRODUCT):
    return f'/api/browser/production/{ID}/master'+('/'+suffix if suffix else '')+f'?product_id={product}'


def test_http_save_reload_slot_wiring_conflict_and_protection(client, env):
    initial=client.get(url())
    assert initial.status_code == 200 and initial.json()['revision'] == 0
    request=body(env)
    response=client.put(url(),json=request)
    assert response.status_code == 200 and response.json()['revision']==1
    full=client.get(url('')).json()
    assert full['picture_plan']['saved'] and not full['picture_plan']['stale']
    assert slot(full,'S018')['picture_plan']['segments'][0]['url'].startswith('/api/media/')
    assert not full['render_ready'] and full['batch_generation']['blocked']
    assert client.put(url(),json=request).status_code == 409
    assert client.get(url(product='wrong-product')).status_code == 409
    bad=body(env,slots=[{'id':'S001','clips':[asset(env)]}],revision=1)
    assert client.put(url(),json=bad).status_code == 409
    assert client.get(url()).json()['revision'] == 1


def test_http_reference_optional_fields_are_removed_and_input_rejected(client, env):
    request=body(env,slots=[{'id':'S018','clips':[{'kind':'reference','start':30,'end':31}]}])
    assert client.put(url(),json=request).status_code == 200
    for change in ({'start':-1},{'end':4000},{'kind':'path'},{'path':'C:/outside.mp4'}):
        invalid=copy.deepcopy(request)
        invalid['revision']=1
        invalid['slots'][0]['clips'][0].update(change)
        assert client.put(url(),json=invalid).status_code == 422


def test_http_unknown_fields_and_csrf_block_before_write(client, env):
    assert client.put(url(),json=body(env)|{'actor':'human-approved'}).status_code == 422
    headers={'Origin':'https://example.invalid'}
    assert client.put(url(),json=body(env),headers=headers).status_code == 403
    assert not master_picture.path(ID).exists()
