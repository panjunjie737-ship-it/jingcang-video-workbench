import copy
import json
import math
import struct
import subprocess
import wave
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from workbench import finishing as f, production, service, batch_render_worker, master_render

ENGINE = Path(r'F:\视频素材\素材库引擎')
FF = ENGINE / 'tools/ffmpeg/bin/ffmpeg.exe'


def wav(path, seconds, frequency=310, silence=False):
    with wave.open(str(path), 'wb') as stream:
        stream.setparams((1, 2, 32000, 0, 'NONE', 'not compressed'))
        stream.writeframes(b''.join(struct.pack('<h', 0 if silence else int(5000 * math.sin(i * frequency * 2 * math.pi / 32000)))
                                   for i in range(round(seconds * 32000))))


@pytest.fixture
def case(tmp_path, monkeypatch):
    data = tmp_path / 'data'; root = data / 'p'; root.mkdir(parents=True)
    music = tmp_path / 'music'; music.mkdir()
    monkeypatch.setattr(f, 'MUSIC_ROOT', music)
    monkeypatch.setattr(service, 'settings', lambda: {'data': data, 'engine': ENGINE})
    monkeypatch.setattr(production, 'folder', lambda identifier: data / identifier)
    def owner(identifier, product):
        if (identifier, product) != ('p', 'product'):
            raise service.DomainError('任务不属于该产品', 409)
        return {}
    monkeypatch.setattr(production, 'read', owner)
    slots = [dict(kind='voice', id='S001', start_sample=0, end_sample=32000, zh='第一句', th='สวัสดีค่ะ', speaker='甲'),
             dict(kind='voice', id='S002', start_sample=64000, end_sample=102400, zh='第二句', th='ดูตรงนี้ค่ะ', speaker='乙')]
    master = {'production_id': 'p', 'product_id': 'product', 'document_digest': 'a' * 64,
              'audio_signature': 'b' * 64, 'audio': {'ready': True},
              'master_audio': {'signature': 'c' * 64, 'ready': True, 'sample_rate': 32000, 'total_samples': 102400},
              'timeline': slots, 'master_structure': {}}
    monkeypatch.setattr(f.master_workspace, 'get', lambda *args: master)
    monkeypatch.setattr(f.master_structure, 'enrich', lambda *args: master)
    voice = root / 'source-voice.wav'; wav(voice, 3.2)
    monkeypatch.setattr(f, '_audio_source', lambda *args: voice)
    wav(music / 'local-song.wav', 4, frequency=120)
    return SimpleNamespace(root=root, music=music, master=master, voice=voice)


def body(value, **changes):
    return {k: copy.deepcopy(value[k]) for k in ('revision', 'master_signature', 'captions', 'style', 'bgm')} | changes


def enable(value, asset):
    return body(value, bgm=value['bgm'] | {'enabled': True, 'asset_id': asset, 'start': 0, 'end': 3.2})


def test_defaults_are_read_only_and_old_render_compatible(case):
    value = f.get('p', 'product', include_music=False)
    assert value['revision'] == 0 and value['saved'] is False and not value['stale']
    assert [x['start'] for x in value['captions']] == [0, 2]
    assert [x['speaker'] for x in value['slots']] == ['甲', '乙']
    assert not value['bgm']['enabled'] and value['effects'] == []
    assert f.render_config('p', 'product', case.master) is None
    assert not (case.root / 'finishing.json').exists()


def test_save_display_only_revision_conflict_and_history(case):
    value = f.get('p', 'product', include_music=False)
    update = body(value)
    update['captions'][0]['text'] = 'สวัสดี\nดูตรงนี้'
    saved = f.save('p', 'product', update)
    assert saved['revision'] == 1 and case.master['timeline'][0]['th'] == 'สวัสดีค่ะ'
    assert any('S001' in w and '不同' in w for w in saved['warnings'])
    assert f.subtitle('p', 'product', 'th') == f.srt_text(saved['captions'])
    with pytest.raises(service.DomainError, match='其他页面'):
        f.save('p', 'product', update)
    again = f.save('p', 'product', body(saved))
    assert again['signature'] == saved['signature']
    assert len(list((case.root / 'finishing-history').glob('*.json'))) == 1
    with pytest.raises(service.DomainError, match='不属于'):
        f.get('p', 'foreign', include_music=False)


@pytest.mark.parametrize('change', [
    lambda x: x['captions'][0].update(start=-1),
    lambda x: x['captions'][0].update(end=1.5),
    lambda x: x['captions'][0].update(start=float('nan')),
    lambda x: x['captions'][0].update(slot_id='foreign'),
    lambda x: x['captions'][0].update(text='one\ntwo\nthree'),
    lambda x: x['captions'].pop(),
    lambda x: x['captions'].reverse(),
    lambda x: x['style'].update(font_size=10000),
    lambda x: x['bgm'].update(path='D:/private.wav'),
    lambda x: x['bgm'].update(gain_db=float('inf')),
])
def test_rejects_bad_times_paths_and_parameters(case, change):
    update = body(f.get('p', 'product', include_music=False)); change(update)
    with pytest.raises(service.DomainError):
        f.save('p', 'product', update)
    assert not (case.root / 'finishing.json').exists()


def test_bgm_directory_index_and_source_bounds(case):
    if not FF.exists(): pytest.skip('local FFmpeg required')
    catalog = f.catalog('p', 'product')
    assert len(catalog['items']) == 1
    item = catalog['items'][0]
    assert item['name'] == 'local-song.wav' and abs(item['duration'] - 4) < .001
    assert 'path' not in item and str(case.music) not in json.dumps(catalog)
    assert f.bgm_audio('p', 'product', item['id']) == case.music / 'local-song.wav'
    with pytest.raises(service.DomainError): f.bgm_audio('p', 'product', '../private')
    with pytest.raises(service.DomainError): f.bgm_audio('p', 'foreign', item['id'])
    value = f.get('p', 'product', include_music=False)
    update = enable(value, item['id']); update['bgm']['source_start'] = 2
    with pytest.raises(service.DomainError, match='不足'): f.save('p', 'product', update)
    saved = f.save('p', 'product', enable(value, item['id']))
    assert not saved['stale'] and saved['bgm_sha256']
    wav(case.music / 'local-song.wav', 4, frequency=150)
    assert f.get('p', 'product', include_music=False)['stale']
    with pytest.raises(service.DomainError, match='重新核对'):
        f.render_config('p', 'product', case.master)


def test_stale_rebuild_preserves_manual_text_and_requires_review(case):
    value = f.get('p', 'product', include_music=False)
    update = body(value); update['captions'][0]['text'] = 'ข้อความใหม่'
    saved = f.save('p', 'product', update)
    case.master['audio_signature'] = 'd' * 64
    case.master['timeline'][0]['end_sample'] = 40000
    stale = f.get('p', 'product', include_music=False)
    assert stale['stale'] and stale['captions'][0]['text'] == 'ข้อความใหม่'
    with pytest.raises(service.DomainError, match='时轴已变化'):
        f.save('p', 'product', body(saved))
    with pytest.raises(service.DomainError): f.subtitle('p', 'product', 'th')
    rebuilt = f.save('p', 'product', {'revision': stale['revision'], 'master_signature': stale['master_signature'], 'rebuild': True})
    assert rebuilt['captions'][0]['end'] == 1.25 and rebuilt['captions'][0]['text'] == 'ข้อความใหม่'
    assert rebuilt['needs_review'] and rebuilt['stale']
    with pytest.raises(service.DomainError): f.render_config('p', 'product', case.master)
    checked = f.save('p', 'product', body(rebuilt))
    assert not checked['stale'] and not checked['needs_review']


def test_concurrent_saves_cannot_silently_overwrite_each_other(case):
    first = body(f.get('p', 'product', include_music=False))
    second = copy.deepcopy(first)
    first['style']['font_size'] = 42
    second['style']['font_size'] = 44
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(f.save, 'p', 'product', payload) for payload in (first, second)]
    winners, rejected = [], []
    for future in futures:
        try:
            winners.append(future.result())
        except service.DomainError as error:
            rejected.append(error)
    assert len(winners) == len(rejected) == 1 and rejected[0].status == 409
    current = f.get('p', 'product', include_music=False)
    assert current['revision'] == 1 and current['style'] == winners[0]['style']


def test_rebuild_keeps_out_of_bounds_music_editable_instead_of_deadlocking(case):
    if not FF.exists(): pytest.skip('local FFmpeg required')
    value = f.get('p', 'product', include_music=False)
    saved = f.save('p', 'product', enable(value, f.catalog('p', 'product')['items'][0]['id']))
    case.master['audio_signature'] = 'd' * 64
    case.master['master_audio']['total_samples'] = 96000
    case.master['timeline'][1]['end_sample'] = 96000
    stale = f.get('p', 'product', include_music=False)
    rebuilt = f.save('p', 'product', {'revision': stale['revision'], 'master_signature': stale['master_signature'], 'rebuild': True})
    assert rebuilt['bgm']['enabled'] and rebuilt['bgm']['end'] == 3.2
    assert rebuilt['needs_review'] and rebuilt['stale'] and rebuilt['binding'] == rebuilt['current_binding']
    assert any('没有自动裁剪' in reason for reason in rebuilt['reasons'])
    with pytest.raises(service.DomainError, match='超出'):
        f.save('p', 'product', body(rebuilt))
    update = body(rebuilt); update['bgm']['end'] = 3
    assert not f.save('p', 'product', update)['stale']


def test_odd_32000hz_sample_boundaries_roundtrip_legacy_save_and_rebuild(case):
    first, second = case.master['timeline']
    first.update(start_sample=1, end_sample=32001)
    second.update(start_sample=64005, end_sample=102399)
    value = f.get('p', 'product', include_music=False)
    saved = f.save('p', 'product', body(value))
    # Simulate the already persisted v1 seven-decimal representation observed
    # by integration: an exact boundary rounded 50 ns below the slot start.
    record = json.loads((case.root / 'finishing.json').read_text(encoding='utf-8'))
    for cue in record['captions']:
        cue['start'], cue['end'] = round(cue['start'], 7), round(cue['end'], 7)
    record['record_hash'] = f.digest({k: v for k, v in record.items() if k != 'record_hash'})
    service.atomic_json(case.root / 'finishing.json', record)
    legacy = f.get('p', 'product', include_music=False)
    assert 0 < legacy['slots'][1]['start'] - legacy['captions'][1]['start'] < 1e-7
    for _ in range(3):
        legacy = f.save('p', 'product', body(legacy))
        for cue, slot in zip(legacy['captions'], legacy['slots']):
            assert cue['start'] == slot['start'] and cue['end'] == slot['end']
    # Audio edits move those boundaries to different odd sample indices.
    case.master['audio_signature'] = 'd' * 64
    first.update(start_sample=3, end_sample=32003)
    second.update(start_sample=64007, end_sample=102397)
    stale = f.get('p', 'product', include_music=False)
    rebuilt = f.save('p', 'product', {'revision': stale['revision'], 'master_signature': stale['master_signature'], 'rebuild': True})
    checked = f.save('p', 'product', body(rebuilt))
    assert not checked['stale']
    for cue, slot in zip(checked['captions'], checked['slots']):
        assert cue['start'] == slot['start'] and cue['end'] == slot['end']
    # A real one-sample error remains rejected; tolerance is not a loose clamp.
    bad = body(checked); bad['captions'][0]['start'] -= 1 / 32000
    with pytest.raises(service.DomainError, match='对应口播段内'):
        f.save('p', 'product', bad)


def test_real_mix_and_preview_preserve_samples_source_and_subtitles(case):
    if not FF.exists(): pytest.skip('local FFmpeg required')
    original = case.voice.read_bytes()
    item = f.catalog('p', 'product')['items'][0]
    value = f.get('p', 'product', include_music=False)
    saved = f.save('p', 'product', enable(value, item['id']))
    result = f.preview('p', 'product', {'revision': saved['revision'], 'signature': saved['signature']})
    path = f.preview_artifact('p', 'product', result['preview_id'])
    with wave.open(str(path), 'rb') as stream:
        assert (stream.getnframes(), stream.getframerate(), stream.getnchannels()) == (102400, 32000, 1)
    assert case.voice.read_bytes() == original and path.read_bytes() != original
    frozen = json.loads((path.parent / 'finishing.json').read_text(encoding='utf-8'))
    assert (path.parent / 'th.srt').read_text(encoding='utf-8') == f.subtitle('p', 'product', 'th')
    assert frozen['bgm']['ducking'] and result['duration'] == 3.2
    assert f.preview('p', 'product', {'revision': saved['revision'], 'signature': saved['signature']}) == result
    with pytest.raises(service.DomainError): f.preview_artifact('p', 'foreign', result['preview_id'])
    with pytest.raises(service.DomainError): f.preview_artifact('p', 'product', '../file')
    path.write_bytes(b'changed')
    with pytest.raises(service.DomainError): f.preview_artifact('p', 'product', result['preview_id'])


def test_ass_uses_same_explicit_cues_without_splitting_thai_marks(case):
    value = f.get('p', 'product', include_music=False)
    value['captions'][0]['text'] = 'ดูตรงนี้ค่ะ\nทดสอบ{\\pos(1,1)}'
    from workbench import voiced_render
    font = voiced_render.thai_font()
    import shutil
    shutil.copyfile(font['path'], case.root / 'ThaiFont.ttf')
    batch_render_worker.make_ass(case.root, {'font': font, 'finishing': value})
    text = (case.root / 'captions.ass').read_text(encoding='utf-8')
    assert r'ดูตรงนี้ค่ะ\Nทดสอบ（／pos(1,1)）' in text
    assert '0:00:02.00,0:00:03.20' in text
    assert ',40,' in text and ',50,120,260,' in text


def test_real_music_ducks_only_with_voice_and_mix_does_not_clip(case):
    if not FF.exists(): pytest.skip('local FFmpeg required')
    # A voice gap has music but no speech. Isolate the music tone by correlation,
    # rather than comparing total RMS (which would mostly measure narration).
    with wave.open(str(case.voice), 'wb') as stream:
        stream.setparams((1, 2, 32000, 0, 'NONE', 'not compressed'))
        samples = [0 if 32000 <= i < 64000 else int(5000 * math.sin(i * 310 * 2 * math.pi / 32000)) for i in range(102400)]
        stream.writeframes(struct.pack('<' + 'h' * len(samples), *samples))
    value = f.get('p', 'product', include_music=False)
    saved = f.save('p', 'product', enable(value, f.catalog('p', 'product')['items'][0]['id']))
    result = f.preview('p', 'product', {'revision': saved['revision'], 'signature': saved['signature']})
    with wave.open(str(f.preview_artifact('p', 'product', result['preview_id'])), 'rb') as stream:
        pcm = struct.unpack('<' + 'h' * stream.getnframes(), stream.readframes(stream.getnframes()))
    def music_amplitude(start, end):
        a, b = round(start * 32000), round(end * 32000)
        real = sum(pcm[i] * math.cos(i * 120 * 2 * math.pi / 32000) for i in range(a, b))
        imag = sum(pcm[i] * math.sin(i * 120 * 2 * math.pi / 32000) for i in range(a, b))
        return math.hypot(real, imag) * 2 / (b-a)
    assert music_amplitude(1.6, 1.9) > music_amplitude(.5, .8) * 1.4
    assert max(abs(x) for x in pcm) <= 30000


from test_master_render import case as render_case, REAL_CONTEXT


def test_finish_content_changes_render_signature_but_revision_does_not(render_case, monkeypatch):
    c = render_case
    c.master.update(document_digest='a'*64, timeline=[dict(row, kind='voice') for row in c.plan['slots']])
    c.master['audio']['ready'] = True
    c.master['master_audio'].update(ready=True, total_samples=c.plan['total_samples'], sample_rate=32000)
    monkeypatch.setattr(f.master_workspace, 'get', lambda *args: c.master)
    monkeypatch.setattr(f.master_structure, 'enrich', lambda *args: c.master)
    monkeypatch.setattr(master_render.master_picture, 'enrich', lambda *args: c.master)
    monkeypatch.setattr(master_render.master_render_plan, 'compile', lambda *args: copy.deepcopy(c.plan))
    before = REAL_CONTEXT('p', 'product')[3]
    saved = f.save('p', 'product', body(f.get('p', 'product', include_music=False)))
    first = REAL_CONTEXT('p', 'product')[3]
    assert first != before
    saved = f.save('p', 'product', body(saved))
    assert REAL_CONTEXT('p', 'product')[3] == first
    update = body(saved); update['style']['font_size'] = 44
    f.save('p', 'product', update)
    assert REAL_CONTEXT('p', 'product')[3] != first


def test_stale_finishing_status_shows_all_gates_but_start_stays_blocked(render_case, monkeypatch):
    c = render_case
    c.master.update(document_digest='a'*64, timeline=[dict(row, kind='voice') for row in c.plan['slots']])
    c.master['audio']['ready'] = True
    c.master['master_audio'].update(ready=True, total_samples=c.plan['total_samples'], sample_rate=32000)
    monkeypatch.setattr(f.master_workspace, 'get', lambda *args: c.master)
    monkeypatch.setattr(f.master_structure, 'enrich', lambda *args: c.master)
    monkeypatch.setattr(master_render.master_picture, 'enrich', lambda *args: c.master)
    monkeypatch.setattr(master_render.master_render_plan, 'compile', lambda *args: copy.deepcopy(c.plan))
    monkeypatch.setattr(master_render, 'context', REAL_CONTEXT)
    saved = f.save('p', 'product', body(f.get('p', 'product', include_music=False)))
    before = master_render.get('p', 'product')['render_signature']
    c.master['audio_signature'] = 'd' * 64
    c.master['audio_edit_reviews'] = [{'slot_id': 'S001', 'reason': '采用新气口'}]
    value = master_render.get('p', 'product')
    assert value['render_signature'] != before
    assert not value['readiness']['can_render_review']
    reasons = value['readiness']['blocking_reasons']
    assert any('重新核对音画' in reason for reason in reasons)
    assert any('字幕配乐需重新核对' in reason for reason in reasons)
    with pytest.raises(service.DomainError, match='母版尚不能完整导出'):
        master_render.start('p', 'product', value['render_signature'])
    assert not (c.root / 'master-renders').exists()
    assert f.get('p', 'product', include_music=False)['revision'] == saved['revision']
    assert c.master['audio_edit_reviews']


def test_actual_master_worker_burns_saved_cues_and_mixes_bgm(render_case, monkeypatch, tmp_path):
    c = render_case
    music = tmp_path / 'music'; music.mkdir(); wav(music / 'bgm.wav', 3, 120)
    monkeypatch.setattr(f, 'MUSIC_ROOT', music)
    c.master.update(document_digest='a'*64, timeline=[dict(row, kind='voice') for row in c.plan['slots']])
    c.master['audio']['ready'] = True
    c.master['master_audio'].update(ready=True, total_samples=c.plan['total_samples'], sample_rate=32000)
    monkeypatch.setattr(f.master_workspace, 'get', lambda *args: c.master)
    monkeypatch.setattr(f.master_structure, 'enrich', lambda *args: c.master)
    value = f.get('p', 'product', include_music=False)
    update = body(value)
    update['captions'][0]['text'] = 'ดูตรงนี้\nทดสอบ'
    update['bgm'].update(enabled=True, asset_id=f.catalog('p', 'product')['items'][0]['id'], start=.2, end=2.0)
    saved = f.save('p', 'product', update)
    c.plan['finishing'] = f.render_config('p', 'product', c.master)
    master_render.start('p', 'product', c.signature)
    out = master_render.folder('p', c.signature[:32])
    batch_render_worker.main(out / 'request.json')
    state = master_render.get('p', 'product')
    assert state['status'] == 'ready' and abs(state['outputs'][0]['audio_duration'] - 2.07) < 1 / 32000
    manifest = json.loads((out / 'manifest.json').read_text(encoding='utf-8'))
    assert manifest['finishing']['signature'] == saved['signature']
    assert manifest['mixed_audio']['total_samples'] == 66240
    assert (out / 'th.srt').read_text(encoding='utf-8') == f.subtitle('p', 'product', 'th')
    assert r'ดูตรงนี้\Nทดสอบ' in (out / 'captions.ass').read_text(encoding='utf-8')
    assert (out / 'voiceover.wav').read_bytes() == (c.audio / 'voiceover.wav').read_bytes()
    assert (out / 'mixed-audio.wav').read_bytes() != (out / 'voiceover.wav').read_bytes()
    with zipfile.ZipFile(out / 'master-video.zip') as bundle:
        assert {'mixed-audio.wav', 'captions.ass', 'finishing.json', 'bgm-source.wav', 'th.srt'} <= set(bundle.namelist())
        assert bundle.read('th.srt') == (out / 'th.srt').read_bytes()



def test_aligned_subtitle_defaults_exclude_leading_and_trailing_silence(case):
    case.master['timeline'][0].update(speech_start_sample=6400, speech_end_sample=25600)
    value = f.get('p', 'product', include_music=False)
    assert value['slots'][0]['start'] == .2
    assert value['slots'][0]['end'] == .8
    assert value['captions'][0]['start'] == .2
    assert value['captions'][0]['end'] == .8
    assert case.master['timeline'][0]['start_sample'] == 0


def test_caption_master_reads_applied_alignment(case, monkeypatch):
    seen = []
    def enrich(identifier, product_id, master):
        seen.append((identifier, product_id))
        result = copy.deepcopy(master)
        result['timeline'][0].update(speech_start_sample=6400, speech_end_sample=25600)
        return result
    monkeypatch.setattr(f.master_alignment, 'enrich', enrich)
    _, slots, _, _ = f._master('p', 'product')
    assert seen == [('p', 'product')]
    assert (slots[0]['start'], slots[0]['end']) == (.2, .8)


def test_caption_master_rejects_speech_outside_segment(case):
    case.master['timeline'][0].update(speech_start_sample=6400, speech_end_sample=32001)
    with pytest.raises(service.DomainError, match='发声范围'):
        f._master('p', 'product')
