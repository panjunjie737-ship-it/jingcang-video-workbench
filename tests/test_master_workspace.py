import json
from array import array
from concurrent.futures import ThreadPoolExecutor
import threading
import wave

import pytest

from test_workbench import context, PASSWORD
from test_voiced_batches import arranged
from workbench import audio_timeline, framework_intake, master_workspace as master
from workbench import production, service, voiced_batches


def setup_master(context, monkeypatch):
    identifier, product, options, signature, audio = arranged(context, monkeypatch, count=1)
    root = production.folder(identifier)
    state = production.read(identifier, product)
    intake_id = 'a' * 32
    state['document']['source_note'] = '原视频；提取任务 ' + intake_id
    for i, row in enumerate(state['document']['segments']):
        row.update(start=i * 3, end=i * 3 + 2, script_original='Original ' + str(i),
                   material_description='角色对话剧情' if i < 3 else '清洁演示')
    production.write(state)
    source = framework_intake.folder(intake_id)
    source.mkdir(parents=True)
    (source / 'source.video').write_bytes(b'reference-video')
    service.atomic_json(source / 'state.json', {'id': intake_id, 'product_id': product, 'status': 'ready',
                                             'duration': 20, 'sha256': 'd' * 64})
    monkeypatch.setattr(master, 'video_duration', lambda source: 20.0)
    pcm = array('h', [0, 8192, -16384, 32767] * (audio['total_samples'] // 4))
    with wave.open(str(root / 'voiceover.wav'), 'wb') as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(32000)
        out.writeframes(pcm.tobytes())
    return identifier, product, options, signature, audio, root


def body_for(result, mode='locked'):
    return {'revision': result['policy']['revision'], 'document_digest': result['document_digest'],
            'audio_signature': result['audio_signature'],
            'slots': [{'id': s['id'], 'mode': mode, 'note': '人工确认'} for s in result['slots']]}


def test_master_get_real_waveform_reference_gaps_and_never_writes(context, monkeypatch):
    identifier, product, _, _, audio, root = setup_master(context, monkeypatch)
    before = {p.name: p.read_bytes() for p in root.iterdir() if p.is_file()}
    result = master.get(identifier, product)
    after = {p.name: p.read_bytes() for p in root.iterdir() if p.is_file()}
    assert before == after and not master.path(identifier).exists()
    assert result['audio']['ready'] and result['audio']['duration'] == audio['total_samples'] / 32000
    assert len(result['audio']['waveform']) == 512
    assert all(.9999 < peak < 1 for peak in result['audio']['waveform'])
    assert result['reference']['available'] and '/intake/' in result['reference']['url']
    assert result['policy']['revision'] == 0 and not result['policy']['saved']
    assert all(s['mode'] == 'review' and not s['confirmed'] for s in result['slots'])
    assert [s['suggested_mode'] for s in result['slots'][:3]] == ['locked'] * 3
    slot = result['slots'][1]
    assert slot['start'] == 3.5 and slot['end'] == 7
    assert slot['reference_start'] == 3 and slot['reference_end'] == 5
    assert slot['covered_duration'] == 2 and slot['gap_duration'] == 1.5
    assert slot['playback_rate'] == 1 and slot['original'] == 'Original 1'
    assert result['summary']['gap_slots'] == 6 and result['summary']['gap_seconds'] == 9
    assert result['history']['scope'] == 'historical_comparison'
    assert not result['render_ready'] and not result['final_video']


def test_explicit_reference_binding_restores_missing_source_without_mutating_document(context, monkeypatch):
    identifier, product, _, _, _, root = setup_master(context, monkeypatch)
    state = production.read(identifier, product)
    state['document']['source_note'] = '普通框架备注'
    production.write(state)
    before_document = json.loads(json.dumps(state['document']))
    assert not master.get(identifier, product)['reference']['available']
    result = production.bind_reference(identifier, product, 'a' * 32, 0, context[2])
    assert result['reference'] == {'intake_id': 'a' * 32}
    rebound = production.read(identifier, product)
    assert rebound['document'] == before_document
    assert rebound['source_intake_id'] == 'a' * 32 and rebound['reference_revision'] == 1
    assert master.get(identifier, product)['reference']['available']
    with pytest.raises(service.DomainError, match='其他页面'):
        production.bind_reference(identifier, product, 'a' * 32, 0, context[2])


def test_reference_binding_api_rejects_foreign_intake_and_preserves_csrf(context, monkeypatch):
    identifier, product, _, _, _, _ = setup_master(context, monkeypatch)
    client = context[0]
    url = '/api/browser/production/' + identifier + '/reference'
    query = {'product_id': product}
    body = {'intake_id': 'a' * 32, 'revision': 0}
    assert client.put(url, params=query, json=body, headers={'X-Workbench': ''}).status_code == 403
    assert client.put(url, params={'product_id': 'foreign'}, json=body).status_code == 409
    response = client.put(url, params=query, json=body)
    assert response.status_code == 200
    assert response.json()['reference']['available']
    assert response.json()['reference_revision'] == 1


def test_save_policy_optimistic_lock_audio_and_document_staleness(context, monkeypatch):
    identifier, product, _, signature, _, root = setup_master(context, monkeypatch)
    previous_state = (root / 'state.json').read_bytes()
    result = master.get(identifier, product)
    body = body_for(result)
    saved = master.save(identifier, product, body, context[2])
    assert saved['policy']['revision'] == 1 and saved['policy']['saved']
    assert all(s['mode'] == 'locked' and s['confirmed'] for s in saved['slots'])
    assert (root / 'state.json').read_bytes() == previous_state
    stored = json.loads(master.path(identifier).read_text(encoding='utf-8'))
    assert stored['slots'][1]['reference_start'] == 3 and stored['slots'][1]['order'] == 2
    with pytest.raises(service.DomainError, match='其他页面'):
        master.save(identifier, product, body, context[2])
    signature['signature'] = 'f' * 64
    stale = master.get(identifier, product)
    assert stale['stale'] and stale['policy']['stale']
    assert not any(s['confirmed'] for s in stale['slots'])
    assert any('口播' in reason for reason in stale['stale_reasons'])
    with pytest.raises(service.DomainError, match='版本已变化'):
        master.save(identifier, product, body | {'revision': 1}, context[2])
    state = production.read(identifier, product)
    state['document']['segments'][0]['start'] = .5
    production.write(state)
    assert any('文案' in r for r in master.get(identifier, product)['stale_reasons'])


def test_saved_policy_blocks_new_batches_but_history_is_readable(context, monkeypatch):
    identifier, product, options, _, _, _ = setup_master(context, monkeypatch)
    # Arrange reference fields without invalidating the test framework source mock.
    from workbench import material_plan
    # Bind the test's source-framework lookup to its updated reference metadata.
    monkeypatch.setattr(material_plan, 'context', lambda i, p: (production.read(i, p), __import__('workbench.product_browser', fromlist=['association']).association(p)))
    plan_path = material_plan.path(identifier)
    plan = json.loads(plan_path.read_text(encoding='utf-8'))
    plan['framework_digest'] = material_plan.fingerprint(production.read(identifier, product)['document'])
    service.atomic_json(plan_path, plan)
    historical = voiced_batches.generate(identifier, product, options, context[2])
    master.save(identifier, product, body_for(master.get(identifier, product)), context[2])
    assert master.get(identifier, product)['batch_generation']['blocked']
    with pytest.raises(service.DomainError, match='尚未接入'):
        voiced_batches.generate(identifier, product, options, context[2])
    assert voiced_batches.get(identifier, product, historical['id'])['id'] == historical['id']
    assert master.get(identifier, product)['history']['items'][0]['id'] == historical['id']


def test_unknown_reference_bounds_missing_source_and_no_audio_remain_honest(context, monkeypatch):
    identifier, product, _, _, _, root = setup_master(context, monkeypatch)
    state = production.read(identifier, product)
    state['document']['segments'][0].update(start=None, end=10)
    state['document']['segments'][1].update(start=19, end=25)
    production.write(state)
    result = master.get(identifier, product)
    assert result['slots'][0]['reference_start'] is None
    assert result['slots'][0]['covered_duration'] == 0
    assert result['slots'][0]['gap_duration'] == 3.5
    assert result['slots'][1]['reference_available_duration'] == 1
    assert result['slots'][1]['gap_duration'] == 2.5
    (framework_intake.folder('a' * 32) / 'source.video').unlink()
    assert all(s['gap_duration'] == 3.5 for s in master.get(identifier, product)['slots'])
    def unavailable(*args):
        raise service.DomainError('真实口播缺失', 409)
    monkeypatch.setattr(audio_timeline, 'load', unavailable)
    result = master.get(identifier, product)
    assert not result['audio']['ready'] and not result['audio']['waveform']
    assert all(s['start'] is None and s['gap_duration'] is None for s in result['slots'])
    assert not master.path(identifier).exists()


def test_concurrent_save_only_one_wins(context, monkeypatch):
    identifier, product, _, _, _, _ = setup_master(context, monkeypatch)
    body = body_for(master.get(identifier, product))
    barrier = threading.Barrier(2)
    def submit():
        barrier.wait()
        try:
            return master.save(identifier, product, body, context[2])['policy']['revision']
        except service.DomainError as error:
            return error.status
    with ThreadPoolExecutor(max_workers=2) as pool:
        values = list(pool.map(lambda _: submit(), range(2)))
    assert sorted(values) == [1, 409]


def test_master_api_permissions_ownership_csrf_and_input_limits(context, monkeypatch):
    identifier, product, _, _, _, _ = setup_master(context, monkeypatch)
    client = context[0]
    url = '/api/browser/production/' + identifier + '/master'
    query = {'product_id': product}
    response = client.get(url, params=query)
    assert response.status_code == 200
    body = body_for(response.json())
    assert client.get(url, params={'product_id': 'foreign'}).status_code == 409
    assert client.put(url, params={'product_id': 'foreign'}, json=body).status_code == 409
    assert client.put(url, params=query, json=body, headers={'X-Workbench': ''}).status_code == 403
    for change in ({'revision': -1}, {'revision': True}, {'revision': 1e99},
                   {'audio_signature': 'bad'}, {'document_digest': 'bad'}, {'slots': []},
                   {'slots': body['slots'] * 40},
                   {'slots': [dict(body['slots'][0], mode='loop')]},
                   {'slots': [dict(body['slots'][0], note='a' * 1001)]},
                   {'slots': [body['slots'][0], body['slots'][0]]}):
        assert client.put(url, params=query, json=body | change).status_code == 422
    for field in ('document_digest', 'audio_signature'):
        assert client.put(url, params=query, json=body | {field: 'f' * 64}).status_code == 409
    assert client.put(url, params=query, json=body).status_code == 200
    for role in ('reviewer', 'viewer'):
        assert client.post('/api/users', json={'name': role, 'password': PASSWORD, 'role': role}).status_code == 200
    assert client.post('/api/login', json={'name': 'reviewer', 'password': PASSWORD}).status_code == 200
    assert client.get(url, params=query).status_code == 200
    body['revision'] = 1
    assert client.put(url, params=query, json=body).status_code == 200
    assert client.post('/api/login', json={'name': 'viewer', 'password': PASSWORD}).status_code == 200
    assert client.get(url, params=query).status_code == 403
    assert client.put(url, params=query, json=body).status_code == 403
    client.cookies.clear()
    assert client.get(url, params=query).status_code == 401


def test_policy_persisted_ownership_corruption_and_reference_change(context, monkeypatch):
    identifier, product, options, _, _, _ = setup_master(context, monkeypatch)
    master.save(identifier, product, body_for(master.get(identifier, product)), context[2])
    target = master.path(identifier)
    policy = json.loads(target.read_text(encoding='utf-8'))
    service.atomic_json(target, policy | {'product_id': 'foreign'})
    with pytest.raises(service.DomainError, match='不属于'):
        master.get(identifier, product)
    with pytest.raises(service.DomainError, match='不属于'):
        voiced_batches.generate(identifier, product, options, context[2])
    service.atomic_json(target, policy)
    source = framework_intake.folder('a' * 32) / 'state.json'
    intake = json.loads(source.read_text(encoding='utf-8'))
    service.atomic_json(source, intake | {'sha256': 'f' * 64})
    assert any('原片' in r for r in master.get(identifier, product)['stale_reasons'])
    target.write_text('{bad', encoding='utf-8')
    with pytest.raises(service.DomainError, match='无效'):
        master.get(identifier, product)


def test_waveform_peak_signed_boundary_and_format_limits(tmp_path):
    assert not master.finite(float('nan')) and not master.finite(float('inf'))
    path = tmp_path / 'tiny.wav'
    with wave.open(str(path), 'wb') as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(32000)
        out.writeframes(array('h', [-32768, 0, 16384, 8192]).tobytes())
    assert master.peaks(path, 4, bins=2) == [1.0, .5]
    for count in (0, 32000 * 601, 3):
        with pytest.raises(service.DomainError):
            master.peaks(path, count)


def test_video_track_duration_cache_invalidates_on_source_change(tmp_path, monkeypatch):
    from types import SimpleNamespace
    path = tmp_path / 'source.video'
    path.write_bytes(b'video')
    calls = []
    def probe(*args, **kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=0, stdout=json.dumps({'streams': [{'duration_ts': 2932, 'time_base': '1/30', 'duration': '97.756009'}]}).encode())
    master._video_duration.cache_clear()
    monkeypatch.setattr(master.subprocess, 'run', probe)
    assert master.video_duration(path) == 2932 / 30
    assert master.video_duration(path) == 2932 / 30 and len(calls) == 1
    path.write_bytes(b'video-changed')
    assert master.video_duration(path) == 2932 / 30 and len(calls) == 2


def test_coverage_clamps_to_real_picture_track_not_container(context, monkeypatch):
    identifier, product, _, _, _, _ = setup_master(context, monkeypatch)
    monkeypatch.setattr(master, 'video_duration', lambda path: 16.75)
    result = master.get(identifier, product)
    assert result['reference']['duration'] == 16.75
    assert result['reference']['container_duration'] == 20
    assert result['slots'][-1]['reference_available_duration'] == 1.75
    assert result['slots'][-1]['gap_duration'] == 1.75


def test_saved_master_policy_preserves_completed_video_range_download(context, monkeypatch):
    from test_voiced_api import completed_outputs
    setup, _, _ = completed_outputs(context, monkeypatch)
    identifier, product, options, _, url, query, batch = setup
    _, audio_root, audio, _ = audio_timeline.load(identifier, product)
    with wave.open(str(audio_root / 'voiceover.wav'), 'wb') as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(32000)
        out.writeframes(b'\0\0' * audio['total_samples'])
    master.save(identifier, product, body_for(master.get(identifier, product), mode='review'), context[2])
    client = context[0]
    assert client.post(url, params=query, json=options).status_code == 409
    assert client.get(url + '/' + batch['id'], params=query).status_code == 200
    result = client.get(url + '/' + batch['id'] + '/files/V001-voiced.mp4', params=query, headers={'Range': 'bytes=0-3'})
    assert result.status_code == 206 and result.content == b'0123'
