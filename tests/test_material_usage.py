import copy
import json
from pathlib import Path
import sys

sys.path.insert(0, 'G:/素材库工作台/tests')
from test_workbench import context
from test_picture_usage_integration import usage_env, make_manifest, write_manifest
from workbench import service, production, material_plan, picture_usage, db


def endpoint(env):
    return '/api/browser/production/'+env['identifier']+'/materials/usage'


def get(env):
    response = env['context'][0].get(endpoint(env), params={'product_id': env['product']})
    assert response.status_code == 200, response.text
    return response.json()


def observation(status='observed', purpose='skin_before'):
    return {'purpose': purpose, 'object': '眼周', 'action': '展示使用前状态',
            'status': status, 'evidence': 'TEST ONLY: inspected full reference interval, visible eye area'}


def body(view, target, identifier, value=None):
    result = {'target': target, 'id': identifier, 'context_digest': view['context_digest'],
              'expected_slot_signature': view['slot_signature'], 'expected_asset_signature': view['asset_signature'],
              'material_revision': view['material_revision'], 'observation': value or observation()}
    if target == 'asset':
        asset = next(a for a in view['assets'] if a['id'] == identifier)
        result.update(asset_revision=asset['revision'], asset_sha256=asset['sha256'])
    return result


def put(env, payload):
    return env['context'][0].put(endpoint(env), params={'product_id': env['product']}, json=payload)


def protected(env):
    return {'state': (env['root']/'state.json').read_bytes(),
            'plan': material_plan.path(env['identifier']).read_bytes(),
            'assets': db.rows('SELECT * FROM assets ORDER BY id'),
            'reviews': db.rows('SELECT * FROM review_events ORDER BY id')}


def test_missing_entry_get_is_read_only_and_reports_real_coverage(usage_env):
    env = usage_env
    before = protected(env)
    view = get(env)
    assert view['coverage']['total_slots'] == 2
    assert view['coverage']['observed_slots'] == 0
    assert not (env['root']/'material-slot-usage.json').exists()
    assert not picture_usage.path(env['identifier']).exists()
    assert view['writable'] is True
    assert before == protected(env)


def test_manual_evidence_enables_matching_pool_only_and_preserves_user_data(usage_env):
    env = usage_env
    before = protected(env)
    first = put(env, body(get(env), 'slot', 'S001'))
    assert first.status_code == 200, first.text
    asset = env['assets']['action_a']
    second = put(env, body(get(env), 'asset', asset['id']))
    assert second.status_code == 200, second.text
    view = second.json()
    assert view['coverage']['observed_slots'] == 1 and view['coverage']['observed_assets'] == 1
    result = material_plan.propose(env['identifier'], env['product'])
    assert result['slots'][0]['asset_ids'] == [asset['id']]
    assert not result['slots'][1]['asset_ids']
    state, material = material_plan.context(env['identifier'], env['product'])
    snapshot = material_plan.usage_snapshot(state, material)
    assert snapshot['status'] == 'ready'
    assert snapshot['record']['binding']['audio_signature'] is None
    assert snapshot['record']['slots'][0]['target_start_sample'] is None
    assert not picture_usage.path(env['identifier']).exists()
    assert before == protected(env)


def test_cas_rejects_stale_page_without_overwriting_evidence(usage_env):
    env = usage_env
    request = body(get(env), 'slot', 'S001')
    assert put(env, request).status_code == 200
    original = (env['root']/'material-slot-usage.json').read_bytes()
    request['observation']['action'] = 'stale update'
    assert put(env, request).status_code == 409
    assert (env['root']/'material-slot-usage.json').read_bytes() == original


def test_unknown_needs_review_wrong_slot_and_untrusted_fields_cannot_pass(usage_env):
    env = usage_env
    assert put(env, body(get(env), 'slot', 'S999')).status_code == 422
    assert put(env, body(get(env), 'slot', 'S001', observation(purpose='unknown'))).status_code == 422
    request = body(get(env), 'slot', 'S001');request['observation']['evidence'] = ' '
    assert put(env, request).status_code == 422
    request = body(get(env), 'slot', 'S001');request['observation']['method'] = 'ai_visual_review'
    assert put(env, request).status_code == 422
    assert put(env, body(get(env), 'slot', 'S001', observation(status='needs_review'))).status_code == 200
    assert get(env)['coverage']['observed_slots'] == 0
    asset = env['assets']['action_a']
    assert put(env, body(get(env), 'asset', asset['id'])).status_code == 200
    assert material_plan.propose(env['identifier'], env['product'])['slots'][0]['asset_ids'] == []


def test_asset_tamper_and_foreign_asset_are_rejected(usage_env):
    env = usage_env; asset = env['assets']['action_a']
    request = body(get(env), 'asset', asset['id'])
    request['id'] = 'f'*32
    assert put(env, request).status_code == 409
    request = body(get(env), 'asset', asset['id'])
    service.data_path(asset['path']).write_bytes(b'changed contents')
    assert put(env, request).status_code == 409
    assert get(env)['coverage']['observed_assets'] == 0


def test_product_evidence_reused_by_another_framework_not_copying_slots(usage_env, monkeypatch):
    env = usage_env; asset = env['assets']['action_a']
    assert put(env, body(get(env), 'asset', asset['id'])).status_code == 200
    state = production.read(env['identifier'], env['product'])
    other = copy.deepcopy(state);other['id'] = '12345678-1234-1234-1234-123456789abc'
    production.write(other)
    original = material_plan.context
    monkeypatch.setattr(material_plan, 'context', lambda identifier, product: (other, original(env['identifier'], product)[1]) if identifier == other['id'] else original(identifier, product))
    env2 = dict(env, identifier=other['id'], root=production.folder(other['id']))
    view = get(env2)
    assert view['coverage']['observed_assets'] == 1
    assert view['coverage']['observed_slots'] == 0
    assert next(a for a in view['assets'] if a['id']==asset['id'])['observation']['status'] == 'observed'


def test_legacy_mapped_sidecar_remains_unchanged_and_not_editable(usage_env):
    env = usage_env
    write_manifest(env, make_manifest(env, mapped=True))
    original = picture_usage.path(env['identifier']).read_bytes()
    view = get(env)
    assert view['writable'] is False
    assert put(env, body(view, 'slot', 'S001')).status_code == 409
    assert picture_usage.path(env['identifier']).read_bytes() == original


def test_changed_reference_binding_does_not_relabel_old_evidence(usage_env):
    env = usage_env
    assert put(env, body(get(env), 'slot', 'S001')).status_code == 200
    original = (env['root']/'material-slot-usage.json').read_bytes()
    env['reference_path'].write_bytes(b'new reference')
    view = get(env)
    assert view['status'] == 'stale' and view['writable'] is False
    assert put(env, body(view, 'slot', 'S002')).status_code == 409
    assert (env['root']/'material-slot-usage.json').read_bytes() == original


def test_retracting_shared_observation_invalidates_pool_without_touching_plan(usage_env):
    env = usage_env; asset = env['assets']['action_a']
    assert put(env, body(get(env), 'slot', 'S001')).status_code == 200
    assert put(env, body(get(env), 'asset', asset['id'])).status_code == 200
    state, material = material_plan.context(env['identifier'], env['product'])
    before = material_plan.usage_snapshot(state, material)['signature']
    assert material_plan.propose(env['identifier'], env['product'])['slots'][0]['asset_ids']
    saved_plan = material_plan.path(env['identifier']).read_bytes()
    assert put(env, body(get(env), 'asset', asset['id'], observation(status='needs_review'))).status_code == 200
    assert material_plan.usage_snapshot(state, material)['signature'] != before
    assert material_plan.propose(env['identifier'], env['product'])['slots'][0]['asset_ids'] == []
    assert material_plan.path(env['identifier']).read_bytes() == saved_plan


def test_plan_changes_and_readonly_roles_cannot_overwrite_observations(usage_env):
    env = usage_env
    request = body(get(env), 'slot', 'S001')
    plan = json.loads(material_plan.path(env['identifier']).read_text(encoding='utf8'))
    plan['revision'] += 1
    service.atomic_json(material_plan.path(env['identifier']), plan)
    assert put(env, request).status_code == 409
    env['context'][0].cookies.clear()
    assert put(env, request).status_code in (401, 403)
    assert not (env['root']/'material-slot-usage.json').exists()


def test_invalid_signed_record_is_not_overwritten(usage_env):
    env = usage_env
    assert put(env, body(get(env), 'slot', 'S001')).status_code == 200
    path = env['root']/'material-slot-usage.json'
    value = json.loads(path.read_text(encoding='utf8'));value['entries']['S001']['value']['action']='tampered'
    path.write_text(json.dumps(value), encoding='utf8')
    before = path.read_bytes()
    view = get(env)
    assert not view['writable']
    assert put(env, body(view, 'slot', 'S001')).status_code == 409
    assert path.read_bytes() == before


def test_actual_product_config_and_category_hint_without_rewriting_plan(usage_env):
    env = usage_env
    original = material_plan.path(env['identifier']).read_bytes()
    result = material_plan.get(env['identifier'], env['product'])
    assert result['proposal_config'] == service.product(env['context'][3])['config']
    assert all(s['category_suggestion'] == '' for s in result['slots'])
    assert material_plan.path(env['identifier']).read_bytes() == original


def test_signed_malformed_entry_is_readonly_not_a_server_error(usage_env):
    env = usage_env
    path = env['root']/'material-slot-usage.json'
    value = {'schema': 1, 'owner': env['identifier'], 'entries': {'S001': []}}
    value['signature'] = picture_usage.digest(value)
    service.atomic_json(path, value)
    view = get(env)
    assert not view['writable'] and view['status'] == 'stale'
