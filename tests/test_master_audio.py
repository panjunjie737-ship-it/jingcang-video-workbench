"""Real PCM/FFmpeg regression checks; no external API or TTS calls."""
from array import array
import json
import math
import wave

import pytest

from workbench import audio_timeline, framework_intake, master_audio, production, service


@pytest.fixture
def audio_source(tmp_path_factory, monkeypatch):
    tmp_path = tmp_path_factory.mktemp('ma')
    identifier, product = '12345678-1234-1234-1234-123456789abc', 'product-one'
    monkeypatch.setattr(service, 'settings', lambda: {'data': tmp_path})
    root = production.folder(identifier)
    root.mkdir(parents=True)
    state = {'id': identifier, 'product_id': product, 'stage': 'audio_ready'}
    service.atomic_json(root / 'state.json', state)
    # One clear internal silence and one intentional shorter pause that should
    # remain below the 250 ms detection threshold.
    values = array('h')
    for seconds, tone in [(0.7, True), (.5, False), (.7, True), (.15, False), (.6, True)]:
        count = round(seconds * 32000)
        values.extend(round(12000 * math.sin(2 * math.pi * 440 * i / 32000)) if tone else 0 for i in range(count))
    source = root / 'S001.wav'
    master_audio._write_wav(source, values.tobytes())
    (root / 'voiceover.wav').write_bytes(source.read_bytes())
    (root / 'zh.srt').write_text('保留完整中文文案', encoding='utf-8')
    (root / 'th.srt').write_text('เก็บข้อความภาษาไทย', encoding='utf-8')
    slot = {'id': 'S001', 'voice': 'S001.wav', 'voice_sha256': service.file_hash(source),
            'speaker': '女租客', 'zh': '先清洁，再看效果。', 'th': 'ทำความสะอาดก่อน แล้วดูผลลัพธ์',
            'start_sample': 0, 'end_sample': len(values)}
    signature = {'value': 'a' * 64}
    def load(i, p):
        production.read(i, p)
        return state, root, {'slots': [slot]}, signature['value']
    monkeypatch.setattr(audio_timeline, 'load', load)
    return identifier, product, root, source, slot, signature


def require_ffmpeg():
    if not framework_intake.FFMPEG.is_file():
        pytest.skip('Real FFmpeg installation required for audio audition test')


def request(info, **changes):
    return {'source_signature': info['source_signature'], 'candidate_ids': [], 'speed': 1} | changes


def snapshot(root):
    return {p.name: p.read_bytes() for p in root.iterdir() if p.is_file()}


def test_detect_real_silence_without_inventing_semantic_splits_or_mutating_sources(audio_source):
    require_ffmpeg()
    identifier, product, root, source, slot, _ = audio_source
    before = snapshot(root)
    result = master_audio.get(identifier, product, 'S001')
    assert snapshot(root) == before
    assert result['source_duration'] == 2.65
    assert result['zh'] == slot['zh'] and result['th'] == slot['th']
    assert result['semantic_segments'] == [] and result['text_scope'] == 'whole_script_row'
    assert result['preview_only'] and not result['committed']
    assert len(result['candidates']) == 1
    candidate = result['candidates'][0]
    assert abs(candidate['start'] - .7) < .005 and abs(candidate['end'] - 1.2) < .005
    assert .195 < candidate['removable_seconds'] < .205
    assert not candidate['reviewed'] and candidate['kind'] == 'low_volume_silence'
    assert len(result['waveform']) == 192
    assert master_audio.artifact(identifier, product, 'S001', 'source') == source


def test_exact_sample_cut_edit_map_cache_and_restore(audio_source, monkeypatch):
    require_ffmpeg()
    identifier, product, root, source, _, _ = audio_source
    before = snapshot(root)
    info = master_audio.get(identifier, product, 'S001')
    candidate = info['candidates'][0]
    options = request(info, candidate_ids=[candidate['id']])
    result = master_audio.preview(identifier, product, 'S001', options)
    path = master_audio.artifact(identifier, product, 'S001', result['preview_id'])
    count = audio_timeline.samples(path)
    assert count == info['source_samples'] - result['removed_samples'] == result['total_samples']
    assert result['duration'] == count / 32000 and result['duration_delta'] < 0
    mapping = result['edit_map']
    assert len(mapping) == 2
    assert mapping[0]['source_start_sample'] == mapping[0]['preview_start_sample'] == 0
    assert mapping[0]['source_end_sample'] == candidate['cut_start_sample']
    assert mapping[1]['source_start_sample'] == candidate['cut_end_sample']
    assert mapping[0]['preview_end_sample'] == mapping[1]['preview_start_sample']
    assert mapping[-1]['preview_end_sample'] == count
    assert mapping[-1]['source_end_sample'] == info['source_samples']
    source_pcm, preview_pcm = master_audio._pcm(source), master_audio._pcm(path)
    assert preview_pcm == (source_pcm[:candidate['cut_start_sample'] * 2] + source_pcm[candidate['cut_end_sample'] * 2:])
    monkeypatch.setattr(master_audio, '_run', lambda *a, **kw: pytest.fail('cache must avoid FFmpeg'))
    cached = master_audio.preview(identifier, product, 'S001', options)
    assert cached['cache_hit'] and cached['preview_id'] == result['preview_id']
    restored = master_audio.preview(identifier, product, 'S001', request(info))
    assert master_audio.artifact(identifier, product, 'S001', restored['preview_id']).read_bytes() == source.read_bytes()
    assert restored['duration'] == info['source_duration'] and restored['removed_samples'] == 0
    assert snapshot(root) == before


def test_atempo_measured_mapping_and_pitch_are_preserved(audio_source):
    require_ffmpeg()
    identifier, product, root, source, _, _ = audio_source
    before = snapshot(root)
    info = master_audio.get(identifier, product, 'S001')
    candidate = info['candidates'][0]
    result = master_audio.preview(identifier, product, 'S001', request(info, candidate_ids=[candidate['id']], speed=1.2))
    path = master_audio.artifact(identifier, product, 'S001', result['preview_id'])
    assert result['pitch_preserved'] and result['total_samples'] == audio_timeline.samples(path)
    ideal = (info['source_samples'] - result['removed_samples']) / 32000 / 1.2
    assert abs(result['duration'] - ideal) < .07
    assert result['edit_map'][0]['preview_end_sample'] == result['edit_map'][1]['preview_start_sample']
    assert result['edit_map'][-1]['preview_end_sample'] == result['total_samples']
    # Verify sustained 440 Hz remains 440 Hz; changing playback rate alone
    # would move it to 528 Hz. Use a stable interior 0.3 second window.
    values = array('h', master_audio._pcm(path))[3200:12800]
    upward = sum(a <= 0 < b for a, b in zip(values, values[1:]))
    frequency = upward / (len(values) / 32000)
    assert 425 < frequency < 455
    assert snapshot(root) == before


@pytest.mark.parametrize('change', [
    {'source_signature': 'bad'}, {'speed': True}, {'speed': float('nan')}, {'speed': float('inf')},
    {'speed': .79}, {'speed': 1.251}, {'speed': '1.0'}, {'candidate_ids': '../anything'},
    {'candidate_ids': ['../audio.wav']}, {'candidate_ids': ['a' * 24] * 2},
    {'candidate_ids': ['a' * 24] * 25}, {'path': '../voiceover.wav'}, {'cut_start': 0},
])
def test_reject_malformed_options_before_processing(audio_source, change):
    identifier, product, root, _, _, _ = audio_source
    before = snapshot(root)
    with pytest.raises(service.DomainError) as error:
        master_audio.preview(identifier, product, 'S001', {'source_signature': 'a' * 64, 'candidate_ids': [], 'speed': 1} | change)
    assert error.value.status == 422 and snapshot(root) == before
    assert not (root / 'audio-previews').exists()


def test_ownership_stale_signature_unknown_candidate_and_path_traversal(audio_source):
    require_ffmpeg()
    identifier, product, root, _, _, signature = audio_source
    info = master_audio.get(identifier, product, 'S001')
    with pytest.raises(service.DomainError, match='不属于'):
        master_audio.get(identifier, 'other-product', 'S001')
    with pytest.raises(service.DomainError):
        master_audio.get(identifier, product, '../S001')
    with pytest.raises(service.DomainError):
        master_audio.get(identifier, product, 'S099')
    with pytest.raises(service.DomainError, match='候选已过期'):
        master_audio.preview(identifier, product, 'S001', request(info, candidate_ids=['a' * 24]))
    for preview_id, leaf in [('../source', 'audio.wav'), ('source', '../state.json'), ('a' * 64, 'state.json')]:
        with pytest.raises(service.DomainError):
            master_audio.artifact(identifier, product, 'S001', preview_id, leaf)
    signature['value'] = 'b' * 64
    with pytest.raises(service.DomainError, match='版本已变化'):
        master_audio.preview(identifier, product, 'S001', request(info))


def test_changed_source_rejected_and_corrupt_preview_never_served(audio_source):
    require_ffmpeg()
    identifier, product, _, source, _, _ = audio_source
    info = master_audio.get(identifier, product, 'S001')
    result = master_audio.preview(identifier, product, 'S001', request(info))
    preview_file = master_audio.artifact(identifier, product, 'S001', result['preview_id'])
    preview_file.write_bytes(b'broken')
    with pytest.raises(service.DomainError, match='文件缺失或变化'):
        master_audio.artifact(identifier, product, 'S001', result['preview_id'])
    replacement = master_audio.preview(identifier, product, 'S001', request(info))
    assert not replacement['cache_hit'] and preview_file.read_bytes() == source.read_bytes()
    pcm = master_audio._pcm(source)
    master_audio._write_wav(source, pcm[:-2] + b'\x01\x00')
    with pytest.raises(service.DomainError, match='原口播已变化'):
        master_audio.get(identifier, product, 'S001')


def test_version_change_during_render_never_commits_preview(audio_source, monkeypatch):
    require_ffmpeg()
    identifier, product, root, _, _, signature = audio_source
    info = master_audio.get(identifier, product, 'S001')
    before = snapshot(root)
    original = master_audio._render
    def changed(*args):
        result = original(*args)
        signature['value'] = 'b' * 64
        return result
    monkeypatch.setattr(master_audio, '_render', changed)
    with pytest.raises(service.DomainError, match='处理期间口播版本已变化'):
        master_audio.preview(identifier, product, 'S001', request(info, speed=1.1))
    assert snapshot(root) == before
    assert not list((root / 'audio-previews').rglob('preview.json'))
    assert not list((root / 'audio-previews').rglob('work-*'))


def test_corrupt_analysis_rebuilt_and_candidate_limit_is_explicit(audio_source, monkeypatch):
    require_ffmpeg()
    identifier, product, root, _, _, _ = audio_source
    info = master_audio.get(identifier, product, 'S001')
    analysis = next((root / 'audio-previews').rglob('analysis.json'))
    stored = json.loads(analysis.read_text(encoding='utf-8'))
    stored['candidates'][0]['cut_end_sample'] = 999999999
    service.atomic_json(analysis, stored)
    fixed = master_audio.get(identifier, product, 'S001')
    assert fixed['candidates'] == info['candidates']
    log = '\n'.join(f'silence_start: {i}\nsilence_end: {i + .5}' for i in range(30))
    monkeypatch.setattr(master_audio, '_run', lambda *a, **kw: log)
    candidates, limited = master_audio._detect(None, 32 * 32000, 'a' * 64, 'S001')
    assert limited and len(candidates) == 24


def test_conservative_boundary_padding_and_short_internal_pauses(monkeypatch):
    log = '\n'.join(['silence_start: 0', 'silence_end: 0.4',
                     'silence_start: 1', 'silence_end: 1.26',
                     'silence_start: 2', 'silence_end: 2.5',
                     'silence_start: 3.6', 'silence_end: 4'])
    monkeypatch.setattr(master_audio, '_run', lambda *a, **kw: log)
    candidates, limited = master_audio._detect(None, 4 * 32000, 'a' * 64, 'S001')
    assert not limited and len(candidates) == 3
    leading, internal, trailing = candidates
    assert leading['edge'] == 'leading' and leading['cut_start'] == 0 and leading['cut_end'] == .28
    assert internal['edge'] == 'internal' and internal['cut_start'] == 2.15 and internal['cut_end'] == 2.35
    assert trailing['edge'] == 'trailing' and trailing['cut_start'] == 3.72 and trailing['cut_end'] == 4
    spans = master_audio._kept_ranges(4 * 32000, candidates)
    assert spans[0][0] == 8960 and spans[-1][1] == 119040
    assert sum(e - s for s, e in spans) + sum(c['cut_end_sample'] - c['cut_start_sample'] for c in candidates) == 4 * 32000


def test_preview_capacity_and_disk_space_are_bounded_without_deleting_sources(audio_source, monkeypatch):
    require_ffmpeg()
    from types import SimpleNamespace
    identifier, product, root, source, _, _ = audio_source
    info = master_audio.get(identifier, product, 'S001')
    before = snapshot(root)
    monkeypatch.setattr(master_audio.shutil, 'disk_usage', lambda p: SimpleNamespace(free=1))
    with pytest.raises(service.DomainError) as error:
        master_audio.preview(identifier, product, 'S001', request(info))
    assert error.value.status == 507
    monkeypatch.setattr(master_audio.shutil, 'disk_usage', lambda p: SimpleNamespace(free=1024 ** 3))
    first = master_audio.preview(identifier, product, 'S001', request(info))
    monkeypatch.setattr(master_audio, 'MAX_PREVIEWS', 1)
    assert master_audio.preview(identifier, product, 'S001', request(info))['cache_hit']
    with pytest.raises(service.DomainError) as error:
        master_audio.preview(identifier, product, 'S001', request(info, speed=1.05))
    assert error.value.status == 429
    assert master_audio.artifact(identifier, product, 'S001', 'source') == source
    assert master_audio.artifact(identifier, product, 'S001', first['preview_id']).exists()
    assert snapshot(root) == before
