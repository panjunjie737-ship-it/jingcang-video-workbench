import pytest
from fastapi.testclient import TestClient
from workbench import api, db, service
from workbench.settings import settings


@pytest.fixture
def local_config(tmp_path, monkeypatch):
    config = settings()
    config.update(data=tmp_path, local_no_auth=True, trusted_lan_no_auth=False, host='127.0.0.1')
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


def test_authenticated_lan_client_can_sign_in_after_local_admin_setup(local_config):
    local_config.update(
        local_no_auth=False,
        trusted_lan_no_auth=False,
        host='0.0.0.0',
        allowed_hosts=['192.168.5.10', '127.0.0.1', 'localhost'],
        secure_cookie=False,
    )
    password = 'central-test-password-123'
    with TestClient(
        api.app,
        base_url='http://127.0.0.1',
        client=('127.0.0.1', 50000),
    ) as local:
        assert local.post(
            '/api/setup',
            headers={'X-Workbench': '1', 'Origin': 'http://127.0.0.1'},
            json={'name': 'admin', 'password': password},
        ).status_code == 200

    with TestClient(
        api.app,
        base_url='http://localhost',
        client=('192.168.5.20', 50001),
    ) as remote:
        assert remote.get('/api/me').status_code == 401
        assert remote.post(
            '/api/login',
            headers={'X-Workbench': '1', 'Origin': 'http://localhost'},
            json={'name': 'admin', 'password': password},
        ).status_code == 200
        me = remote.get('/api/me').json()
        assert me['name'] == 'admin'
        assert me['role'] == 'admin'


def test_trusted_private_lan_requires_one_time_device_binding(local_config):
    local_config.update(
        local_no_auth=False,
        trusted_lan_no_auth=True,
        host='0.0.0.0',
        allowed_hosts=['192.168.5.10', '127.0.0.1', 'localhost'],
        secure_cookie=False,
    )
    db.init()
    with db.transaction() as connection:
        connection.execute(
            'INSERT INTO users(id,name,password,role,active) VALUES(?,?,?,?,?)',
            ('user-pan', '潘俊杰', 'not-used-for-device-binding', 'admin', 1),
        )
        connection.execute(
            'INSERT INTO users(id,name,password,role,active) VALUES(?,?,?,?,?)',
            ('user-disabled', '已停用成员', 'not-used', 'viewer', 0),
        )
    with TestClient(
        api.app,
        base_url='http://localhost',
        client=('192.168.5.20', 50001),
    ) as remote:
        assert remote.get('/api/bootstrap').json() == {
            'setup_required': False,
            'local_no_auth': True,
            'device_binding_required': True,
            'access_mode': 'trusted_lan_device',
        }
        assert remote.get('/api/me').status_code == 401
        users = remote.get('/api/device-binding/users').json()
        assert users == [{'id': 'user-pan', 'name': '潘俊杰', 'role': 'admin'}]
        response = remote.post(
            '/api/device-binding',
            headers={'X-Workbench': '1', 'Origin': 'http://localhost'},
            json={'user_id': 'user-pan'},
        )
        assert response.status_code == 200
        assert 'workbench_device=' in response.headers['set-cookie']
        assert 'HttpOnly' in response.headers['set-cookie']
        assert 'SameSite=lax' in response.headers['set-cookie']
        assert remote.get('/api/bootstrap').json()['device_binding_required'] is False
        me = remote.get('/api/me').json()
        assert me == {
            'id': 'user-pan',
            'name': '潘俊杰',
            'role': 'admin',
            'local_no_auth': True,
            'device_bound': True,
        }
        assert remote.get('/api/products').status_code == 200


def test_trusted_lan_device_binding_rejects_inactive_or_unknown_users(local_config):
    local_config.update(
        local_no_auth=False,
        trusted_lan_no_auth=True,
        host='0.0.0.0',
        allowed_hosts=['192.168.5.10', '127.0.0.1', 'localhost'],
        secure_cookie=False,
    )
    db.init()
    with db.transaction() as connection:
        connection.execute(
            'INSERT INTO users(id,name,password,role,active) VALUES(?,?,?,?,?)',
            ('user-disabled', '已停用成员', 'not-used', 'viewer', 0),
        )
    with TestClient(
        api.app,
        base_url='http://localhost',
        client=('192.168.5.20', 50001),
    ) as remote:
        for user_id in ('user-disabled', 'missing-user'):
            response = remote.post(
                '/api/device-binding',
                headers={'X-Workbench': '1', 'Origin': 'http://localhost'},
                json={'user_id': user_id},
            )
            assert response.status_code == 404
        assert remote.get('/api/me').status_code == 401


@pytest.mark.parametrize('remote', ['8.8.8.8', '203.0.113.20'])
def test_trusted_lan_no_auth_rejects_non_private_clients(local_config, remote):
    local_config.update(local_no_auth=False, trusted_lan_no_auth=True, host='0.0.0.0')
    with TestClient(api.app, base_url='http://localhost', client=(remote, 50001)) as client:
        assert client.get('/api/me').status_code == 403


def test_trusted_lan_no_auth_rejects_forwarded_requests(local_config):
    local_config.update(local_no_auth=False, trusted_lan_no_auth=True, host='0.0.0.0')
    with TestClient(
        api.app,
        base_url='http://localhost',
        client=('192.168.5.20', 50001),
    ) as client:
        assert client.get('/api/me', headers={'X-Forwarded-For': '192.168.5.20'}).status_code == 403
