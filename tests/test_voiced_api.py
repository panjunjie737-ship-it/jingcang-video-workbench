import json
from pathlib import Path

import pytest

from fastapi.testclient import TestClient

from test_workbench import context, PASSWORD
from test_voiced_batches import arranged
from workbench import api, service, voiced_batches, voiced_render


def generated(context, monkeypatch):
    identifier, product, options, signature, _ = arranged(context, monkeypatch, count=1)
    client = context[0]
    url = '/api/browser/production/' + identifier + '/voiced-batches'
    query = {'product_id': product}
    response = client.post(url, params=query, json=options)
    assert response.status_code == 200, response.text
    return identifier, product, options, signature, url, query, response.json()


def test_generate_list_load_and_actual_gap_response(context, monkeypatch):
    identifier, product, options, signature, url, query, batch = generated(context, monkeypatch)
    client = context[0]
    assert batch['actual_count'] == 1 and batch['timing_mode'] == 'actual_narration_samples'
    assert client.get(url, params=query).json()['items'][0]['id'] == batch['id']
    result = client.get(url + '/' + batch['id'], params=query)
    assert result.status_code == 200 and result.json()['audio_signature'] == options['audio_signature']
    status = client.get(url + '/' + batch['id'] + '/render', params=query)
    assert status.status_code == 200 and status.json()['status'] == 'not_started'
    assert not status.json()['final_video']
    # The same route returns inspectable capacity gaps rather than fake exports.
    with monkeypatch.context() as patch:
        state, root, audio, sig = api.audio_timeline.load(identifier, product)
        import copy
        changed = copy.deepcopy(audio)
        cursor = 0
        for slot in changed['slots']:
            slot.update(start=cursor / 32000, end=cursor / 32000 + 13,
                start_sample=cursor, end_sample=cursor + 416000)
            cursor += 416000
        changed['total_samples'] = cursor
        patch.setattr(api.audio_timeline, 'load', lambda *args: (state, root, changed, sig))
        shortage = client.post(url, params=query, json=options)
        assert shortage.status_code == 200 and shortage.json()['actual_count'] == 0
        assert shortage.json()['rows'][0]['missing_seconds_lower_bound'] == 1
        assert client.post(url + '/' + shortage.json()['id'] + '/render', params=query, json={}).status_code == 409


def test_input_validation_binding_and_foreign_product_guards(context, monkeypatch):
    _, _, options, signature, url, query, batch = generated(context, monkeypatch)
    client = context[0]
    for change in ({'count': 101}, {'minimum_difference': .39}, {'audio_signature': 'bad'}, {'minimum_clip_seconds': -1}):
        assert client.post(url, params=query, json=options | change).status_code == 422
    absent = options.copy()
    absent.pop('audio_signature')
    assert client.post(url, params=query, json=absent).status_code == 422
    assert client.post(url, params=query, json=options | {'revision': 0}).status_code == 409
    assert client.post(url, params=query, json=options | {'audio_signature': 'f' * 64}).status_code == 409
    for path in (url, url + '/' + batch['id'], url + '/' + batch['id'] + '/render',
                 url + '/' + batch['id'] + '/render/files/voiceover.wav'):
        assert client.get(path, params={'product_id': 'foreign'}).status_code == 409
    assert client.post(url, params={'product_id': 'foreign'}, json=options).status_code == 409
    signature['signature'] = 'f' * 64
    assert client.get(url + '/' + batch['id'], params=query).json()['stale']
    assert client.post(url + '/' + batch['id'] + '/render', params=query, json={}).status_code == 409


def test_start_delegation_cancel_aliases_and_csrf(context, monkeypatch):
    identifier, product, _, _, url, query, batch = generated(context, monkeypatch)
    client = context[0]
    called = []
    with monkeypatch.context() as patch:
        patch.setattr(voiced_render, 'start', lambda *args: called.append(args) or {'status': 'running'})
        assert client.post(url + '/' + batch['id'] + '/render', params=query, json={}).json()['status'] == 'running'
        assert called == [(identifier, product, batch['id'])]
        assert client.post(url + '/' + batch['id'] + '/render', params=query, json={}, headers={'X-Workbench': ''}).status_code == 403
        assert len(called) == 1
    root = voiced_render.folder(identifier, batch['id'])
    for suffix in ('/cancel', '/render/cancel'):
        service.atomic_json(root / 'status.json', {'status': 'running', 'run_id': 'test-run', 'outputs': [], 'done': 0, 'total': 1})
        response = client.post(url + '/' + batch['id'] + suffix, params=query, json={})
        assert response.status_code == 200 and response.json()['status'] == 'cancelling'
        assert json.loads((root / 'cancel.json').read_text())['run_id'] == 'test-run'


def completed_outputs(context, monkeypatch):
    setup = generated(context, monkeypatch)
    identifier, _, _, _, _, _, batch = setup
    root = voiced_render.folder(identifier, batch['id'])
    root.mkdir(parents=True, exist_ok=True)
    contents = {'V001-voiced.mp4': b'0123456789-video-test', 'voiceover.wav': b'RIFF-audio-test',
        'zh.srt': b'1\n00:00:00,000 --> 00:00:01,000\nChinese\n',
        'th.srt': b'1\n00:00:00,000 --> 00:00:01,000\nThai\n',
        'manifest.json': b'{}', 'production-project.json': b'{}', 'voiced-videos.zip': b'PK-test'}
    for name, value in contents.items():
        (root / name).write_bytes(value)
    hashes = {name: service.file_hash(root / name) for name in contents}
    service.atomic_json(root / 'request.json', {'run_id': 'completed-run', 'batch_id': batch['id']})
    service.atomic_json(root / 'status.json', {'status': 'ready', 'run_id': 'completed-run', 'artifact_hashes': hashes,
        'outputs': [{'name': 'V001-voiced.mp4', 'id': 'V001', 'sha256': hashes['V001-voiced.mp4']}], 'done': 1, 'total': 1})
    return setup, root, contents


def test_artifact_aliases_mime_range_headers_and_integrity(context, monkeypatch):
    (_, _, _, _, url, query, batch), root, contents = completed_outputs(context, monkeypatch)
    client = context[0]
    for prefix in ('/files/', '/render/files/'):
        target = url + '/' + batch['id'] + prefix
        video = client.get(target + 'V001-voiced.mp4', params=query, headers={'Range': 'bytes=0-3'})
        assert video.status_code == 206 and video.content == b'0123'
        assert video.headers['content-type'] == 'video/mp4'
        assert video.headers['content-disposition'].startswith('inline;')
        subtitle = client.get(target + 'th.srt', params=query)
        assert subtitle.status_code == 200 and subtitle.content == contents['th.srt']
        assert subtitle.headers['content-type'] == 'application/x-subrip'
        assert subtitle.headers['content-disposition'].startswith('attachment;')
        assert client.get(target + 'voiceover.wav', params=query).headers['content-type'] == 'audio/wav'
        assert client.get(target + 'voiced-videos.zip', params=query).headers['content-type'] == 'application/zip'
        assert client.get(target + 'state.json', params=query).status_code == 404
    (root / 'V001-voiced.mp4').write_bytes(b'tampered')
    assert client.get(url + '/' + batch['id'] + '/render/files/V001-voiced.mp4', params=query).status_code == 404


def test_range_hashes_only_requested_output_and_keeps_per_request_integrity(context, monkeypatch):
    (_, _, _, _, url, query, batch), root, _ = completed_outputs(context, monkeypatch)
    client = context[0]
    expected = root / 'V001-voiced.mp4'
    hashes = []
    original = service.file_hash
    def audited_hash(path):
        hashes.append(Path(path))
        return original(path)
    with monkeypatch.context() as patch:
        patch.setattr(service, 'file_hash', audited_hash)
        patch.setattr(voiced_batches, 'get', lambda *args: pytest.fail('Range must not validate current batch dependencies'))
        patch.setattr(api.audio_timeline, 'load', lambda *args: pytest.fail('Range must not read current audio'))
        for span, content in [('bytes=0-3', b'0123'), ('bytes=4-7', b'4567')]:
            response = client.get(url + '/' + batch['id'] + '/render/files/V001-voiced.mp4', params=query, headers={'Range': span})
            assert response.status_code == 206 and response.content == content
        assert hashes == [expected, expected]
    # Damage elsewhere is a batch-status issue, not a reason to reread the ZIP
    # for every byte range of a separately verified completed video.
    (root / 'voiced-videos.zip').write_bytes(b'broken zip')
    assert client.get(url + '/' + batch['id'] + '/render', params=query).json()['status'] == 'failed'
    assert client.get(url + '/' + batch['id'] + '/files/V001-voiced.mp4', params=query).status_code == 200


def test_stale_history_downloadable_but_current_generation_still_blocked(context, monkeypatch):
    (_, _, _, signature, url, query, batch), root, _ = completed_outputs(context, monkeypatch)
    client = context[0]
    signature['signature'] = 'f' * 64
    state = client.get(url + '/' + batch['id'] + '/render', params=query).json()
    assert state['stale'] and state['status'] == 'ready'
    assert client.post(url + '/' + batch['id'] + '/render', params=query, json={}).status_code == 409
    assert client.get(url + '/' + batch['id'] + '/render/files/V001-voiced.mp4', params=query).status_code == 200


def test_download_enforces_persisted_owner_run_and_completed_output_allowlist(context, monkeypatch):
    (identifier, _, _, _, url, query, batch), root, _ = completed_outputs(context, monkeypatch)
    client = context[0]
    video = url + '/' + batch['id'] + '/files/V001-voiced.mp4'
    assert client.get(video, params={'product_id': 'foreign'}).status_code == 409
    batchfile = voiced_batches.folder(identifier) / (batch['id'] + '.json')
    original = batchfile.read_bytes()
    changed = json.loads(original)
    changed['product_id'] = 'foreign'
    service.atomic_json(batchfile, changed)
    assert client.get(video, params=query).status_code == 409
    batchfile.write_bytes(original)
    service.atomic_json(root / 'request.json', {'run_id': 'different-run', 'batch_id': batch['id']})
    assert client.get(video, params=query).status_code == 404
    service.atomic_json(root / 'request.json', {'run_id': 'completed-run', 'batch_id': 'f' * 32})
    assert client.get(video, params=query).status_code == 404
    service.atomic_json(root / 'request.json', {'run_id': 'completed-run', 'batch_id': batch['id']})
    state = json.loads((root / 'status.json').read_text(encoding='utf-8'))
    state.update(status='running', outputs=[])
    service.atomic_json(root / 'status.json', state)
    assert client.get(video, params=query).status_code == 404
    assert client.get(url + '/' + batch['id'] + '/files/voiced-videos.zip', params=query).status_code == 404
    state['outputs'] = [{'name': 'V001-voiced.mp4', 'id': 'V001', 'sha256': service.file_hash(root / 'V001-voiced.mp4')}]
    service.atomic_json(root / 'status.json', state)
    assert client.get(video, params=query).status_code == 200
    assert client.get(url + '/' + batch['id'] + '/files/voiced-videos.zip', params=query).status_code == 404


def test_reviewer_viewer_anonymous_permissions(context, monkeypatch):
    _, _, options, _, url, query, batch = generated(context, monkeypatch)
    client = context[0]
    for role in ('reviewer', 'viewer'):
        assert client.post('/api/users', json={'name': role, 'password': PASSWORD, 'role': role}).status_code == 200
    assert client.post('/api/login', json={'name': 'reviewer', 'password': PASSWORD}).status_code == 200
    assert client.get(url, params=query).status_code == 200
    assert client.post(url, params=query, json=options).status_code == 200
    assert client.get(url + '/' + batch['id'] + '/render', params=query).status_code == 200
    for suffix in ('/render', '/cancel', '/render/cancel'):
        assert client.post(url + '/' + batch['id'] + suffix, params=query, json={}).status_code == 403
    assert client.post('/api/login', json={'name': 'viewer', 'password': PASSWORD}).status_code == 200
    for suffix in ('', '/' + batch['id'], '/' + batch['id'] + '/render', '/' + batch['id'] + '/render/files/voiceover.wav'):
        assert client.get(url + suffix, params=query).status_code == 403
    assert client.post(url, params=query, json=options).status_code == 403
    client.cookies.clear()
    assert client.get(url, params=query).status_code == 401


def test_application_startup_recovers_interrupted_voiced_export(context, monkeypatch):
    identifier, _, _, _, _, _, batch = generated(context, monkeypatch)
    root = voiced_render.folder(identifier, batch['id'])
    service.atomic_json(root / 'status.json', {'status': 'running', 'run_id': 'interrupted', 'outputs': []})
    with TestClient(api.app, base_url='http://127.0.0.1'):
        state = json.loads((root / 'status.json').read_text(encoding='utf-8'))
        assert state['status'] == 'failed' and state['run_id'] == 'interrupted'
