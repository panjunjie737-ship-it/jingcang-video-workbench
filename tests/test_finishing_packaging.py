import copy
import hashlib
import json
import shutil
import struct
import zlib

import pytest

from workbench import finishing as f, finishing_packaging as p, production, service
from test_finishing import case, body, FF


def png(width=32, height=32):
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)) +
            chunk(b'IDAT', zlib.compress((b'\0' + b'\xff\xff\xff' * width) * height)) + chunk(b'IEND', b''))


@pytest.fixture
def image(case):
    if not FF.exists(): pytest.skip('local FFmpeg required')
    return f.image_upload('p', 'product', 'product.png', png())


def enabled(value, image):
    return value['packaging'] | {'enabled': True, 'image_ids': [image['id']],
        'timing': {'anchor': 'product_intro', 'slot_id': 'S002', 'offset': 0}}


def save_package(image):
    value = f.get('p', 'product', include_music=False)
    return f.save('p', 'product', body(value, packaging=enabled(value, image), style=value['style'] | {'margin_v': 480}))


def test_product_image_is_original_bound_and_no_local_path(case, image, monkeypatch):
    path = f.image_artifact('p', 'product', image['id'])
    assert path.read_bytes() == png() and image['sha256'] == hashlib.sha256(png()).hexdigest()
    assert image['original'] and image['width'] == image['height'] == 32
    assert str(case.root.parent) not in json.dumps(image)
    assert f.image_upload('p', 'product', 'renamed.png', png())['id'] == image['id']
    assert len(f.image_catalog('p', 'product')['items']) == 1
    with pytest.raises(service.DomainError): f.image_artifact('p', 'foreign', image['id'])
    monkeypatch.setattr(production, 'read', lambda identifier, product_id: {})
    with pytest.raises(service.DomainError, match='不属于'): f.image_artifact('other', 'foreign', image['id'])
    assert f.image_catalog('other', 'foreign')['items'] == []


@pytest.mark.parametrize('filename,content', [
    ('../private.png', png()), ('C:\\private.png', png()), ('evil.svg', b'<svg/>'),
    ('wrong.jpg', png()), ('bad.png', b'\x89PNG\r\n\x1a\nnot an image'),
    ('big.png', b'\x89PNG\r\n\x1a\n' + b'x' * (8*1024*1024)),
    ('large.png', png(4097, 16)), ('small.png', png(8, 8)),
    ('animated.png', png() + b'acTL'),
], ids=['relative-path', 'absolute-path', 'svg', 'wrong-mime', 'corrupt', 'over-8mb', 'over-4096', 'tiny', 'animated'])
def test_upload_rejects_path_mime_size_decode_and_animation(case, filename, content):
    if not FF.exists(): pytest.skip('local FFmpeg required')
    with pytest.raises(service.DomainError): f.image_upload('p', 'product', filename, content)
    assert f.image_catalog('p', 'product')['items'] == []


def test_package_safety_timing_and_frozen_source(case, image, tmp_path):
    value = f.get('p', 'product', include_music=False)
    with pytest.raises(service.DomainError, match='重叠'):
        f.save('p', 'product', body(value, packaging=enabled(value, image)))
    saved = save_package(image)
    assert saved['packaging_resolved']['start'] == 2
    assert saved['packaging_resolved']['end'] == 3.2
    assert saved['packaging_resolved']['caption_bottom'] == 800
    assert saved['packaging']['texts'] == p.TEXTS
    config = f.render_config('p', 'product', case.master)
    output = tmp_path / 'frozen'; output.mkdir()
    frozen, hashes = f.freeze(output, config, saved['slots'])
    assert frozen['packaging']['resolved']['start'] == 2
    assert frozen['packaging']['images'][0]['file'] == 'packaging-image-1.png'
    assert (output / 'packaging-image-1.png').read_bytes() == png()
    assert hashes['packaging-image-1.png'] == image['sha256']
    for rect in [p.LAYOUT['top_text_rect'], p.LAYOUT['bottom_text_rect'], *p.LAYOUT['image_rects']]:
        assert rect['x'] >= 36 and rect['x']+rect['w'] <= 584
        assert rect['y'] >= 180 and rect['y']+rect['h'] <= 1010


@pytest.mark.parametrize('mutation', [
    lambda x: x.update(path='C:/private.png'),
    lambda x: x.update(image_ids=['../secret']),
    lambda x: x.update(image_ids=['f'*32]),
    lambda x: x.update(texts=['{\\pos(1,1)}', 'ok', 'ok']),
    lambda x: x.update(texts=['<script>', 'ok', 'ok']),
    lambda x: x.update(texts=['a\nb', 'ok', 'ok']),
    lambda x: x.update(texts=['a'*100, 'ok', 'ok']),
    lambda x: x.update(layout='unrestricted'),
    lambda x: x['timing'].update(slot_id='S999'),
    lambda x: x['timing'].update(offset=-1),
    lambda x: x['timing'].update(offset=float('nan')),
    lambda x: x['timing'].update(offset=100),
])
def test_packaging_rejects_injection_bad_assets_and_timeline(case, image, mutation):
    value = f.get('p', 'product', include_music=False)
    package = enabled(value, image); mutation(package)
    with pytest.raises(service.DomainError):
        f.save('p', 'product', body(value, packaging=package, style=value['style'] | {'margin_v': 480}))
    assert not (case.root / 'finishing.json').exists()


def test_image_tamper_blocks_get_render_and_frozen_copy(case, image):
    saved = save_package(image)
    config = f.render_config('p', 'product', case.master)
    f.image_artifact('p', 'product', image['id']).write_bytes(png(33, 32))
    current = f.get('p', 'product', include_music=False)
    assert current['stale'] and current['packaging']['image_ids'] == saved['packaging']['image_ids']
    with pytest.raises(service.DomainError): f.render_config('p', 'product', case.master)
    with pytest.raises(service.DomainError): p.freeze(case.root, config)


def test_preset_relative_inheritance_never_overwrites_existing(case, image, monkeypatch):
    saved = save_package(image)
    payload = {'revision': 0, 'finishing_revision': saved['revision'], 'signature': saved['signature']}
    preset = f.save_product_default('p', 'product', payload)
    assert preset['revision'] == 1
    assert set(preset['packaging']['timing']) == {'anchor', 'offset'}
    assert not any(k in preset for k in ('captions', 'bgm', 'slots', 'effects', 'binding'))
    with pytest.raises(service.DomainError, match='已更新'): f.save_product_default('p', 'product', payload)
    data = case.root.parent
    (data / 'p2').mkdir()
    second = copy.deepcopy(case.master)
    second['production_id'] = 'p2'
    second['timeline'][1]['start_sample'] = 80000  # Different framework intro time.
    monkeypatch.setattr(production, 'read', lambda identifier, product_id: {
        'document': {'segments': [{'role': '剧情'}, {'role': '产品介绍'}]}})
    monkeypatch.setattr(f.master_workspace, 'get', lambda identifier, product_id: second if identifier == 'p2' else case.master)
    monkeypatch.setattr(f.master_structure, 'enrich', lambda identifier, product_id, master: master)
    new = f.get('p2', 'product', include_music=False)
    assert not new['saved'] and new['revision'] == 0 and new['inherited_from']['signature'] == preset['signature']
    assert new['packaging_resolved']['start'] == 2.5 and new['captions'][1]['start'] == 2.5
    assert new['bgm']['enabled'] is False and new['effects'] == []
    assert not (data / 'p2' / 'finishing.json').exists()
    assert f.render_config('p2', 'product', second) is None  # No implicit adoption/render.
    assert f.get('p', 'product', include_music=False)['inherited_from'] is None
    oldhash = f.get('p', 'product', include_music=False)['signature']
    changed = f.save('p2', 'product', body(new, packaging=new['packaging'], style=new['style'] | {'font_size': 38}))
    f.save_product_default('p2', 'product', {'revision': 1, 'finishing_revision': changed['revision'], 'signature': changed['signature']})
    assert f.get('p', 'product', include_music=False)['signature'] == oldhash
    assert len(list((p._root('product') / 'history').glob('*.json'))) == 1


def test_unresolved_inherited_intro_requests_selection_not_old_axis(case, image, monkeypatch):
    saved = save_package(image)
    f.save_product_default('p', 'product', {'revision': 0, 'finishing_revision': 1, 'signature': saved['signature']})
    fresh = copy.deepcopy(case.master); fresh['production_id'] = 'p2'
    monkeypatch.setattr(production, 'read', lambda *args: {})
    monkeypatch.setattr(f.master_workspace, 'get', lambda *args: fresh)
    monkeypatch.setattr(f.master_structure, 'enrich', lambda *args: fresh)
    new = f.get('p2', 'product', include_music=False)
    assert new['stale'] and new['packaging']['timing']['slot_id'] == ''
    assert any('产品介绍首段' in message for message in new['reasons'])


def test_finishing_history_restores_exact_configuration_without_source_loss(case, image):
    saved = save_package(image)
    changed = f.save('p', 'product', body(saved, packaging=saved['packaging'] | {'texts': ['ซื้อเลย', *p.TEXTS[1:]]}))
    assert changed['signature'] != saved['signature']
    history = list((case.root / 'finishing-history').glob('*.json'))
    assert len(history) == 1
    archived = json.loads(history[0].read_text(encoding='utf-8'))
    assert archived['packaging']['texts'] == p.TEXTS and archived['packaging_image_hashes'][image['id']] == image['sha256']
    # Explicit recovery from the retained record, not an automatic repair.
    shutil.copyfile(history[0], case.root / 'finishing.json')
    restored = f.get('p', 'product', include_music=False)
    assert restored['signature'] == saved['signature'] and not restored['stale']
    assert f.image_artifact('p', 'product', image['id']).read_bytes() == png()


def test_new_audio_and_package_share_one_signed_freeze(case, image, tmp_path):
    value = f.get('p', 'product', include_music=False)
    asset = f.catalog('p', 'product')['items'][0]['id']
    saved = f.save('p', 'product', body(value, packaging=enabled(value, image),
        style=value['style'] | {'margin_v': 480}, bgm_segments=[
            {'id': 'M1', 'enabled': True, 'asset_id': asset, 'start': 0, 'end': 1, 'source_start': 0},
            {'id': 'M2', 'enabled': True, 'asset_id': asset, 'start': 2, 'end': 3.2, 'source_start': 1}],
        effects=[{'id': 'E1', 'enabled': True, 'asset_id': 'notice_soft', 'start': 2, 'gain_db': -18}]))
    assert not saved['stale'] and all(x['source_sha256'] for x in saved['bgm_segments'])
    root = tmp_path / 'complete'; root.mkdir()
    shutil.copyfile(case.voice, root / 'voiceover.wav')
    frozen, hashes = f.freeze(root, f.render_config('p', 'product', case.master), saved['slots'])
    assert 'audio-manifest.json' in hashes and 'packaging-image-1.png' in hashes
    assert len(frozen['audio_manifest']['clips']) == 3
    output = f.mix_audio(root, frozen, 102400, FF)
    assert output.exists() and (root / 'voiceover.wav').read_bytes() == case.voice.read_bytes()
    explicit_off = f.save('p', 'product', body(saved, bgm_segments=[], effects=[]))
    assert explicit_off['signature'] != saved['signature'] and explicit_off['bgm_segments'] == []
