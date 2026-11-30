import copy
import json

import pytest

from workbench import picture_usage as usage

ID = 'ae2d07a1-02f0-5a19-b650-45125b12a9d5'
PRODUCT = 'product-source-record'
MATERIAL = 'a' * 32


def observed():
    return {'status': 'observed', 'method': 'manual_video_review',
            'evidence': 'Synthetic fixture: watched the complete selected trim; not human approval.'}


def sign(record):
    record['signature'] = usage.digest({k: v for k, v in record.items() if k != 'signature'})
    return record


@pytest.fixture
def example(tmp_path, monkeypatch):
    binding = {
        'production_id': ID, 'product_id': PRODUCT, 'material_product_id': MATERIAL,
        'framework_id': 'framework-record', 'document_digest': 'b' * 64,
        'reference': {'intake_id': 'c' * 32, 'sha256': 'd' * 64, 'duration': 20.0},
        'audio_signature': 'e' * 64, 'master_signature': 'f' * 64,
    }
    span = {'reference_start': 1.0, 'reference_end': 3.0,
            'target_start_sample': 32000, 'target_end_sample': 96000,
            'purpose': 'cleaning_action', 'object': 'toilet', 'action': 'rinse',
            'observation': observed()}
    asset = {'id': '1' * 32, 'sha256': '2' * 64, 'product_id': MATERIAL,
             'source_id': '3' * 64, 'actual_duration': 5.0,
             'status': 'pending', 'quality': 'ok', 'category': '产品展示', 'tags': ['bottle']}
    candidate = {'kind': 'asset', 'asset_id': asset['id'], 'asset_sha256': asset['sha256'],
                 'product_id': MATERIAL, 'source_id': asset['source_id'], 'start': 0.0, 'end': 4.0,
                 'purpose': 'cleaning_action', 'object': 'toilet', 'action': 'rinse',
                 'observation': observed()}
    record = sign({'schema': 1, 'binding': binding, 'slots': [{
        'id': 'S004', 'reference_start': 1.0, 'reference_end': 3.0,
        'target_start_sample': 32000, 'target_end_sample': 96000, 'subspans': [span],
    }], 'candidates': [candidate]})
    monkeypatch.setattr(usage.production, 'folder', lambda _: tmp_path)
    file = tmp_path / 'picture-usage.json'
    file.write_text(json.dumps(record), encoding='utf-8')
    return record, binding, asset, file


def snapshot(record, context=None):
    return usage.validate(record, ID, PRODUCT, context or record['binding'])


def clip(record, asset, start=0, end=2, target_start=32000, target_end=96000, context=None):
    return usage.check_clip(snapshot(record), 'S004', asset, start, end,
                            target_start, target_end, context or record['binding'])


def test_load_is_read_only_and_observation_does_not_promote_asset(example):
    record, binding, asset, file = example
    before = file.read_bytes()
    saved_asset = copy.deepcopy(asset)
    result = usage.load(ID, PRODUCT, binding)
    assert result['status'] == 'ready'
    assert result['signature'] == record['signature']
    assert usage.check_pool(result, 'S004', asset, 1, 2)['allowed']
    assert clip(record, {'kind': 'asset', **asset})['allowed']
    assert file.read_bytes() == before and asset == saved_asset
    assert asset['status'] == 'pending'
    assert '人工审核' in clip(record, asset)['reason']


def test_signature_is_canonical_and_covers_all_record_fields(example):
    record, binding, asset, file = example
    assert usage.digest({'z': 1, 'a': '泰'}) == usage.digest({'a': '泰', 'z': 1})
    modified = copy.deepcopy(record)
    modified['candidates'][0]['observation']['evidence'] = 'different observed evidence'
    assert snapshot(modified)['status'] == 'invalid'
    sign(modified)
    assert snapshot(modified)['status'] == 'ready'
    assert modified['signature'] != record['signature']
    result = snapshot(record)
    result['record']['slots'][0]['subspans'][0]['purpose'] = 'product_display'
    assert usage.check_pool(result, 'S004', asset, 0, 2)['code'] == 'usage_invalid'
    assert record['slots'][0]['subspans'][0]['purpose'] == 'cleaning_action'


@pytest.mark.parametrize('state', ['missing', 'invalid', 'stale'])
def test_unready_snapshots_never_pass(state, example):
    record, binding, asset, file = example
    unready = {'status': state, 'record': record, 'signature': record['signature']}
    assert usage.check_pool(unready, 'S004', asset, 0, 2)['code'] == 'usage_' + state
    assert not usage.check_clip(unready, 'S004', asset, 0, 2, 32000, 96000, binding)['allowed']


@pytest.mark.parametrize('payload', [b'{', b'[]', b'{"schema": NaN}', b'\xff\xfe', b'null'])
def test_malformed_files_do_not_crash_or_mutate(example, payload):
    record, binding, asset, file = example
    file.write_bytes(payload)
    result = usage.load(ID, PRODUCT, binding)
    assert result['status'] == 'invalid'
    assert file.read_bytes() == payload


def test_missing_and_oversized_file_are_fail_closed(example, monkeypatch):
    record, binding, asset, file = example
    file.unlink()
    assert usage.load(ID, PRODUCT, binding)['status'] == 'missing'
    assert not file.exists()
    file.write_text('123456', encoding='utf-8')
    monkeypatch.setattr(usage, 'MAX_BYTES', 3)
    assert usage.load(ID, PRODUCT, binding)['status'] == 'invalid'


@pytest.mark.parametrize('field,value', [
    ('production_id', 'other-production'), ('product_id', 'other-product'),
    ('material_product_id', '4' * 32), ('framework_id', 'another-framework'),
    ('document_digest', '5' * 64), ('audio_signature', '6' * 64),
    ('master_signature', '7' * 64),
])
def test_foreign_or_changed_binding_is_stale(example, field, value):
    record, binding, asset, file = example
    current = copy.deepcopy(binding)
    current[field] = value
    assert usage.load(ID, PRODUCT, current)['status'] == 'stale'
    assert clip(record, asset, context=current)['code'] == 'usage_stale'


@pytest.mark.parametrize('field,value', [('intake_id', 'other-intake'), ('sha256', '0' * 64), ('duration', 19)])
def test_changed_reference_is_stale(example, field, value):
    record, binding, asset, file = example
    current = copy.deepcopy(binding)
    current['reference'][field] = value
    assert usage.load(ID, PRODUCT, current)['status'] == 'stale'


def test_pool_ignores_only_absent_audio_axis_not_core_binding(example):
    record, binding, asset, file = example
    current = copy.deepcopy(binding)
    current.update(audio_signature=None, master_signature=None)
    loaded = usage.load(ID, PRODUCT, current)
    assert loaded['status'] == 'ready'
    assert usage.check_pool(loaded, 'S004', asset, 0, 2)['allowed']
    assert usage.check_clip(loaded, 'S004', asset, 0, 2, 32000, 96000, current)['code'] == 'context_invalid'
    current['reference'] = None
    assert usage.load(ID, PRODUCT, current)['status'] == 'stale'


def test_pre_audio_pool_record_cannot_authorize_master_mapping(example):
    record, binding, asset, file = example
    record['binding'].update(audio_signature=None, master_signature=None)
    for row in [record['slots'][0], *record['slots'][0]['subspans']]:
        row.update(target_start_sample=None, target_end_sample=None)
    sign(record)
    assert snapshot(record)['status'] == 'ready'
    assert usage.check_pool(snapshot(record), 'S004', asset, 0, 2)['allowed']
    assert clip(record, asset)['code'] == 'context_invalid'


@pytest.mark.parametrize('value', [float('nan'), float('inf'), -float('inf'), True, False, '1'])
def test_bad_numbers_rejected_in_ranges_and_runtime(example, value):
    record, binding, asset, file = example
    bad = copy.deepcopy(record)
    bad['slots'][0]['subspans'][0]['reference_start'] = value
    # Do not sign NaN, since signature generation is deliberately strict.
    assert snapshot(bad)['status'] == 'invalid'
    assert not usage.check_pool(snapshot(record), 'S004', asset, value, 2)['allowed']
    assert not usage.check_clip(snapshot(record), 'S004', asset, 0, 2, value, 96000, binding)['allowed']


@pytest.mark.parametrize('field,value', [
    ('purpose', 'product_display'), ('object', 'glass'), ('action', 'spray'),
])
def test_known_semantic_conflicts_rejected_even_if_asset_approved(example, field, value):
    record, binding, asset, file = example
    record['candidates'][0][field] = value
    sign(record)
    asset['status'] = 'approved'
    result = usage.check_pool(snapshot(record), 'S004', asset, 0, 2)
    assert result['code'] == field + '_mismatch'
    assert result['code'] in usage.CONFLICT_CODES
    assert not result['allowed']
    assert not clip(record, asset)['allowed']


@pytest.mark.parametrize('field', ['object', 'action'])
def test_missing_object_action_is_unknown_not_proved_conflict(example, field):
    record, binding, asset, file = example
    record['candidates'][0][field] = None
    sign(record)
    result = usage.check_pool(snapshot(record), 'S004', asset, 0, 2)
    assert result['code'] == field + '_unknown'
    assert result['code'] not in usage.CONFLICT_CODES


def test_optional_object_action_only_relax_when_original_requirement_unspecified(example):
    record, binding, asset, file = example
    record['slots'][0]['subspans'][0].update(object=None, action=None)
    record['candidates'][0].update(object='glass', action='wipe')
    sign(record)
    assert clip(record, asset)['allowed']


@pytest.mark.parametrize('location', ['slots', 'candidates'])
@pytest.mark.parametrize('state', ['unknown', 'needs_review'])
def test_unknown_or_unobserved_usage_never_authorizes(example, location, state):
    record, binding, asset, file = example
    row = record['slots'][0]['subspans'][0] if location == 'slots' else record['candidates'][0]
    if state == 'unknown':
        row['purpose'] = 'unknown'
    else:
        row['observation']['status'] = 'needs_review'
    sign(record)
    assert snapshot(record)['status'] == 'ready'
    assert not clip(record, asset)['allowed']


def test_wrong_purpose_label_cannot_implicitly_become_evidence(example):
    record, binding, asset, file = example
    record['slots'][0]['subspans'][0]['purpose'] = 'cleaning_action_or_environment'
    sign(record)
    assert snapshot(record)['status'] == 'invalid'


def test_missing_slot_or_candidate_and_filename_category_never_inferred(example):
    record, binding, asset, file = example
    assert usage.check_pool(snapshot(record), 'S999', asset, 0, 2)['code'] == 'slot_missing'
    record['candidates'] = []
    sign(record)
    asset.update(category='浴室清洗', path='toilet-rinse-GLIT-approved.mp4', roles=['cleaning_action'])
    assert usage.check_pool(snapshot(record), 'S004', asset, 0, 2)['code'] == 'asset_evidence_missing'


@pytest.mark.parametrize('field,value', [
    ('sha256', '5' * 64), ('source_id', 'other-source'), ('product_id', '9' * 32),
])
def test_live_asset_identity_mismatch(example, field, value):
    record, binding, asset, file = example
    asset[field] = value
    assert clip(record, asset)['code'] == 'source_identity_mismatch'


def test_trim_cannot_cross_observed_or_actual_range(example):
    record, binding, asset, file = example
    assert usage.check_pool(snapshot(record), 'S004', asset, 3, 4)['allowed']
    assert usage.check_pool(snapshot(record), 'S004', asset, 3, 4.5)['code'] == 'source_range_mismatch'
    assert usage.check_pool(snapshot(record), 'S004', asset, 4, 6)['code'] == 'asset_invalid'
    assert usage.check_pool(snapshot(record), 'S004', asset, -1, 1)['code'] == 'asset_invalid'


def mixed(record):
    first = record['slots'][0]['subspans'][0]
    second = copy.deepcopy(first)
    first.update(reference_end=2.0, target_end_sample=64000)
    second.update(reference_start=2.0, target_start_sample=64000,
                  purpose='product_display', object=None, action=None)
    record['slots'][0]['subspans'] = [first, second]
    record['candidates'][0]['end'] = 2.0
    packshot = copy.deepcopy(record['candidates'][0])
    packshot.update(start=2.0, end=4.0, purpose='product_display', object=None, action=None)
    record['candidates'].append(packshot)
    return sign(record)


def test_mixed_requires_ordered_subspan_and_never_whole_slot_pool(example):
    record, binding, asset, file = example
    mixed(record)
    assert snapshot(record)['status'] == 'ready'
    assert usage.check_pool(snapshot(record), 'S004', asset, 0, 1)['code'] == 'mixed_slot'
    assert clip(record, asset, 0, 1, 32000, 64000)['allowed']
    assert clip(record, asset, 2, 3, 64000, 96000)['allowed']
    assert clip(record, asset, 2, 3, 32000, 64000)['code'] == 'purpose_mismatch'
    assert clip(record, asset, 0, 1, 64000, 96000)['code'] == 'purpose_mismatch'
    assert clip(record, asset, 0, 2, 32000, 96000)['code'] == 'cross_subspan'
    assert clip(record, asset, 0, 2, 0, 64000)['code'] == 'target_range_mismatch'
    assert clip(record, asset, 0, .9, 32000, 64000)['code'] == 'sample_duration_mismatch'


@pytest.mark.parametrize('mutate', [
    lambda r: r['slots'][0]['subspans'][1].update(reference_start=1.9),
    lambda r: r['slots'][0]['subspans'][1].update(reference_start=2.1),
    lambda r: r['slots'][0]['subspans'][1].update(target_start_sample=64001),
    lambda r: r['slots'][0]['subspans'][1].update(target_start_sample=63999),
    lambda r: r['slots'][0]['subspans'][1].update(target_end_sample=96001),
    lambda r: r['slots'][0]['subspans'].reverse(),
    lambda r: r['slots'][0]['subspans'].pop(),
    lambda r: r['slots'].append({**copy.deepcopy(r['slots'][0]), 'id': 'S005'}),
    lambda r: r['candidates'][1].update(start=1.5),
    lambda r: r['candidates'][1].update(asset_sha256='9' * 64),
])
def test_overlap_incomplete_reordered_and_conflicting_evidence_invalid(example, mutate):
    record, binding, asset, file = example
    mixed(record)
    mutate(record)
    sign(record)
    assert snapshot(record)['status'] == 'invalid'


def test_locked_drama_cannot_auto_replace(example):
    record, binding, asset, file = example
    record['slots'][0]['subspans'][0]['purpose'] = 'locked_drama'
    record['candidates'][0]['purpose'] = 'locked_drama'
    sign(record)
    assert usage.check_pool(snapshot(record), 'S004', asset, 0, 2)['code'] == 'locked_drama'
    assert clip(record, asset)['code'] == 'locked_drama'


def test_same_bytes_with_different_asset_id_cannot_have_overlapping_evidence(example):
    record, binding, asset, file = example
    duplicate = copy.deepcopy(record['candidates'][0])
    duplicate.update(asset_id='9' * 32, purpose='product_display')
    record['candidates'].append(duplicate)
    sign(record)
    assert snapshot(record)['status'] == 'invalid'


def test_reference_requires_exact_source_identity_trim_and_purpose(example):
    record, binding, asset, file = example
    ref = {'kind': 'reference', **binding['reference']}
    evidence = {'kind': 'reference', 'intake_id': ref['intake_id'], 'sha256': ref['sha256'],
                'start': 1.0, 'end': 3.0, 'purpose': 'cleaning_action',
                'object': 'toilet', 'action': 'rinse', 'observation': observed()}
    assert clip(record, ref, 1, 3)['code'] == 'reference_evidence_missing'
    record['candidates'].append(evidence)
    sign(record)
    assert clip(record, ref, 1, 3)['allowed']
    assert clip(record, ref, 0, 2)['code'] == 'source_range_mismatch'
    ref['sha256'] = '8' * 64
    assert clip(record, ref, 1, 3)['code'] == 'source_identity_mismatch'


def test_record_rejects_foreign_reference_evidence_and_extra_fields(example):
    record, binding, asset, file = example
    record['candidates'].append({'kind': 'reference', 'intake_id': 'other', 'sha256': '1' * 64,
                                 'start': 0, 'end': 1, 'purpose': 'product_display',
                                 'object': None, 'action': None, 'observation': observed()})
    sign(record)
    assert snapshot(record)['status'] == 'invalid'
    record['candidates'].pop()
    record['human_approved'] = True
    sign(record)
    assert snapshot(record)['status'] == 'invalid'


def test_exact_sample_boundaries_no_cross_or_implicit_speed(example):
    record, binding, asset, file = example
    mixed(record)
    assert clip(record, asset, 0, 1 / 32000, 63999, 64000)['allowed']
    assert clip(record, asset, 2, 2 + 1 / 32000, 64000, 64001)['allowed']
    assert clip(record, asset, 0, 2 / 32000, 63999, 64001)['code'] == 'cross_subspan'
    assert clip(record, asset, 0, 1.00003125, 32000, 64000)['code'] == 'sample_duration_mismatch'


def test_checker_isolates_snapshot_and_new_request_revalidates(example):
    record, binding, asset, file = example
    loaded = snapshot(record)
    checks = usage.checker(loaded)
    assert checks.check_pool('S004', asset, 0, 2)['allowed']
    assert checks.check_clip('S004', asset, 0, 2, 32000, 96000, binding)['allowed']
    loaded['record']['candidates'][0]['purpose'] = 'product_display'
    assert checks.check_pool('S004', asset, 0, 2)['allowed']
    assert checks.check_clip('S004', asset, 0, 2, 32000, 96000, binding)['allowed']
    assert usage.checker(loaded).check_pool('S004', asset, 0, 2)['code'] == 'usage_invalid'
    assert usage.check_pool(loaded, 'S004', asset, 0, 2)['code'] == 'usage_invalid'
    sign(loaded['record'])
    loaded['signature'] = loaded['record']['signature']
    assert usage.checker(loaded).check_pool('S004', asset, 0, 2)['code'] == 'purpose_mismatch'
    # No mutable record/snapshot is exposed; modifying a returned decision is harmless.
    assert not hasattr(checks, 'record') and not hasattr(checks, 'snapshot')
    result = checks.check_pool('S004', asset, 0, 2)
    result.update(allowed=False, code='tampered')
    assert checks.check_pool('S004', asset, 0, 2)['code'] == 'compatible'


@pytest.mark.parametrize('kind', ['missing', 'stale', 'bad-signature', 'bad-schema'])
def test_checker_never_bypasses_invalid_input(example, kind):
    record, binding, asset, file = example
    loaded = snapshot(record)
    if kind in ('missing', 'stale'):
        loaded['status'] = kind
    elif kind == 'bad-signature':
        loaded['signature'] = '0' * 64
    else:
        loaded['record']['schema'] = True
    checks = usage.checker(loaded)
    first = checks.check_pool('S004', asset, 0, 2)
    assert not first['allowed']
    first['allowed'] = True
    assert not checks.check_pool('S004', asset, 0, 2)['allowed']
    assert not checks.check_clip('S004', asset, 0, 2, 32000, 96000, binding)['allowed']


def test_checker_validates_once_and_keeps_live_media_checks(example, monkeypatch):
    record, binding, asset, file = example
    loaded = snapshot(record)
    calls = []
    original = usage._shape
    def counted(value):
        calls.append(1)
        return original(value)
    monkeypatch.setattr(usage, '_shape', counted)
    checks = usage.checker(loaded)
    for _ in range(100):
        assert checks.check_pool('S004', asset, 0, 2)['allowed']
        assert checks.check_clip('S004', asset, 0, 2, 32000, 96000, binding)['allowed']
    assert len(calls) == 1
    assert checks.check_pool('S004', {**asset, 'sha256': '0' * 64}, 0, 2)['code'] == 'source_identity_mismatch'
    assert checks.check_clip('S004', asset, 0, 2, 32000, 96000,
                             {**binding, 'audio_signature': '0' * 64})['code'] == 'usage_stale'
