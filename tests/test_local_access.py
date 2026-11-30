import pytest
from fastapi.testclient import TestClient
from workbench import api, db, service
from workbench.settings import settings


@pytest.fixture
def local_config(tmp_path, monkeypatch):
    config = settings()
    config.update(data=tmp_path, local_no_auth=True, host='127.0.0.1')
    for module in (api, db, service):
        monkeypatch.setattr(module, 'settings', lambda: config)
    return config


def test_local_access_without_creating_accounts(local_config):
    with TestClient(api.app, base_url='http://127.0.0.1', client=('127.0.0.1', 50000)) as client:
        assert client.get('/api/bootstrap').json() == {'setup_required': False, 'local_no_auth': True}
        user = client.get('/api/me').json()
        assert user['local_no_auth'] and user['role'] == 'admin'
        assert client.get('/api/products').status_code == 200
        assert db.rows('SELECT * FROM users') == []
        assert client.post('/api/logout').status_code == 403
        assert client.post('/api/logout', headers={'X-Workbench': '1', 'Origin': 'https://other.example'}).status_code == 403
        assert client.get('/api/me', headers={'Authorization': 'Bearer invalid'}).status_code == 401
        local_config['local_no_auth'] = False
        assert client.get('/api/me').status_code == 401
        assert client.get('/api/bootstrap').json()['setup_required']


@pytest.mark.parametrize('remote', ['192.168.1.20', 'testclient'])
def test_non_loopback_denied(local_config, remote):
    with TestClient(api.app, base_url='http://127.0.0.1', client=(remote, 50000)) as client:
        assert client.get('/api/me').status_code == 403


def test_proxy_denied(local_config):
    with TestClient(api.app, base_url='http://127.0.0.1', client=('127.0.0.1', 50000)) as client:
        assert client.get('/api/me', headers={'X-Forwarded-For': '192.168.1.20'}).status_code == 403


def test_network_binding_rejected(local_config):
    local_config['host'] = '0.0.0.0'
    with pytest.raises(RuntimeError, match='127.0.0.1'):
        with TestClient(api.app):
            pass
