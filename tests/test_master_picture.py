import copy
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from workbench import master_picture as picture
from workbench import master_structure, master_workspace, material_plan, production, service

ID = 'ae2d07a1-02f0-5a19-b650-45125b12a9d5'
PRODUCT = 'rec2893Bk7mG0T'
MATERIAL = 'a' * 32


@pytest.fixture
def env(tmp_path, monkeypatch):
    data = tmp_path / 'data'
    root = data / 'framework-production' / ID
    root.mkdir(parents=True)
    original = data / 'intake' / ('b' * 32)
    original.mkdir(parents=True)
    (original / 'source.video').write_bytes(b'original reference')
    document = {'segments': [{'script_zh': str(i), 'script_th': 'ไทย', 'start': i, 'end': i + 1}
                             for i in range(7)]}
    state = {'id': ID, 'product_id': PRODUCT, 'document': document}
    (root / 'state.json').write_text(json.dumps(state), encoding='utf-8')
    (root / 'voiceover.wav').write_bytes(b'unchanged narration')
    (root / 'material-plan.json').write_text('{"revision":11,"candidates":94}', encoding='utf-8')
    assets = {}
    for i in range(1, 4):
        key = str(i) * 32
        media = data / (key + '.mp4')
        media.write_bytes(('source-' + str(i)).encode())
        assets[key] = {'id': key, 'product_id': MATERIAL, 'source_id': str(i + 3) * 32,
                       'path': str(media), 'sha256': service.file_hash(media), 'revision': 1,
                       'status': 'pending', 'quality': 'ok', 'actual_duration': 10.0,
                       'start': 60.0, 'end': 70.0}
    lengths = [113314, 103654, 169042, 125615, 120001, 132261, 199135]
    ids = ['S001', 'S002', 'S003', 'S010', 'S018', 'S020', 'S022']
    cursor, slots = 0, []
    for key, count in zip(ids, lengths):
        if key == 'S010':
            cursor = 652800
        slots.append({'id': key, 'master_start_sample': cursor, 'master_end_sample': cursor + count,
                      'master_start': cursor / 32000, 'master_end': (cursor + count) / 32000,
                      'reference_start': 20.4 if key not in ids[:3] else cursor / 32000,
                      'reference_end': 22.4 if key not in ids[:3] else (cursor + count) / 32000,
                      'mode': 'locked' if key in ids[:3] else 'review', 'confirmed': False,
                      'zh': key, 'th': 'ไทย'})
        cursor += count
    reference = {'available': True, 'intake_id': 'b' * 32,
                 'sha256': service.file_hash(original / 'source.video'), 'duration': 97.733333333,
                 'url': '/api/browser/intake/' + 'b' * 32 + '/media?product_id=' + PRODUCT}
    group = {'id': 'G001', 'slot_ids': ids[:3], 'mode': 'locked', 'reference_start': 0,
             'reference_end': 20.4, 'reason': '已确认完整剧情'}
    base = {'production_id': ID, 'product_id': PRODUCT, 'document_digest': material_plan.fingerprint(document),
            'audio_signature': 'd' * 64, 'audio': {'ready': True},
            'master_audio': {'ready': True, 'signature': 'e' * 64, 'total_samples': cursor},
            'master_structure': {'saved': True, 'revision': 1, 'stale': False, 'signature': 'e' * 64,
                                 'picture_groups': [group], 'insertions': []},
            'reference': reference, 'policy': {'saved': False, 'revision': 0, 'stale': False},
            'slots': slots, 'history': {'items': [{'id': 'old', 'ready': True}]},
            'render_ready': False, 'batch_generation': {'blocked': True}}
    service.atomic_json(root / 'master-structure.json', {
        'schema': 1, 'production_id': ID, 'product_id': PRODUCT, 'revision': 1,
        'document_digest': base['document_digest'], 'audio_signature': base['audio_signature'],
        'reference': {k: reference[k] for k in ('intake_id', 'sha256', 'duration')},
        'insertions': [], 'picture_groups': [group]})
    def read(identifier, product):
        if identifier != ID or product != PRODUCT:
            raise service.DomainError('任务不属于该产品', 409)
        return copy.deepcopy(state)
    monkeypatch.setattr(production, 'read', read)
    monkeypatch.setattr(production, 'folder', lambda identifier: data / 'framework-production' / identifier)
    monkeypatch.setattr(service, 'settings', lambda: {'data': data})
    monkeypatch.setattr(picture.product_browser, 'association', lambda product: {'id': MATERIAL})
    monkeypatch.setattr(master_workspace, 'get', lambda *args: copy.deepcopy(base))
    monkeypatch.setattr(master_structure, 'enrich', lambda identifier, product, value: value)
    monkeypatch.setattr(picture.framework_intake, 'folder', lambda identifier: original)
    monkeypatch.setattr(picture.db, 'rows', lambda sql, params: [copy.deepcopy(assets[params[0]])]
                        if params[0] in assets else [])
    return {'root': root, 'data': data, 'base': base, 'assets': assets, 'state': state, 'original': original}


def asset(env, number=1, start=.4, end=1.4):
    value = env['assets'][str(number) * 32]
    return {'kind': 'asset', 'asset_id': value['id'], 'asset_sha256': value['sha256'], 'start': start, 'end': end}


def body(env, slots=None, revision=0):
    return {'revision': revision, 'document_digest': env['base']['document_digest'],
            'audio_signature': env['base']['audio_signature'], 'master_signature': 'e' * 64,
            'slots': slots if slots is not None else [{'id': 'S018', 'clips': [asset(env)], 'note': 'AI核对品牌展示'}]}


def slot(result, identifier):
    return next(value for value in result['slots'] if value['id'] == identifier)


def test_unsaved_and_enrich_never_write_plan_or_mutate_base(env):
    before = {p.name: p.read_bytes() for p in env['root'].iterdir()}
    original = copy.deepcopy(env['base'])
    result = picture.get(ID, PRODUCT)
    assert not result['saved'] and result['revision'] == 0
    assert not result['ready'] and not result['render_ready'] and result['partial']
    assert slot(result, 'S001')['status'] == 'locked'
    assert slot(result, 'S018')['status'] == 'unassigned'
    enriched = picture.enrich(ID, PRODUCT, env['base'])
    assert env['base'] == original
    assert enriched['history'] == original['history'] and enriched['batch_generation']['blocked']
    assert not enriched['slots'][4]['picture_plan']['applied']
    assert {p.name: p.read_bytes() for p in env['root'].iterdir()} == before


def test_partial_three_slots_have_exact_axis_pending_and_explicit_gaps(env):
    before = {p.name: p.read_bytes() for p in env['root'].iterdir()}
    lengths = {s['id']: s['master_end'] - s['master_start'] for s in env['base']['slots']}
    selections = [{'id': key, 'clips': [asset(env, i, .4, .4 + lengths[key])], 'note': 'AI已检查画面'}
                  for i, key in enumerate(('S010', 'S018', 'S020'), 1)]
    saved = picture.save(ID, PRODUCT, body(env, selections), 'ai:codex')
    assert saved['assigned_slots'] == ['S010', 'S018', 'S020'] and not saved['stale']
    assert not saved['ready'] and not saved['render_ready'] and not saved['reviewed']
    for key in saved['assigned_slots']:
        row = slot(saved, key)
        real = next(s for s in env['base']['slots'] if s['id'] == key)
        assert row['applied'] and row['selected_by'] == 'ai:codex' and not row['reviewed']
        clip, = row['segments']
        assert clip['pending_review'] and clip['asset_status'] == 'pending'
        assert clip['start_sample'] == real['master_start_sample']
        assert clip['end_sample'] == real['master_end_sample']
        assert clip['url'].startswith('/api/media/') and clip['playback_rate'] == 1
        assert clip['start_frame'] == picture.frame(clip['start_sample'])
    assert slot(saved, 'S022')['status'] == 'unassigned'
    assert all(p.read_bytes() == before[p.name] for p in env['root'].iterdir() if p.name in before)
    with pytest.raises(service.DomainError, match='母版包含'):
        master_workspace.ensure_batch_generation_allowed(ID, PRODUCT)
    # An intentional partial range preserves the remaining uncovered time.
    replacement = picture.save(ID, PRODUCT, body(env, revision=1), 'ai:codex')
    parts = slot(replacement, 'S018')['segments']
    assert [c['kind'] for c in parts] == ['asset', 'gap']
    assert parts[0]['end_sample'] == parts[1]['start_sample']
    assert parts[1]['url'] is None and parts[1]['source_start'] is None
    assert slot(replacement, 'S010')['status'] == 'unassigned'


def test_multiple_asset_and_reference_ranges_are_sequential_with_real_gap(env):
    clips = [asset(env, 1, 0, 1), asset(env, 1, 1, 2), {'kind': 'reference', 'start': 30, 'end': 31}]
    result = picture.save(ID, PRODUCT, body(env, [{'id': 'S018', 'clips': clips}]), 'ai:codex')
    parts = slot(result, 'S018')['segments']
    assert [x['kind'] for x in parts] == ['asset', 'asset', 'reference', 'gap']
    assert all(a['end_sample'] == b['start_sample'] for a, b in zip(parts, parts[1:]))
    assert parts[2]['url'] == env['base']['reference']['url']
    assert parts[2]['source_start'] == 30 and parts[2]['source_end'] == 31
    assert parts[-1]['end_sample'] == env['base']['slots'][4]['master_end_sample']


@pytest.mark.parametrize('key', ['S001', 'S002', 'S003'])
def test_group_cannot_be_overwritten_even_by_reference_or_same_content(env, key):
    for clip in (asset(env), {'kind': 'reference', 'start': 0, 'end': 1}):
        with pytest.raises(service.DomainError, match='剧情组'):
            picture.save(ID, PRODUCT, body(env, [{'id': key, 'clips': [clip]}]), 'ai:codex')
    assert not picture.path(ID).exists()


def test_other_confirmed_locks_and_protected_reference_ranges(env):
    env['base']['slots'][4].update(confirmed=True, mode='locked')
    with pytest.raises(service.DomainError, match='已确认保留'):
        picture.save(ID, PRODUCT, body(env), 'ai:codex')
    env['base']['slots'][4].update(confirmed=False, mode='review')
    for bounds in ((1, 2), (20, 21)):
        with pytest.raises(service.DomainError, match='已保留剧情'):
            picture.save(ID, PRODUCT, body(env, [{'id': 'S018', 'clips': [
                {'kind': 'reference', 'start': bounds[0], 'end': bounds[1]}]}]), 'ai:codex')


@pytest.mark.parametrize('change', ['sha', 'missing', 'bytes', 'product', 'rejected', 'quality', 'revision'])
def test_selected_asset_changes_are_stale_and_never_silent_reference_fallback(env, change):
    picture.save(ID, PRODUCT, body(env), 'ai:codex')
    current = env['assets']['1' * 32]
    if change == 'missing':
        from pathlib import Path
        Path(current['path']).unlink()
    elif change == 'bytes':
        from pathlib import Path
        Path(current['path']).write_bytes(b'source-X')
    elif change == 'sha': current['sha256'] = 'f' * 64
    elif change == 'product': current['product_id'] = 'foreign'
    elif change == 'rejected': current['status'] = 'rejected'
    elif change == 'quality': current['quality'] = 'duration_exception'
    elif change == 'revision': current['revision'] += 1
    result = picture.get(ID, PRODUCT)
    assert result['stale'] and result['stale_reasons']
    row = slot(result, 'S018')
    assert row['status'] == 'stale' and not row['applied'] and row['segments'] == []
    assert slot(result, 'S022')['status'] == 'unassigned'


@pytest.mark.parametrize('change', ['audio', 'master', 'reference', 'unavailable'])
def test_dependency_changes_never_retime_saved_picture_silently(env, change):
    picture.save(ID, PRODUCT, body(env), 'ai:codex')
    if change == 'audio': env['base']['audio_signature'] = 'f' * 64
    elif change == 'master': env['base']['master_structure']['signature'] = 'f' * 64
    elif change == 'reference': env['base']['reference']['sha256'] = 'f' * 64
    else: env['base']['master_audio']['ready'] = False
    result = picture.get(ID, PRODUCT)
    assert result['stale'] and slot(result, 'S018')['status'] == 'stale'


def test_unrelated_policy_notes_and_noop_save_do_not_stale_selected_footage(env):
    saved = picture.save(ID, PRODUCT, body(env), 'ai:codex')
    env['base']['policy'].update(revision=7, saved=True, slots=[
        {'id': 'S022', 'mode': 'locked', 'note': '无关段的标记与备注'}])
    env['base']['slots'][-1].update(confirmed=True, mode='locked', note='another note')
    current = picture.get(ID, PRODUCT)
    assert not current['stale'] and current['signature'] == saved['signature']
    assert slot(current, 'S018')['applied']
    # A real lock on the selected slot must invalidate its replacement immediately.
    env['base']['slots'][4].update(confirmed=True, mode='locked')
    locked = picture.get(ID, PRODUCT)
    assert locked['stale'] and slot(locked, 'S018')['status'] == 'stale'


def test_doc_changed_after_base_or_wrong_owner_rejected(env):
    with pytest.raises(service.DomainError, match='不属于'):
        picture.get(ID, 'wrong')
    foreign = copy.deepcopy(env['base'])
    foreign['product_id'] = 'wrong'
    with pytest.raises(service.DomainError, match='不属于'):
        picture.enrich(ID, PRODUCT, foreign)
    env['state']['document']['segments'][0]['script_zh'] = 'changed'
    with pytest.raises(service.DomainError, match='文案已变化'):
        picture.get(ID, PRODUCT)


def test_reference_sha_stale_and_reference_shorter_than_voice_is_gap(env):
    value = body(env, [{'id': 'S018', 'clips': [{'kind': 'reference', 'start': 97, 'end': 97.5}]}])
    result = picture.save(ID, PRODUCT, value, 'ai:codex')
    assert [x['kind'] for x in slot(result, 'S018')['segments']] == ['reference', 'gap']
    (env['original'] / 'source.video').write_bytes(b'modified reference')
    assert picture.get(ID, PRODUCT)['stale']


@pytest.mark.parametrize('bad_clip', [
    {'kind': 'asset', 'asset_id': '1' * 32, 'asset_sha256': 'f' * 64, 'start': 0, 'end': 1},
    {'kind': 'reference', 'start': 97, 'end': 98},
    {'kind': 'reference', 'start': -1, 'end': 1},
    {'kind': 'reference', 'start': float('nan'), 'end': 1},
    {'kind': 'reference', 'start': 30, 'end': float('inf')},
    {'kind': 'reference', 'start': True, 'end': 31},
    {'kind': 'reference', 'start': 30, 'end': 31, 'url': 'https://elsewhere.test/video'},
])
def test_invalid_media_ranges_hashes_and_arbitrary_urls_rejected_without_write(env, bad_clip):
    with pytest.raises(service.DomainError):
        picture.save(ID, PRODUCT, body(env, [{'id': 'S018', 'clips': [bad_clip]}]), 'ai:codex')
    assert not picture.path(ID).exists()


def test_asset_range_overflow_slot_overflow_and_repeats_rejected(env):
    samples = [
        [asset(env, start=9, end=11)],
        [asset(env, start=0, end=4)],
        [asset(env, start=0, end=1), asset(env, start=.5, end=1.5)],
    ]
    for clips in samples:
        with pytest.raises(service.DomainError):
            picture.save(ID, PRODUCT, body(env, [{'id': 'S018', 'clips': clips}]), 'ai:codex')
    selected = [{'id': 'S018', 'clips': [asset(env)]}, {'id': 'S020', 'clips': [asset(env)]}]
    with pytest.raises(service.DomainError, match='重复'):
        picture.save(ID, PRODUCT, body(env, selected), 'ai:codex')


def test_overlapping_different_cut_assets_from_same_source_rejected(env):
    a, b = env['assets']['1' * 32], env['assets']['2' * 32]
    b['source_id'], b['start'] = a['source_id'], a['start'] + .5
    with pytest.raises(service.DomainError, match='重叠'):
        picture.save(ID, PRODUCT, body(env, [{'id': 'S018', 'clips': [
            asset(env, 1, 0, 1), asset(env, 2, 0, 1)]}]), 'ai:codex')


def test_disjoint_source_ranges_may_be_reordered_without_repeating_footage(env):
    selections = [{'id': 'S018', 'clips': [asset(env, 1, 4, 5), asset(env, 1, 2, 3)]},
                  {'id': 'S020', 'clips': [asset(env, 1, 0, 1)]}]
    result = picture.save(ID, PRODUCT, body(env, selections), 'ai:codex')
    assert not result['stale']
    assert [s['source_start'] for s in slot(result, 'S018')['segments'] if s['kind'] == 'asset'] == [4, 2]
    assert slot(result, 'S020')['segments'][0]['source_start'] == 0


def test_version_conflict_two_threads_and_explicit_clear(env):
    barrier = threading.Barrier(2)
    def attempt():
        barrier.wait()
        try:
            return picture.save(ID, PRODUCT, body(env), 'ai:codex')['revision']
        except service.DomainError as error:
            return error.status
    with ThreadPoolExecutor(max_workers=2) as pool:
        answers = list(pool.map(lambda _: attempt(), range(2)))
    assert sorted(answers) == [1, 409]
    result = picture.save(ID, PRODUCT, body(env, [], 1), 'ai:codex')
    assert result['revision'] == 2 and result['assigned_slots'] == [] and not result['stale']
    assert slot(result, 'S018')['status'] == 'unassigned'


def test_shape_size_corruption_and_binding_errors_do_not_overwrite(env):
    for change in ({'revision': True}, {'master_signature': 'e' * 24}, {'slots': [{}]},
                   {'slots': [{'id': 'S018', 'clips': [asset(env)], 'note': 'a' * 1001}]},
                   {'slots': [{'id': 'S018', 'clips': [asset(env)]}] * 201},
                   {'unexpected': True}):
        with pytest.raises(service.DomainError):
            picture.save(ID, PRODUCT, body(env) | change, 'ai:codex')
    with pytest.raises(service.DomainError, match='已变化'):
        picture.save(ID, PRODUCT, body(env) | {'audio_signature': 'f' * 64}, 'ai:codex')
    picture.save(ID, PRODUCT, body(env), 'ai:codex')
    target = picture.path(ID)
    record = json.loads(target.read_text(encoding='utf-8'))
    record['actor'] = 'pretend-human'
    service.atomic_json(target, record)
    before = target.read_bytes()
    with pytest.raises(service.DomainError, match='无效'):
        picture.save(ID, PRODUCT, body(env, revision=1), 'ai:codex')
    assert target.read_bytes() == before


def test_sample_floor_and_cumulative_frame_boundaries_never_round_up_source(env):
    value = body(env, [{'id': 'S018', 'clips': [asset(env, start=0, end=1.00002)]}])
    result = picture.save(ID, PRODUCT, value, 'ai:codex')
    chosen, gap = slot(result, 'S018')['segments']
    assert chosen['end_sample'] - chosen['start_sample'] == 32000
    assert chosen['source_end'] == 1 and chosen['source_end'] <= 1.00002
    assert chosen['end_frame'] == gap['start_frame']
    assert chosen['end_sample'] == gap['start_sample']


def test_picture_api_boundary_reference_optional_fields_and_existing_master_enrichment(env, monkeypatch):
    from fastapi.testclient import TestClient
    from workbench import settings as setting_module
    config = {'data': env['data'], 'allowed_hosts': ['127.0.0.1', 'localhost'], 'local_no_auth': False}
    monkeypatch.setattr(setting_module, 'settings', lambda: config)
    from workbench import api
    monkeypatch.setattr(api, 'settings', lambda: config)
    api.app.dependency_overrides[api.current_user] = lambda: {'id': 'ai:codex', 'role': 'reviewer'}
    # Match the existing suite and its import-time TrustedHostMiddleware config.
    client = TestClient(api.app, base_url='http://127.0.0.1')  # No lifespan/worker.
    url = f'/api/browser/production/{ID}/master/pictures'
    params = {'product_id': PRODUCT}
    try:
        data = body(env, [{'id': 'S018', 'clips': [{'kind': 'reference', 'start': 30, 'end': 31}]}])
        assert client.put(url, params=params, json=data).status_code == 403
        assert client.put(url, params=params, json=data,
                          headers={'X-Workbench': '1', 'Origin': 'https://foreign.test'}).status_code == 403
        response = client.put(url, params=params, json=data, headers={'X-Workbench': '1'})
        assert response.status_code == 200, response.text
        assert slot(response.json(), 'S018')['segments'][0]['kind'] == 'reference'
        assert not response.json()['ready']
        assert client.put(url, params=params, json=data, headers={'X-Workbench': '1'}).status_code == 409
        current = client.get(f'/api/browser/production/{ID}/master', params=params)
        assert current.status_code == 200, current.text
        assert current.json()['slots'][4]['picture_plan']['applied']
        assert current.json()['batch_generation']['blocked']
        assert client.get(url, params={'product_id': 'foreign'}).status_code == 409
        api.app.dependency_overrides[api.current_user] = lambda: {'id': 'viewer', 'role': 'viewer'}
        assert client.get(url, params=params).status_code == 403
        assert client.put(url, params=params, json=data, headers={'X-Workbench': '1'}).status_code == 403
    finally:
        api.app.dependency_overrides.clear()
        client.close()
