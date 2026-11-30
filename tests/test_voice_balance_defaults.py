"""Product recipe reuse must bind new speech without migrating old content."""
import copy
import json

import pytest

from workbench import finishing as f, finishing_packaging as packaging, production, service, voice_balance as vb
from test_finishing import case, body, wav


def save_default(value, revision=0):
    return f.save_product_default('p', 'product', {
        'revision': revision, 'finishing_revision': value['revision'], 'signature': value['signature']})


def second_production(case, monkeypatch):
    second = copy.deepcopy(case.master)
    second.update(production_id='p2', document_digest='d' * 64, audio_signature='e' * 64)
    second['master_audio'].update(signature='f' * 64, total_samples=128000)
    second['timeline'][0].update(start_sample=8000, end_sample=40000, th='ข้อความใหม่')
    second['timeline'][1].update(start_sample=80000, end_sample=128000)
    root = case.root.parent / 'p2'; root.mkdir()
    voice = root / 'source-voice.wav'; wav(voice, 4, frequency=420)
    def owner(identifier, product_id):
        if identifier not in ('p', 'p2') or product_id != 'product':
            raise service.DomainError('任务不属于该产品', 409)
        return {}
    monkeypatch.setattr(production, 'read', owner)
    monkeypatch.setattr(f.master_workspace, 'get', lambda identifier, product_id: second if identifier == 'p2' else case.master)
    monkeypatch.setattr(f.master_structure, 'enrich', lambda identifier, product_id, master: master)
    monkeypatch.setattr(f, '_audio_source', lambda identifier, product_id, master: voice if identifier == 'p2' else case.voice)
    return second, root, voice


def test_preset_contains_only_recipe_and_new_production_uses_own_audio_and_axis(case, monkeypatch):
    current = f.get('p', 'product', include_music=False)
    current['captions'][0]['text'] = 'ข้อความที่แก้แล้ว'
    asset = f.catalog('p', 'product')['items'][0]['id']
    saved = f.save('p', 'product', body(current, voice_balance={'enabled': True},
        bgm_segments=[{'id': 'M1', 'enabled': True, 'asset_id': asset, 'start': 0, 'end': 1, 'source_start': 0}],
        effects=[{'id': 'E1', 'enabled': True, 'asset_id': 'notice_soft', 'start': 2, 'gain_db': -18}]))
    preset = save_default(saved)
    assert preset['voice_balance'] == {'enabled': True, 'method': vb.VERSION}
    assert set(preset['voice_balance']) == {'enabled', 'method'}
    assert not set(preset).intersection({'voice_balance_source_sha256', 'voice_balance_segments',
        'captions', 'slots', 'bgm', 'bgm_segments', 'effects', 'binding'})
    second, root, voice = second_production(case, monkeypatch)
    before = {p: p.read_bytes() for p in case.root.parent.rglob('*') if p.is_file()}
    fresh = f.get('p2', 'product', include_music=False)
    assert not fresh['saved'] and fresh['revision'] == 0 and not fresh['stale']
    assert fresh['voice_balance'] == preset['voice_balance']
    assert fresh['voice_balance_source_sha256'] == service.file_hash(voice) != saved['voice_balance_source_sha256']
    assert fresh['voice_balance_segments'] == [
        {'slot_id': 'S001', 'start_sample': 8000, 'end_sample': 40000},
        {'slot_id': 'S002', 'start_sample': 80000, 'end_sample': 128000}]
    assert fresh['captions'][0]['text'] == second['timeline'][0]['th'] != saved['captions'][0]['text']
    assert fresh['bgm_segments'] is None and fresh['effects'] == [] and not fresh['bgm']['enabled']
    assert f.render_config('p2', 'product', second) is None
    assert before == {p: p.read_bytes() for p in case.root.parent.rglob('*') if p.is_file()}
    # The existing frontend omits the field. Normal save explicitly adopts the
    # inherited recipe and binds only this new framework's measured source.
    adopted = f.save('p2', 'product', body(fresh))
    assert adopted['voice_balance'] == preset['voice_balance']
    assert adopted['voice_balance_source_sha256'] == fresh['voice_balance_source_sha256']
    assert adopted['voice_balance_segments'] == fresh['voice_balance_segments']
    assert f.render_config('p2', 'product', second)['voice_balance'] == preset['voice_balance']
    record = json.loads((root / 'finishing.json').read_text(encoding='utf-8'))
    assert record['voice_balance_source_sha256'] == service.file_hash(voice)


@pytest.mark.parametrize('existing_mode', ['legacy', 'off', 'on'])
def test_changing_product_default_never_overrides_existing_finishing(case, monkeypatch, existing_mode):
    current = f.get('p', 'product', include_music=False)
    saved = f.save('p', 'product', body(current, voice_balance={'enabled': True}))
    save_default(saved)
    _, root, _ = second_production(case, monkeypatch)
    fresh = f.get('p2', 'product', include_music=False)
    existing = f.save('p2', 'product', body(fresh, voice_balance={'enabled': existing_mode == 'on'}))
    if existing_mode == 'legacy':
        path = root / 'finishing.json'
        record = json.loads(path.read_text(encoding='utf-8'))
        for name in list(record):
            if name.startswith('voice_balance') or name == 'record_hash': record.pop(name)
        record['record_hash'] = f.digest(record)
        service.atomic_json(path, record)
        existing = f.get('p2', 'product', include_music=False)
    signature = existing['signature']
    original = (root / 'finishing.json').read_bytes()
    changed = f.save('p', 'product', body(saved, voice_balance={'enabled': False}))
    save_default(changed, revision=1)
    reread = f.get('p2', 'product', include_music=False)
    assert reread['signature'] == signature and reread['inherited_from'] is None
    assert (root / 'finishing.json').read_bytes() == original
    resaved = f.save('p2', 'product', body(reread))
    assert resaved['signature'] == signature
    if existing_mode == 'legacy': assert 'voice_balance' not in resaved
    else: assert resaved['voice_balance']['enabled'] is (existing_mode == 'on')


def test_explicit_false_overrides_enabled_preset_without_copying_source_fields(case, monkeypatch):
    saved = f.save('p', 'product', body(f.get('p', 'product', include_music=False), voice_balance={'enabled': True}))
    save_default(saved)
    _, root, _ = second_production(case, monkeypatch)
    fresh = f.get('p2', 'product', include_music=False)
    off = f.save('p2', 'product', body(fresh, voice_balance={'enabled': False}))
    assert off['voice_balance'] == {'enabled': False, 'method': vb.VERSION}
    assert 'voice_balance_source_sha256' not in off and 'voice_balance_segments' not in off
    record = json.loads((root / 'finishing.json').read_text(encoding='utf-8'))
    assert 'voice_balance_source_sha256' not in record and 'voice_balance_segments' not in record


def test_disabled_preset_inherits_false_and_does_not_read_source(case, monkeypatch):
    saved = f.save('p', 'product', body(f.get('p', 'product', include_music=False), voice_balance={'enabled': False}))
    preset = save_default(saved)
    second_production(case, monkeypatch)
    monkeypatch.setattr(vb, 'source_hash', lambda *args: pytest.fail('disabled recipe must not inspect source'))
    fresh = f.get('p2', 'product', include_music=False)
    assert fresh['voice_balance'] == preset['voice_balance'] == {'enabled': False, 'method': vb.VERSION}
    assert f.save('p2', 'product', body(fresh))['voice_balance']['enabled'] is False


def test_missing_inherited_audio_remains_readable_blocks_preview_and_allows_disable(case, monkeypatch):
    saved = f.save('p', 'product', body(f.get('p', 'product', include_music=False), voice_balance={'enabled': True}))
    save_default(saved)
    second, root, voice = second_production(case, monkeypatch)
    voice.unlink()
    fresh = f.get('p2', 'product', include_music=False)
    assert fresh['stale'] and fresh['voice_balance']['enabled'] and not fresh['saved']
    assert any('口播文件不存在' in reason for reason in fresh['reasons'])
    assert f.render_config('p2', 'product', second) is None
    with pytest.raises(service.DomainError, match='重新核对'):
        f.preview('p2', 'product', {'revision': fresh['revision'], 'signature': fresh['signature']})
    assert not (root / 'finishing-previews').exists() and not (root / 'finishing.json').exists()
    disabled = f.save('p2', 'product', body(fresh, voice_balance={'enabled': False}))
    assert not disabled['stale'] and disabled['saved'] and not disabled['voice_balance']['enabled']


def test_other_product_cannot_inherit_recipe_or_packaging(case, monkeypatch):
    saved = f.save('p', 'product', body(f.get('p', 'product', include_music=False), voice_balance={'enabled': True}))
    save_default(saved)
    second, root, _ = second_production(case, monkeypatch)
    second['product_id'] = 'other-product'
    def owner(identifier, product_id):
        if (identifier, product_id) not in (('p', 'product'), ('p2', 'other-product')):
            raise service.DomainError('任务不属于该产品', 409)
        return {}
    monkeypatch.setattr(production, 'read', owner)
    monkeypatch.setattr(vb, 'source_hash', lambda *args: pytest.fail('other product must not inherit enabled recipe'))
    fresh = f.get('p2', 'other-product', include_music=False)
    assert 'voice_balance' not in fresh and fresh['inherited_from'] is None
    assert fresh['packaging']['image_ids'] == []
    assert not (root / 'finishing.json').exists()
    saved_other = f.save('p2', 'other-product', body(fresh))
    assert 'voice_balance' not in saved_other


def test_legacy_default_omits_balance_and_keeps_old_signature_and_save_behavior(case, monkeypatch):
    saved = f.save('p', 'product', body(f.get('p', 'product', include_music=False)))
    preset = save_default(saved)
    assert 'voice_balance' not in preset
    second, _, _ = second_production(case, monkeypatch)
    fresh = f.get('p2', 'product', include_music=False)
    assert 'voice_balance' not in fresh
    effective = {k: fresh[k] for k in ('binding', 'captions', 'style', 'bgm', 'bgm_sha256', 'packaging', 'packaging_image_hashes')}
    effective['caption_renderer'] = {'version': fresh['caption_layout_version'], 'font_sha256': fresh['caption_font_sha256'],
                                     'texts': [c['text'] for c in fresh['display_captions']]}
    assert fresh['signature'] == f.digest(effective)
    assert f.render_config('p2', 'product', second) is None
    again = f.save('p2', 'product', body(fresh))
    assert 'voice_balance' not in again and again['signature'] == fresh['signature']


def test_inherited_recipe_cannot_carry_unvalidated_algorithm_or_source_fields(case, monkeypatch):
    saved = f.save('p', 'product', body(f.get('p', 'product', include_music=False), voice_balance={'enabled': True}))
    preset = save_default(saved)
    second_production(case, monkeypatch)
    for invalid in ({'enabled': True, 'method': 'unavailable'}, {'enabled': True, 'source_sha256': 'a' * 64}):
        record = {k: v for k, v in preset.items() if k not in ('saved', 'signature')}
        record['voice_balance'] = invalid
        record['signature'] = f.digest(record)
        service.atomic_json(packaging._root('product') / 'default.json', record)
        with pytest.raises(service.DomainError, match='算法版本无效'):
            f.get('p2', 'product', include_music=False)
