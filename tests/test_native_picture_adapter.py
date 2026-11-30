"""Self-contained multivideo drafts; all outputs and media are pytest fixtures."""
import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import wave

import pytest

ROOT = Path(__file__).resolve().parents[1]
FFMPEG = Path('F:/视频素材/素材库引擎/tools/ffmpeg/bin/ffmpeg.exe')
FFPROBE = FFMPEG.with_name('ffprobe.exe')


@pytest.fixture(scope='module')
def native():
    path = ROOT / 'workbench/native_picture_capcut.py'
    spec = importlib.util.spec_from_file_location('native_picture_under_test', path)
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture(scope='module')
def media(tmp_path_factory):
    root = tmp_path_factory.mktemp('multi-media')
    for name, color in [('original', 'blue'), ('asset', 'red')]:
        subprocess.run([str(FFMPEG), '-v', 'error', '-nostdin', '-f', 'lavfi', '-i',
            f'color=c={color}:s=160x240:r=30:d=3', '-c:v', 'libx264', '-pix_fmt', 'yuv420p',
            str(root / (name + '.mp4'))], check=True, capture_output=True, timeout=30,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    audio = root / 'voice.wav'
    with wave.open(str(audio), 'wb') as out:
        out.setnchannels(1); out.setsampwidth(2); out.setframerate(32000)
        out.writeframes(b'\x34\x12' * 32000)
    original = {'path': str(root / 'original.mp4'), 'sha256': sha(root / 'original.mp4')}
    asset = {'path': str(root / 'asset.mp4'), 'sha256': sha(root / 'asset.mp4')}
    plan = {'schema_version': 2, 'name': 'isolated multi source', 'fps': 30,
        'canvas': {'width': 160, 'height': 240}, 'source': original,
        'sources': {'original': copy.deepcopy(original), 'a' * 32: asset},
        'video_segments': [
            {'id': 'V1', 'source_id': 'original', 'source_start_us': 1000000, 'source_end_us': 2000000,
             'target_start_us': 0, 'target_end_us': 1250000,
             'approved_video_retime': True, 'retime_approval': 'TEST ONLY: explicit .8 speed'},
            {'id': 'V2', 'source_id': 'a' * 32, 'source_start_us': 500000, 'source_end_us': 1500000,
             'target_start_us': 1250000, 'target_end_us': 2250000},
            {'id': 'V3', 'source_id': 'original', 'source_start_us': 1000000, 'source_end_us': 1750000,
             'target_start_us': 2250000, 'target_end_us': 3000000}],
        'audio_rows': [{'id': 'A1', 'path': str(audio), 'sha256': sha(audio),
                        'target_start_us': 100000, 'target_end_us': 1100000}],
        'captions': {'zh': [{'id': 'C1', 'start_us': 100000, 'end_us': 1100000, 'text': '测试'}],
                     'th': [{'id': 'C1', 'start_us': 100000, 'end_us': 1100000, 'text': 'ทดสอบ'}]}}
    return root, plan


def test_multisource_roundtrip_preserves_source_identity_speed_audio_and_relocation(native, media, tmp_path):
    root, plan = media
    before = {p.name: sha(p) for p in root.iterdir()}
    output = tmp_path / 'draft'
    result = native.build(plan, output, FFPROBE)
    assert result['status'] == 'static_checks_passed' and result['app_open_verified'] is False
    assert native.validate_package(output, FFPROBE)['video_segments'] == 3
    saved = json.loads((output / 'plan.json').read_text(encoding='utf-8'))
    assert saved['schema_version'] == 2
    assert saved['source'] == saved['sources']['original']
    assert {k: sha(output / row['path']) for k, row in saved['sources'].items()} == {
        'original': plan['source']['sha256'], 'a' * 32: plan['sources']['a' * 32]['sha256']}
    content = json.loads((output / 'draft_content.json').read_text(encoding='utf-8'))
    materials = {m['id']: m for m in content['materials']['videos']}
    track = next(t for t in content['tracks'] if t['type'] == 'video')
    assert len(materials) == 2
    assert [s['speed'] for s in track['segments']] == [.8, 1, 1]
    assert [sha(Path(materials[s['material_id']]['path'])) for s in track['segments']] == [
        plan['source']['sha256'], plan['sources']['a' * 32]['sha256'], plan['source']['sha256']]
    assert [s['target_timerange'] for s in track['segments']] == [
        {'start': 0, 'duration': 1250000}, {'start': 1250000, 'duration': 1000000},
        {'start': 2250000, 'duration': 750000}]
    assert all(s['volume'] == 0 for s in track['segments'])
    assert sha(output / saved['audio_rows'][0]['path']) == plan['audio_rows'][0]['sha256']
    meta = json.loads((output / 'draft_meta_info.json').read_text(encoding='utf-8'))
    assert [m['metetype'] for m in meta['draft_materials'][0]['value']].count('video') == 2
    rebuilt = tmp_path / 'moved'
    native.build(saved, rebuilt, FFPROBE, base_dir=output)
    moved = json.loads((rebuilt / 'draft_content.json').read_text(encoding='utf-8'))
    assert all(Path(m['path']).is_relative_to(rebuilt) for kind in ('videos', 'audios') for m in moved['materials'][kind])
    assert native.validate_package(rebuilt, FFPROBE)['app_open_verified'] is False
    assert before == {p.name: sha(p) for p in root.iterdir()}


@pytest.mark.parametrize('change,match', [
    (lambda p: p['sources']['a' * 32].update(sha256='0' * 64), 'SHA256'),
    (lambda p: p['video_segments'][1].update(source_id='unknown'), 'source'),
    (lambda p: p['video_segments'][1].update(source_end_us=4000000), 'source range'),
    (lambda p: p['video_segments'][0].update(source_end_us=1999968), 'speed'),
    (lambda p: p['video_segments'][1].update(source_end_us=1500032, approved_video_retime=True,
                                           retime_approval='TEST ONLY'), 'speed'),
    (lambda p: p['video_segments'][1].update(target_start_us=1250001), 'continuously'),
    (lambda p: p['sources'].update(original=copy.deepcopy(p['sources']['a' * 32])), 'original'),
    (lambda p: p['audio_rows'][0].update(target_end_us=1000000), 'Full WAV'),
    (lambda p: p['captions']['th'][0].update(end_us=4000000), 'exceeds'),
])
def test_invalid_multisource_plan_never_publishes(native, media, tmp_path, change, match):
    plan = copy.deepcopy(media[1]); change(plan)
    with pytest.raises(native.PlanError, match=match):
        native.build(plan, tmp_path / 'out', FFPROBE)
    assert not (tmp_path / 'out').exists()


@pytest.mark.parametrize('change', ['delete', 'mutate', 'mapping'])
def test_packaged_asset_loss_changes_or_wrong_material_mapping_are_rejected(native, media, tmp_path, change):
    output = tmp_path / 'out'; native.build(media[1], output, FFPROBE)
    saved = json.loads((output / 'plan.json').read_text(encoding='utf-8'))
    asset = output / saved['sources']['a' * 32]['path']
    if change == 'delete': asset.unlink()
    elif change == 'mutate': asset.write_bytes(b'changed test video')
    else:
        content = json.loads((output / 'draft_content.json').read_text(encoding='utf-8'))
        video = next(t for t in content['tracks'] if t['type'] == 'video')
        video['segments'][1]['material_id'] = video['segments'][0]['material_id']
        for mirror in native.mirror_paths(content['id']):
            native.write_json(output / mirror, content)
    with pytest.raises(native.PlanError): native.validate_package(output, FFPROBE)


def test_schema_one_preserves_full_source_contract(native, media, tmp_path):
    plan = copy.deepcopy(media[1]); plan['schema_version'] = 1; plan.pop('sources')
    plan['video_segments'] = [{'id': 'legacy', 'source_start_us': 0, 'source_end_us': 3000000,
                              'target_start_us': 0, 'target_end_us': 3000000}]
    native.build(plan, tmp_path / 'legacy', FFPROBE)
    assert native.validate_package(tmp_path / 'legacy', FFPROBE)['video_segments'] == 1
    plan['video_segments'][0].update(source_end_us=2000000, target_end_us=2000000)
    with pytest.raises(native.PlanError, match='Whole source'):
        native.build(plan, tmp_path / 'bad', FFPROBE)


def test_source_may_reorder_without_original_coverage(native, media, tmp_path):
    plan = copy.deepcopy(media[1])
    plan['video_segments'][2].update(source_start_us=0, source_end_us=750000)
    native.build(plan, tmp_path / 'reordered', FFPROBE)
    assert native.validate_package(tmp_path / 'reordered', FFPROBE)['video_segments'] == 3


def test_input_changed_during_copy_never_publishes(native, media, tmp_path, monkeypatch):
    plan = copy.deepcopy(media[1]); asset = tmp_path / 'asset.mp4'
    asset.write_bytes(Path(plan['sources']['a' * 32]['path']).read_bytes())
    plan['sources']['a' * 32]['path'] = str(asset)
    original = native.shutil.copyfile
    def changed(source, destination):
        result = original(source, destination)
        if Path(source) == asset:
            asset.write_bytes(b'changed during copy')
        return result
    monkeypatch.setattr(native.shutil, 'copyfile', changed)
    with pytest.raises(native.PlanError, match='changed during copy'):
        native.build(plan, tmp_path / 'out', FFPROBE)
    assert not (tmp_path / 'out').exists()
    assert not list(tmp_path.glob('.native-stage-*'))


def test_schema_one_historical_manifest_stays_readable(native, media, tmp_path):
    plan = copy.deepcopy(media[1]); plan['schema_version'] = 1; plan.pop('sources')
    plan['video_segments'] = [{'id': 'legacy', 'source_start_us': 0, 'source_end_us': 3000000,
                              'target_start_us': 0, 'target_end_us': 3000000}]
    output = tmp_path / 'legacy'; native.build(plan, output, FFPROBE)
    manifest = json.loads((output / 'native_manifest.json').read_text(encoding='utf-8'))
    manifest['adapter'] = 'capcut-9.4-local-v1'
    native.write_json(output / 'native_manifest.json', manifest)
    assert native.validate_package(output, FFPROBE)['video_segments'] == 1


def speed_plan(media, source_duration, target_duration):
    plan = copy.deepcopy(media[1])
    plan['video_segments'] = [{'id': 'quantized', 'source_id': 'a' * 32,
        'source_start_us': 400000, 'source_end_us': 400000 + source_duration,
        'target_start_us': 0, 'target_end_us': target_duration,
        'approved_video_retime': True, 'retime_approval': 'TEST ONLY: confirmed speed boundary'}]
    plan['audio_rows'] = []; plan['captions'] = {}
    return plan


@pytest.mark.parametrize('source_duration,target_duration', [
    (1000032, 1000031),  # original a=32003,b=64004; independently rounded endpoints
    (1000031, 1250039),  # 0.8 boundary differs by 0.2 microseconds
    (1000031, 1000000),  # 31 us upper error is below one 32 kHz sample
    (799972, 1000004),   # 31.2 us lower error is below 31.25 us
])
def test_sample_quantization_keeps_exact_media_and_target_endpoints(native, media, tmp_path,
                                                                   source_duration, target_duration):
    plan = speed_plan(media, source_duration, target_duration)
    output = tmp_path / 'quantized'
    native.build(plan, output, FFPROBE)
    assert native.validate_package(output, FFPROBE)['video_segments'] == 1
    content = json.loads((output / 'draft_content.json').read_text(encoding='utf-8'))
    row = next(t for t in content['tracks'] if t['type'] == 'video')['segments'][0]
    assert row['source_timerange'] == {'start': 400000, 'duration': source_duration}
    assert row['target_timerange'] == {'start': 0, 'duration': target_duration}
    assert row['speed'] == source_duration / target_duration


@pytest.mark.parametrize('source_duration,target_duration', [
    (1000032, 1000000),  # 32 us > 31.25 us
    (799971, 1000003),   # 31.4 us > 31.25 us, rejects without float rounding
    (40, 20),           # fixed absolute tolerance must not authorize 2x on tiny clips
    (20, 40),           # nor 0.5x on tiny clips
    (16001, 16000),     # subframe intervals cannot borrow the full sample tolerance
])
def test_true_speed_excess_and_subframe_slack_are_rejected(native, media, tmp_path,
                                                         source_duration, target_duration):
    plan = speed_plan(media, source_duration, target_duration)
    with pytest.raises(native.PlanError, match='speed'):
        native.build(plan, tmp_path / 'bad', FFPROBE)
    assert not (tmp_path / 'bad').exists()
