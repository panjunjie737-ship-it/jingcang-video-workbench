"""Real purpose sidecars at the selection boundaries; all evidence is test-only.

The legacy allocation fixture is deliberately not used here. Source bytes and
catalog rows live in pytest tmp_path. Only video probing / the master timeline
are stubbed; load, validate, check_pool and check_clip remain the real code.
"""
import copy
import json

import pytest

from test_workbench import context, asset_fixture
from test_production import saved
from workbench import batch_plans as batches, batch_render, db, framework_intake
from workbench import master_picture, master_structure, master_workspace
from workbench import material_plan as materials, picture_usage, product_browser
from workbench import production, service, audio_timeline, voiced_batches, voiced_render


def observation(text):
    return {'status': 'observed', 'method': 'manual_video_review',
            'evidence': 'TEST FIXTURE ONLY: ' + text}


@pytest.fixture
def usage_env(context, monkeypatch):
    body = saved(monkeypatch, 2)
    identifier, product = body['request_id'], body['product_id']
    monkeypatch.setattr(product_browser, 'association',
                        lambda _: product_browser.materials(context[3]))
    intake_id = '8' * 32
    state = production.read(identifier, product)
    state['document']['source_note'] = '提取任务 ' + intake_id
    for i, row in enumerate(state['document']['segments']):
        row.update(start=i * 3, end=(i + 1) * 3,
                   material_description='同一砖缝连续刷洗动作')
    saved.body = copy.deepcopy(state['document'])
    production.write(state)
    ref_root = framework_intake.folder(intake_id)
    ref_root.mkdir(parents=True)
    reference_path = ref_root / 'source.video'
    reference_path.write_bytes(b'test-only-reference-bytes-not-real-video')
    ref = {'intake_id': intake_id, 'sha256': service.file_hash(reference_path),
           'duration': 6.0}
    service.atomic_json(ref_root / 'state.json',
                        {'id': intake_id, 'product_id': product, **ref})
    monkeypatch.setattr(master_workspace, 'video_duration', lambda _: 6.0)
    original = asset_fixture(context)
    assets = {}
    with db.transaction() as conn:
        conn.execute('DELETE FROM assets WHERE id=?', (original['id'],))
        for i, name in enumerate(('action_a', 'action_b', 'packshot'), 1):
            media = context[1]['data'] / (name + '.mp4')
            media.write_bytes(('test-only-' + name).encode())
            source_id = str(i + 1) * 64
            conn.execute('INSERT INTO sources VALUES(?,?,?,?,?,?)',
                         (source_id, str(media), name, str(media), media.stat().st_size, db.now()))
            asset = dict(original)
            asset.update(id=str(i) * 32, source_id=source_id, path=str(media),
                         sha256=service.file_hash(media), start=0, end=3,
                         actual_duration=3, status='approved' if name == 'packshot' else 'pending')
            conn.execute('INSERT INTO assets (' + ','.join('"'+k+'"' for k in asset) +
                         ') VALUES (' + ','.join('?' for _ in asset) + ')', list(asset.values()))
            assets[name] = asset
    plan = materials.get(identifier, product)
    request = {'revision': plan['revision'], 'framework_digest': plan['framework_digest'],
               'slots': [{'id': slot['id'], 'category': original['category'], 'asset_ids': []}
                         for slot in plan['slots']]}
    materials.save(identifier, product, request, context[2])
    binding = {'production_id': identifier, 'product_id': product,
               'material_product_id': context[3], 'framework_id': state['saved']['framework_id'],
               'document_digest': materials.fingerprint(state['document']), 'reference': ref,
               'audio_signature': None, 'master_signature': None}
    return dict(identifier=identifier, product=product, actor=context[2], assets=assets,
                binding=binding, reference_path=reference_path, context=context,
                root=production.folder(identifier), monkeypatch=monkeypatch)


def make_manifest(env, mapped=False):
    binding = copy.deepcopy(env['binding'])
    if mapped:
        binding.update(audio_signature='a' * 64, master_signature='b' * 64)
    slots = []
    for i in range(2):
        axis = {'target_start_sample': i * 96000 if mapped else None,
                'target_end_sample': (i + 1) * 96000 if mapped else None}
        span = {'reference_start': i * 3, 'reference_end': (i + 1) * 3,
                **axis, 'purpose': 'cleaning_action', 'object': 'tile_grout',
                'action': 'scrub', 'observation': observation('reference: grout brushing')}
        slots.append({'id': f'S{i+1:03d}', 'reference_start': i * 3,
                      'reference_end': (i + 1) * 3, **axis, 'subspans': [span]})
    candidates = []
    for name, asset in env['assets'].items():
        packshot = name == 'packshot'
        candidates.append({'kind': 'asset', 'asset_id': asset['id'],
            'asset_sha256': asset['sha256'], 'product_id': asset['product_id'],
            'source_id': asset['source_id'], 'start': 0, 'end': 3,
            'purpose': 'product_display' if packshot else 'cleaning_action',
            'object': 'bottle' if packshot else 'tile_grout',
            'action': 'show_label' if packshot else 'scrub',
            'observation': observation('bottle label' if packshot else 'grout brushing')})
    return {'schema': 1, 'binding': binding, 'slots': slots, 'candidates': candidates}


def write_manifest(env, record):
    record = copy.deepcopy(record)
    record.pop('signature', None)
    record['signature'] = picture_usage.digest(record)
    service.atomic_json(picture_usage.path(env['identifier']), record)
    return record


def select(env, entries):
    plan = materials.get(env['identifier'], env['product'])
    slots = []
    for i, entry in enumerate(entries):
        names, ranges = entry if isinstance(entry, tuple) else (entry, {})
        slots.append({'id': f'S{i+1:03d}', 'category': plan['slots'][i]['category'],
                      'asset_ids': [env['assets'][name]['id'] for name in names],
                      'ranges': {env['assets'][name]['id']: interval for name, interval in ranges.items()}})
    return materials.save(env['identifier'], env['product'],
        {'revision': plan['revision'], 'framework_digest': plan['framework_digest'], 'slots': slots},
        env['actor'])


def inspect(env):
    return batches.inspect(env['identifier'], env['product'])


def generate(env):
    plan = materials.get(env['identifier'], env['product'])
    return batches.generate(env['identifier'], env['product'],
        {'revision': plan['revision'], 'count': 1, 'seed': 7, 'minimum_difference': .4,
         'minimum_clip_seconds': 0, 'max_source_share': 1, 'avoid_adjacent_source': False}, env['actor'])


def test_missing_usage_keeps_manual_pool_preview_but_never_auto_fills(usage_env):
    env = usage_env
    plan = select(env, [['action_a'], []])
    before = materials.path(env['identifier']).read_bytes()
    asset_before = service.data_path(env['assets']['action_a']['path']).read_bytes()
    result = materials.propose(env['identifier'], env['product'])
    assert result['picture_usage']['status'] == 'missing'
    assert result['slots'][0]['asset_ids'] == plan['slots'][0]['asset_ids']
    assert result['slots'][1]['asset_ids'] == []
    current, owned, choices, gaps, excluded = inspect(env)
    assert current['usage_status'] == 'missing' and choices == [[], []]
    assert gaps == ['S001', 'S002'] and excluded[0]['code'] == 'usage_missing'
    assert env['assets']['action_a']['id'] in owned
    visible = materials.get(env['identifier'], env['product'])['slots'][0]['candidates'][0]
    assert visible['available'] and visible['video_url'].endswith(env['assets']['action_a']['id'])
    with pytest.raises(service.DomainError) as error:
        generate(env)
    assert error.value.status == 409
    assert materials.path(env['identifier']).read_bytes() == before
    assert service.data_path(env['assets']['action_a']['path']).read_bytes() == asset_before


def test_approved_packshot_cannot_replace_cleaning_action(usage_env):
    env = usage_env
    write_manifest(env, make_manifest(env))
    proposal = materials.propose(env['identifier'], env['product'])
    packshot_id = env['assets']['packshot']['id']
    assert proposal['picture_usage']['status'] == 'ready'
    assert all(packshot_id not in s['asset_ids'] for s in proposal['slots'])
    assert any(e['asset_id'] == packshot_id and e['code'] == 'purpose_mismatch'
               for e in proposal['excluded'])
    select(env, [['packshot'], ['action_b']])
    _, _, choices, gaps, excluded = inspect(env)
    assert choices == [[], [env['assets']['action_b']['id']]] and gaps == ['S001']
    assert excluded[0]['code'] == 'purpose_mismatch'
    with pytest.raises(service.DomainError):
        generate(env)
    assert db.rows('SELECT status FROM assets WHERE id=?', (packshot_id,))[0]['status'] == 'approved'
    assert db.rows('SELECT status FROM assets WHERE id=?', (env['assets']['action_b']['id'],))[0]['status'] == 'pending'


def test_malformed_sidecar_does_not_break_manual_history_or_fall_back_to_category(usage_env):
    env = usage_env
    select(env, [['action_a'], []])
    before = materials.path(env['identifier']).read_bytes()
    picture_usage.path(env['identifier']).write_text('{broken fixture json', 'utf-8')
    current = materials.get(env['identifier'], env['product'])
    assert current['picture_usage']['status'] == 'invalid'
    assert current['slots'][0]['asset_ids'] == [env['assets']['action_a']['id']]
    proposal = materials.propose(env['identifier'], env['product'])
    assert not proposal['slots'][1]['asset_ids']
    assert all(e['code'] == 'usage_invalid' for e in proposal['excluded'])
    with pytest.raises(service.DomainError):
        generate(env)
    assert materials.path(env['identifier']).read_bytes() == before


def test_only_observed_trim_allowed_and_cross_source_purpose_rejected(usage_env):
    env = usage_env
    record = make_manifest(env)
    first = record['candidates'][0]
    first['end'] = 1
    record['candidates'].append({**copy.deepcopy(first), 'start': 1, 'end': 3,
        'purpose': 'product_display', 'object': 'bottle', 'action': 'show_label'})
    write_manifest(env, record)
    select(env, [(['action_a'], {'action_a': {'start': .2, 'end': .9}}), ['action_b']])
    _, _, choices, gaps, _ = inspect(env)
    assert choices[0] == [env['assets']['action_a']['id']] and not gaps
    select(env, [(['action_a'], {'action_a': {'start': .2, 'end': 1.2}}), ['action_b']])
    _, _, choices, gaps, excluded = inspect(env)
    assert not choices[0] and gaps == ['S001']
    assert excluded[0]['code'] == 'source_range_mismatch'


def test_mixed_target_slot_never_filled_as_one_category(usage_env):
    env = usage_env
    record = make_manifest(env)
    first = record['slots'][0]['subspans'][0]
    first['reference_end'] = 1
    record['slots'][0]['subspans'].append({**copy.deepcopy(first), 'reference_start': 1,
        'reference_end': 3, 'purpose': 'product_display', 'object': 'bottle', 'action': 'show_label'})
    write_manifest(env, record)
    select(env, [['action_a'], ['action_b']])
    _, _, choices, gaps, excluded = inspect(env)
    assert not choices[0] and gaps == ['S001'] and excluded[0]['code'] == 'mixed_slot'


@pytest.mark.parametrize('changed', ['product', 'reference_sha', 'document'])
def test_foreign_or_stale_binding_denies_automatic_adoption(usage_env, changed):
    env = usage_env
    record = make_manifest(env)
    if changed == 'product':
        record['binding']['product_id'] = 'foreign-product'
    elif changed == 'reference_sha':
        record['binding']['reference']['sha256'] = 'f' * 64
    else:
        record['binding']['document_digest'] = 'f' * 64
    write_manifest(env, record)
    select(env, [['action_a'], ['action_b']])
    plan, _, choices, _, _ = inspect(env)
    assert plan['usage_status'] == 'stale' and choices == [[], []]
    with pytest.raises(service.DomainError):
        generate(env)


def test_changed_purpose_signature_stales_batch_without_rewriting_history(usage_env):
    env = usage_env
    record = write_manifest(env, make_manifest(env))
    select(env, [['action_a'], ['action_b']])
    batch = generate(env)
    assert batch['actual_count'] == 1 and not batch['stale']
    batch_path = batches.folder(env['identifier']) / (batch['id'] + '.json')
    before = batch_path.read_bytes()
    assert batch['usage_schema'] == 1 and batch['usage_signature'] == record['signature']
    assert batch['usage_snapshot'] == record
    record['slots'][0]['subspans'][0]['observation']['evidence'] += '; revised fixture evidence'
    updated = write_manifest(env, record)
    assert updated['signature'] != batch['usage_signature']
    old = batches.get(env['identifier'], env['product'], batch['id'])
    assert old['stale'] and batch_path.read_bytes() == before
    newer = generate(env)
    assert newer['id'] != batch['id'] and not newer['stale']
    assert batch_path.read_bytes() == before


def test_legacy_without_usage_is_readable_and_completed_files_remain_downloadable(usage_env):
    env = usage_env
    write_manifest(env, make_manifest(env))
    select(env, [['action_a'], ['action_b']])
    batch = generate(env)
    batch_path = batches.folder(env['identifier']) / (batch['id'] + '.json')
    record = json.loads(batch_path.read_text('utf-8'))
    for field in ('usage_schema', 'usage_signature', 'usage_snapshot'):
        record.pop(field)
    service.atomic_json(batch_path, record)
    before = batch_path.read_bytes()
    args = (env['identifier'], env['product'], batch['id'])
    historical = batches.get(*args)
    assert historical['stale'] and historical['id'] == batch['id']
    assert batches.listing(*args[:2])['items'][0]['id'] == batch['id']
    out = batch_render.folder(env['identifier'], batch['id'])
    out.mkdir(parents=True)
    for name in ('V001.mp4', 'picture-checks.zip', 'manifest.json'):
        (out / name).write_bytes(('test-only-completed-' + name).encode())
    service.atomic_json(out / 'status.json', {'status': 'ready', 'outputs': [{'name': 'V001.mp4'}]})
    assert batch_render.artifact(*args, 'V001.mp4').read_bytes() == b'test-only-completed-V001.mp4'
    with pytest.raises(service.DomainError) as error:
        batch_render.start(*args)
    assert error.value.status == 409
    assert batch_path.read_bytes() == before


def test_voiced_generation_freezes_usage_and_stale_history_does_not_bypass_guard(usage_env):
    env = usage_env
    record = write_manifest(env, make_manifest(env))
    select(env, [['action_a'], ['action_b']])
    audio = {'slots': [{'id': f'S{i+1:03d}', 'start': i * 2, 'end': (i + 1) * 2,
                       'start_sample': i * 64000, 'end_sample': (i + 1) * 64000}
                      for i in range(2)], 'total_samples': 128000,
             'audio_identity': 'a' * 64, 'audio_sha256': 'b' * 64,
             'audio_source': 'unit_test_samples', 'subtitle_hashes': {'zh': 'c' * 64, 'th': 'd' * 64}}
    env['monkeypatch'].setattr(audio_timeline, 'load', lambda i, p:
        (production.read(i, p), env['root'], audio, 'e' * 64))
    plan = materials.get(env['identifier'], env['product'])
    opts = {'revision': plan['revision'], 'count': 1, 'seed': 7, 'minimum_difference': .4,
            'minimum_clip_seconds': 1, 'max_source_share': 1,
            'avoid_adjacent_source': False, 'audio_signature': 'e' * 64}
    result = voiced_batches.generate(env['identifier'], env['product'], opts, env['actor'])
    assert result['actual_count'] == 1 and not result['stale']
    assert result['usage_signature'] == record['signature'] and result['usage_snapshot'] == record
    target = voiced_batches.folder(env['identifier']) / (result['id'] + '.json')
    before = target.read_bytes()
    record['slots'][0]['subspans'][0]['observation']['evidence'] += '; revised observation'
    write_manifest(env, record)
    args = (env['identifier'], env['product'], result['id'])
    assert voiced_batches.get(*args)['stale']
    assert target.read_bytes() == before
    with pytest.raises(service.DomainError):
        voiced_render.start(*args)
    picture_usage.path(env['identifier']).unlink()
    with pytest.raises(service.DomainError, match='用途'):
        voiced_batches.generate(env['identifier'], env['product'], opts, env['actor'])
    assert voiced_batches.get(*args)['stale'] and target.read_bytes() == before
    write_manifest(env, record)
    # A valid purpose sidecar must not bypass the existing saved-master gate.
    service.atomic_json(master_workspace.path(env['identifier']),
        {'schema': 1, 'production_id': env['identifier'], 'product_id': env['product'],
         'revision': 1, 'document_digest': env['binding']['document_digest'],
         'audio_signature': 'e' * 64, 'slots': [
             {'id': 'S001', 'mode': 'locked', 'note': 'unit test story protection'},
             {'id': 'S002', 'mode': 'replaceable', 'note': 'unit test'}]})
    with pytest.raises(service.DomainError, match='尚未接入'):
        voiced_batches.generate(env['identifier'], env['product'], opts, env['actor'])
    assert voiced_batches.get(*args)['id'] == result['id']
    assert target.read_bytes() == before


def master_base(env):
    state = production.read(env['identifier'], env['product'])
    ref = {**env['binding']['reference'], 'available': True, 'url': '/test-reference'}
    slots = [{'id': f'S{i+1:03d}', 'master_start_sample': i * 96000,
              'master_end_sample': (i + 1) * 96000, 'master_start': i * 3,
              'master_end': (i + 1) * 3, 'reference_start': i * 3,
              'reference_end': (i + 1) * 3, 'mode': 'review', 'confirmed': False,
              'zh': 'TEST', 'th': 'ทดสอบ'} for i in range(2)]
    base = {'production_id': env['identifier'], 'product_id': env['product'],
            'document_digest': materials.fingerprint(state['document']),
            'audio_signature': 'a' * 64, 'audio': {'ready': True},
            'master_audio': {'ready': True, 'signature': 'b' * 64, 'total_samples': 192000},
            'master_structure': {'saved': True, 'stale': False, 'signature': 'b' * 64,
                                 'picture_groups': [], 'insertions': []},
            'reference': ref, 'policy': {'saved': False, 'stale': False}, 'slots': slots}
    env['monkeypatch'].setattr(master_workspace, 'get', lambda *args: copy.deepcopy(base))
    env['monkeypatch'].setattr(master_structure, 'enrich', lambda i, p, value: value)
    return base


def test_master_new_known_wrong_picture_is_rejected_without_changing_saved_plan(usage_env):
    env = usage_env
    base = master_base(env)
    write_manifest(env, make_manifest(env, mapped=True))
    action, packshot = env['assets']['action_a'], env['assets']['packshot']
    def request(asset, revision):
        return {'revision': revision, 'document_digest': base['document_digest'],
            'audio_signature': base['audio_signature'], 'master_signature': 'b' * 64,
            'slots': [{'id': 'S001', 'clips': [{'kind': 'asset', 'asset_id': asset['id'],
                'asset_sha256': asset['sha256'], 'start': 0, 'end': 1}], 'note': 'TEST ONLY'}]}
    result = master_picture.save(env['identifier'], env['product'], request(action, 0), env['actor'])
    assert result['usage_check']['all_compatible'] and not result['usage_check']['content_approved']
    target = master_picture.path(env['identifier'])
    before = target.read_bytes()
    with pytest.raises(service.DomainError) as error:
        master_picture.save(env['identifier'], env['product'], request(packshot, 1), env['actor'])
    assert error.value.status == 409 and '用途' in str(error.value)
    assert target.read_bytes() == before
    assert db.rows('SELECT status FROM assets WHERE id=?', (action['id'],))[0]['status'] == 'pending'
