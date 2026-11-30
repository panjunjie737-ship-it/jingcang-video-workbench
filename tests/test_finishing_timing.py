"""Opt-in music migration must preserve identity, old exports and user control."""
import copy
import json

import pytest

from workbench import finishing as f, finishing_audio, finishing_timing as timing, production, service
from test_finishing import case, body


@pytest.fixture
def owned(case, monkeypatch):
    state = {'saved': {'framework_id': 'framework-a'}, 'document': {'segments': [{'key': 'clause-a'}, {'key': 'clause-b'}]}}
    def read(identifier, product_id):
        if identifier != 'p' or product_id != 'product':
            raise service.DomainError('任务不属于该产品', 409)
        return state
    monkeypatch.setattr(production, 'read', read)
    return state


def music(value, start='S002', end='S002'):
    first = next(s for s in value['slots'] if s['id'] == start)
    last = next(s for s in value['slots'] if s['id'] == end)
    return {'id': 'B1', 'enabled': True, 'asset_id': f.catalog('p', 'product')['items'][0]['id'],
            'start': first['start'], 'end': last['end'], 'source_start': 0,
            'gain_db': -15, 'ducking': True, 'fade_in': .1, 'fade_out': .1,
            'timing_binding': {'start_slot_id': start, 'end_slot_id': end}}


def saved_music():
    value = f.get('p', 'product', include_music=False)
    return f.save('p', 'product', body(value, bgm_segments=[music(value)]))


def change_axis(case):
    case.master['timeline'][1].update(start_sample=64007, end_sample=118013)
    case.master['master_audio'].update(total_samples=128013, signature='d' * 64)
    case.master['audio_signature'] = 'e' * 64


def snapshot(root):
    return {str(path.relative_to(root)): path.read_bytes() for path in root.rglob('*') if path.is_file()}


def test_binding_is_explicit_and_omitted_rows_keep_it_without_changing_signature(case, owned):
    saved = saved_music()
    binding = saved['bgm_segments'][0]['timing_binding']
    assert binding['production_id'] == 'p' and binding['framework_id'] == 'framework-a'
    assert binding['version'] == timing.VERSION and len(binding['span_digest']) == 64
    before = snapshot(case.root)
    assert f.get('p', 'product', include_music=False)['signature'] == saved['signature']
    assert snapshot(case.root) == before
    again = f.save('p', 'product', body(saved))
    assert again['bgm_segments'] == saved['bgm_segments']
    assert again['signature'] == saved['signature']


def test_get_does_not_retime_and_explicit_rebuild_uses_odd_samples_then_requires_review(case, owned):
    saved = saved_music()
    before = snapshot(case.root)
    change_axis(case)
    current = f.get('p', 'product', include_music=False)
    assert current['stale'] and current['bgm_segments'] == saved['bgm_segments']
    assert current['signature'] == saved['signature']
    assert snapshot(case.root) == before
    with pytest.raises(service.DomainError, match='核对'):
        f.render_config('p', 'product', case.master)
    rebuilt = f.save('p', 'product', body(current, rebuild=True))
    assert rebuilt['needs_review'] and rebuilt['stale']
    clip = rebuilt['bgm_segments'][0]
    assert clip['start'] == 64007 / 32000 and clip['end'] == 118013 / 32000
    assert clip['timing_binding'] == saved['bgm_segments'][0]['timing_binding']
    adopted = f.save('p', 'product', body(rebuilt))
    assert not adopted['stale'] and not adopted['needs_review']
    assert saved['signature'] != adopted['signature']
    assert any(json.loads(path.read_text(encoding='utf-8'))['revision'] == 1
               for path in (case.root / 'finishing-history').glob('*.json'))


def test_unrelated_clause_and_document_revision_can_change_without_rebinding(case, owned):
    saved_music()
    change_axis(case)
    case.master['document_digest'] = 'f' * 64
    case.master['timeline'][0].update(zh='已确认的新文案', th='ข้อความใหม่')
    current = f.get('p', 'product', include_music=False)
    rebuilt = f.save('p', 'product', body(current, rebuild=True))
    assert rebuilt['bgm_segments'][0]['start'] == 64007 / 32000


@pytest.mark.parametrize('mutation', ['text', 'speaker', 'persistent_key', 'delete', 'reorder', 'framework'])
def test_covered_identity_changes_fail_read_and_atomic_rebuild(case, owned, mutation):
    value = f.get('p', 'product', include_music=False)
    saved = f.save('p', 'product', body(value, bgm_segments=[music(value, 'S001', 'S002')]))
    if mutation == 'text': case.master['timeline'][1]['th'] = 'ความหมายใหม่'
    elif mutation == 'speaker': case.master['timeline'][0]['speaker'] = '另一人'
    elif mutation == 'persistent_key': owned['document']['segments'][0]['key'] = 'reused-index'
    elif mutation == 'delete': case.master['timeline'].pop()
    elif mutation == 'reorder': case.master['timeline'].reverse()
    elif mutation == 'framework': owned['saved']['framework_id'] = 'framework-b'
    case.master['document_digest'] = '1' * 64
    before = snapshot(case.root)
    current = f.get('p', 'product', include_music=False)
    assert current['stale']
    assert current['bgm_segments'] == saved['bgm_segments']
    with pytest.raises(service.DomainError):
        f.save('p', 'product', body(current, rebuild=True))
    assert snapshot(case.root) == before


def test_other_production_binding_rejected_and_product_default_does_not_copy_anchors(case, owned, monkeypatch):
    saved = saved_music()
    foreign = copy.deepcopy(saved['bgm_segments'])
    foreign[0]['timing_binding']['production_id'] = 'p-other'
    before = snapshot(case.root)
    with pytest.raises(service.DomainError, match='其他制作'):
        f.save('p', 'product', body(saved, bgm_segments=foreign))
    assert snapshot(case.root) == before
    preset = f.save_product_default('p', 'product', {'revision': 0, 'finishing_revision': saved['revision'], 'signature': saved['signature']})
    assert not set(preset).intersection({'bgm', 'bgm_segments', 'timing_binding'})
    from test_voice_balance_defaults import second_production
    second_production(case, monkeypatch)
    fresh = f.get('p2', 'product', include_music=False)
    assert fresh['bgm_segments'] is None and not fresh['bgm']['enabled']


def test_manual_absolute_edit_explicitly_detaches_binding_and_other_changes_preserve_it(case, owned):
    saved = saved_music()
    changed = copy.deepcopy(saved['bgm_segments'])
    changed[0]['gain_db'] = -18
    altered = f.save('p', 'product', body(saved, bgm_segments=changed))
    assert altered['bgm_segments'][0]['timing_binding'] == saved['bgm_segments'][0]['timing_binding']
    changed = copy.deepcopy(altered['bgm_segments'])
    changed[0]['start'] += .1
    with pytest.raises(service.DomainError, match='解除'):
        f.save('p', 'product', body(altered, bgm_segments=changed))
    del changed[0]['timing_binding']
    detached = f.save('p', 'product', body(altered, bgm_segments=changed))
    assert 'timing_binding' not in detached['bgm_segments'][0]
    assert detached['bgm_segments'][0]['start'] == 2.1


def test_too_short_fades_fail_atomically_and_existing_draft_can_repair_before_rebuild(case, owned):
    saved_music()
    case.master['timeline'][1]['end_sample'] = 67200
    case.master['master_audio']['signature'] = 'c1' * 32
    current = f.get('p', 'product', include_music=False)
    before = snapshot(case.root)
    with pytest.raises(service.DomainError, match='淡入淡出'):
        f.save('p', 'product', body(current, rebuild=True))
    assert snapshot(case.root) == before
    repaired = copy.deepcopy(current['bgm_segments'])
    repaired[0].update(fade_in=.03, fade_out=.03)
    rebuilt = f.save('p', 'product', body(current, rebuild=True, bgm_segments=repaired))
    assert rebuilt['bgm_segments'][0]['end'] == 2.1 and rebuilt['needs_review']


@pytest.mark.parametrize('repair', ['remove', 'reposition'])
def test_shorter_master_keeps_invalid_effect_atomic_but_explicit_draft_can_repair_it(case, owned, repair):
    value = f.get('p', 'product', include_music=False)
    cue = {'id': 'E1', 'enabled': True, 'asset_id': 'notice_soft', 'start': 2.85, 'gain_db': -18}
    saved = f.save('p', 'product', body(value, bgm_segments=[music(value)], effects=[cue]))
    case.master['timeline'][1]['end_sample'] = 89600
    case.master['master_audio'].update(total_samples=89600, signature='a1' * 32)
    current = f.get('p', 'product', include_music=False)
    before = snapshot(case.root)
    with pytest.raises(service.DomainError, match='提示音超出'):
        f.save('p', 'product', body(current, rebuild=True))
    assert snapshot(case.root) == before
    fixed = [] if repair == 'remove' else [dict(saved['effects'][0], start=2.4)]
    rebuilt = f.save('p', 'product', body(current, rebuild=True, effects=fixed))
    assert rebuilt['effects'] == fixed
    assert rebuilt['bgm_segments'][0]['end'] == 2.8 and rebuilt['needs_review']


def test_source_shortage_and_new_overlap_reject_rebuild_without_changing_old_export(case, owned):
    saved = saved_music()
    case.master['timeline'][1]['end_sample'] = 224000
    case.master['master_audio'].update(total_samples=224000, signature='2' * 64)
    current = f.get('p', 'product', include_music=False)
    before = snapshot(case.root)
    with pytest.raises(service.DomainError, match='配乐源片段不足'):
        f.save('p', 'product', body(current, rebuild=True))
    assert snapshot(case.root) == before
    # Returning to a valid source span but colliding with a preserved absolute bed.
    case.master['timeline'][1].update(start_sample=64000, end_sample=102400)
    case.master['master_audio'].update(total_samples=102400, signature='c' * 64)
    extra = copy.deepcopy(saved['bgm_segments'][0]); extra.pop('timing_binding')
    extra.update(id='absolute', start=1.2, end=1.8)
    saved = f.save('p', 'product', body(f.get('p', 'product', include_music=False), bgm_segments=[extra] + saved['bgm_segments']))
    case.master['timeline'][1]['start_sample'] = 48000
    case.master['master_audio']['signature'] = '3' * 64
    current = f.get('p', 'product', include_music=False)
    before = snapshot(case.root)
    with pytest.raises(service.DomainError, match='重叠'):
        f.save('p', 'product', body(current, rebuild=True))
    assert snapshot(case.root) == before


def test_freeze_checks_bound_owner_and_exact_slots_before_writing(case, owned, tmp_path):
    saved = saved_music()
    target = tmp_path / 'bad-freeze'; target.mkdir()
    changed = copy.deepcopy(saved['slots']); changed[1]['end'] -= .1
    with pytest.raises(service.DomainError, match='边界'):
        f.freeze(target, saved, changed)
    assert not list(target.iterdir())
    frozen, hashes = f.freeze(target, saved, saved['slots'])
    assert frozen['bgm_segments'][0]['timing_binding'] == saved['bgm_segments'][0]['timing_binding']
    assert frozen['audio_manifest']['clips'][0]['timing_binding'] == saved['bgm_segments'][0]['timing_binding']
    assert 'audio-manifest.json' in hashes
    owned['saved']['framework_id'] = 'other'
    second = tmp_path / 'other'; second.mkdir()
    with pytest.raises(service.DomainError, match='其他制作'):
        finishing_audio.freeze(second, saved)
    assert not list(second.iterdir())


def test_unbound_old_record_stays_absolute_read_only_and_signature_stable(case, owned):
    value = f.get('p', 'product', include_music=False)
    row = music(value); row.pop('timing_binding')
    saved = f.save('p', 'product', body(value, bgm_segments=[row]))
    before = snapshot(case.root)
    assert f.get('p', 'product', include_music=False)['signature'] == saved['signature']
    assert snapshot(case.root) == before
    change_axis(case)
    current = f.get('p', 'product', include_music=False)
    rebuilt = f.save('p', 'product', body(current, rebuild=True))
    assert rebuilt['bgm_segments'] == saved['bgm_segments']
    assert all('timing_binding' not in row for row in rebuilt['bgm_segments'])


@pytest.mark.parametrize('bad', [None, {}, {'start_slot_id': 'S002'}, {'start_slot_id': 'S002', 'end_slot_id': 'S002', 'extra': True}])
def test_malformed_request_never_writes(case, owned, bad):
    value = f.get('p', 'product', include_music=False)
    row = music(value); row['timing_binding'] = bad
    before = snapshot(case.root)
    with pytest.raises(service.DomainError):
        f.save('p', 'product', body(value, bgm_segments=[row]))
    assert snapshot(case.root) == before
