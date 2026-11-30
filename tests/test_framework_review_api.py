from fastapi.testclient import TestClient
import pytest
from workbench import api, service, alignment_review

BASE = '/api/browser/production/test/master'
QUERY = '?product_id=product'


@pytest.fixture
def client(monkeypatch):
    cfg = dict(api.settings()); cfg['local_no_auth'] = False
    monkeypatch.setattr(api, 'settings', lambda: cfg)
    api.app.dependency_overrides[api.reviewer] = lambda: {'id': 'human-reviewer', 'role': 'reviewer'}
    value = TestClient(api.app, base_url='http://127.0.0.1', headers={'X-Workbench': '1'})
    yield value
    value.close()
    api.app.dependency_overrides.clear()


def test_candidate_cas_and_actor_are_preserved(client, monkeypatch):
    calls = []
    monkeypatch.setattr(alignment_review, 'save_candidate', lambda *a: calls.append(a) or {'candidate': {'revision': 2}})
    body = {'plan_id': 'a' * 64, 'document_digest': 'b' * 64, 'revision': 1,
            'zh': '保留含义', 'th': 'ความหมายเดิม', 'notes': '待试听'}
    response = client.post(BASE + '/review/candidates/S008' + QUERY, json=body)
    assert response.status_code == 200
    assert calls[0] == ('test', 'product', 'S008', body, 'human-reviewer')
    for extra in ({'actor': 'approved'}, {'applied': True}, {'revision': -1}, {'plan_id': 'bad'}):
        assert client.post(BASE + '/review/candidates/S008' + QUERY, json=body | extra).status_code == 422
    assert len(calls) == 1


def test_stale_candidate_is_a_conflict_not_silent_success(client, monkeypatch):
    def stale(*args):
        raise service.DomainError('对齐方案已变化', 409)
    monkeypatch.setattr(alignment_review, 'save_candidate', stale)
    response = client.post(BASE + '/review/candidates/S008' + QUERY,
        json={'plan_id': 'a'*64, 'document_digest': 'b'*64, 'revision': 0, 'zh': '含义', 'th': 'ความหมาย'})
    assert response.status_code == 409
    assert '方案已变化' in response.json()['detail']


def test_text_accept_does_not_call_alignment_confirm_or_apply(client, monkeypatch):
    calls = []
    def forbidden(*a, **kw):
        pytest.fail('Text review must never approve audio or apply the master')
    monkeypatch.setattr(api.master_alignment, 'review', forbidden)
    monkeypatch.setattr(api.master_alignment, 'apply', forbidden)
    monkeypatch.setattr(alignment_review, 'record_review', lambda *a: calls.append(a) or {'candidate': {'status': 'accepted', 'applied': False}})
    body = {'plan_id': 'a'*64, 'document_digest': 'b'*64, 'candidate_id': 'c'*32,
            'revision': 1, 'decision': 'accept', 'comment': '语义认可', 'acknowledged_warnings': []}
    response = client.post(BASE + '/review/candidates/S008/decision' + QUERY, json=body)
    assert response.status_code == 200 and response.json()['candidate']['applied'] is False
    assert calls[0][-1] == 'human-reviewer'
    assert client.post(BASE + '/review/candidates/S008/decision' + QUERY, json=body | {'decision': 'force'}).status_code == 422


def test_native_export_is_guarded_by_current_signature(client, monkeypatch):
    from workbench import native_framework_export
    calls = []
    monkeypatch.setattr(native_framework_export, 'start', lambda *a: calls.append(a) or {'status': 'ready'})
    response = client.post(BASE + '/native-export' + QUERY, json={'expected_signature': 'a'*64})
    assert response.status_code == 200
    assert calls == [('test', 'product', 'a'*64, 'human-reviewer')]
    for body in ({}, {'expected_signature': 'bad'}, {'expected_signature': 'a'*64, 'skip_review': True}):
        assert client.post(BASE + '/native-export' + QUERY, json=body).status_code == 422


def test_native_export_application_acceptance_is_guarded_and_attributed(client, monkeypatch):
    from workbench import native_framework_export
    calls = []
    monkeypatch.setattr(native_framework_export, 'record_application_acceptance',
        lambda *args: calls.append(args) or {'application_acceptance': {'status': args[-2]}})
    url = BASE + '/native-export/' + 'b' * 32 + '/application-acceptance' + QUERY
    body = {'expected_signature': 'a' * 64, 'action': 'opened'}
    response = client.post(url, json=body)
    assert response.status_code == 200
    assert calls == [('test', 'product', 'b' * 32, 'a' * 64, 'opened', 'human-reviewer')]
    for invalid in ({}, {'expected_signature': 'bad', 'action': 'opened'},
                    {'expected_signature': 'a' * 64, 'action': 'done'}, body | {'actor': 'fake'}):
        assert client.post(url, json=invalid).status_code == 422
