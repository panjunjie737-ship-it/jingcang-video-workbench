import copy
import importlib
import importlib.util
import json
import struct
import subprocess
import wave
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from workbench import audio_timeline, framework_intake, master_alignment, production, service

FF = Path(r'F:\视频素材\素材库引擎\tools\ffmpeg\bin\ffmpeg.exe')


@pytest.fixture
def module():
    assert importlib.util.find_spec('workbench.native_framework_export'), 'native framework export module not implemented'
    return importlib.import_module('workbench.native_framework_export')


def wav(path, pcm):
    with wave.open(str(path), 'wb') as stream:
        stream.setparams((1, 2, 32000, 0, 'NONE', 'not compressed'))
        stream.writeframes(pcm)


@pytest.fixture
def case(tmp_path, monkeypatch, module):
    if not FF.is_file(): pytest.skip('local FFmpeg fixture required')
    root = tmp_path / 'production'; root.mkdir()
    audio = root / 'audio'; audio.mkdir()
    source = root / 'source.video'
    subprocess.run([str(FF), '-v', 'error', '-nostdin', '-y', '-f', 'lavfi', '-i',
        'color=c=blue:s=160x240:r=30:d=2', '-c:v', 'libx264', '-preset', 'ultrafast',
        '-f', 'mp4', str(source)], check=True, capture_output=True, timeout=30,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    speech = struct.pack('<h', 1234) * 24000
    padded = b'\0\0' * 8000 + speech + b'\0\0' * 8000
    project = {'slots': [], 'total_samples': 80000, 'sample_rate': 32000}
    applied = {'version': master_alignment.VERSION, 'production_id': 'p', 'product_id': 'product',
        'document_digest': 'a'*64, 'audio_signature': 'b'*64, 'operation_id': 'c'*32,
        'plan_id': 'd'*64, 'slots': []}
    for index in range(2):
        key = f'S{index+1:03d}'
        path = audio / (key + '.wav'); wav(path, padded)
        original = audio / (key + '-speech.wav'); wav(original, speech)
        start = index * 40000; end = start + 40000
        slot = {'id': key, 'voice': path.name, 'voice_sha256': service.file_hash(path),
            'speaker': 'A', 'zh': '你好', 'th': 'สวัสดีค่ะ', 'start_sample': start, 'end_sample': end,
            'speech_start_sample': start+8000, 'speech_end_sample': start+32000,
            'start': start/32000, 'end': end/32000}
        project['slots'].append(slot)
        applied['slots'].append(slot | {'source_start': index, 'source_end': index+1,
            'speech_source_start': index+.2, 'speech_source_end': index+.8,
            'preview_sha256': service.file_hash(original), 'preview_samples': 24000,
            'voice_speed': 1.5, 'picture_speed': .8, 'gap_seconds': 0,
            'speech_overrun_seconds': 0, 'leading_padding_seconds': .25,
            'trailing_padding_seconds': .25, 'duration': 1.25, 'status': 'green',
            'review_status': 'confirmed', 'auditioned': True, 'requires_audition': True,
            'confirmed_actor': 'local', 'confirmed_at': 123, 'preview_id': None,
            'audio_offset_seconds': 0, 'candidate_ids': []})
        row = applied['slots'][-1]
        row['audition_binding'] = master_alignment._hash({key: row[key] for key in
            ('preview_id', 'preview_sha256', 'voice_speed', 'picture_speed', 'audio_offset_seconds', 'candidate_ids')})
    reference = {'available': True, 'intake_id': 'e'*32, 'sha256': service.file_hash(source), 'duration': 2.0}
    applied['reference'] = {key: reference[key] for key in ('intake_id', 'sha256', 'duration')}
    base = {'production_id': 'p', 'product_id': 'product', 'document_digest': 'a'*64,
        'audio_signature': 'b'*64, 'reference': reference, 'slots': copy.deepcopy(project['slots'])}
    state = {'id': 'p', 'product_id': 'product', 'document': {'name': 'Test framework'}}
    def owned(i, p):
        if (i, p) != ('p', 'product'): raise service.DomainError('归属错误', 409)
        return state
    monkeypatch.setattr(production, 'read', owned)
    monkeypatch.setattr(production, 'folder', lambda i: root)
    monkeypatch.setattr(master_alignment, '_base', lambda i,p: owned(i,p) and base)
    monkeypatch.setattr(master_alignment, 'read', lambda i,p: owned(i,p) and applied)
    monkeypatch.setattr(audio_timeline, 'load', lambda i,p: (owned(i,p), audio, project, 'b'*64))
    monkeypatch.setattr(framework_intake, 'folder', lambda i: root)
    monkeypatch.setattr(framework_intake, 'read', lambda i,p: {})
    return SimpleNamespace(root=root, audio=audio, source=source, project=project,
        applied=applied, base=base, speech=speech, module=module)


def start(case):
    current = case.module.get('p', 'product')
    return case.module.start('p', 'product', current['render_signature'], 'tester')


def test_build_editable_draft_without_transcoding_or_double_speed(case, monkeypatch):
    before = {p.name: service.file_hash(p) for p in case.audio.iterdir()}
    # All setup encoding is finished. Production export may only invoke ffprobe.
    run = subprocess.run
    def only_probe(args, **kwargs):
        assert Path(str(args[0])).name == 'ffprobe.exe'
        return run(args, **kwargs)
    monkeypatch.setattr(subprocess, 'run', only_probe)
    result = start(case)
    assert result['status'] == 'ready' and result['app_open_verified'] is False
    draft = Path(result['draft_path'])
    plan = json.loads((draft / 'plan.json').read_text(encoding='utf-8'))
    content = json.loads((draft / 'draft_content.json').read_text(encoding='utf-8'))
    assert [t['type'] for t in content['tracks']] == ['text', 'text', 'video', 'audio']
    assert len(plan['video_segments']) == len(plan['audio_rows']) == 2
    assert plan['audio_rows'][0]['target_start_us'] == 250000
    assert plan['audio_rows'][0]['target_end_us'] == 1000000
    assert plan['captions']['th'][0]['start_us'] == 250000
    assert plan['captions']['th'][0]['end_us'] == 1000000
    video = next(t for t in content['tracks'] if t['type'] == 'video')
    voice = next(t for t in content['tracks'] if t['type'] == 'audio')
    assert all(s['speed'] == .8 for s in video['segments'])
    assert all(s['speed'] == 1.0 for s in voice['segments'])
    assert service.file_hash(draft / plan['source']['path']) == service.file_hash(case.source)
    for row in plan['audio_rows']:
        with wave.open(str(draft / row['path']), 'rb') as stream:
            assert stream.readframes(stream.getnframes()) == case.speech
    package = case.module.artifact('p', 'product', result['export_id'], 'framework-project.zip')
    with zipfile.ZipFile(package) as archive:
        assert {'draft/draft_content.json', 'draft/plan.json', 'tools/native_capcut.py', 'README.txt'} <= set(archive.namelist())
    assert before == {p.name: service.file_hash(p) for p in case.audio.iterdir()}
    assert not (case.root / 'state.json').exists()
    assert case.module.get('p', 'product')['status'] == 'ready'
    assert start(case)['export_id'] == result['export_id']


def test_application_acceptance_is_ordered_bound_and_persistent(case):
    result = start(case)
    directory = Path(result['draft_path']).parent
    package_hash = service.file_hash(directory / 'framework-project.zip')
    status_hash = service.file_hash(directory / 'status.json')
    assert result['application_acceptance']['status'] == 'pending'
    assert result['app_open_verified'] is False

    with pytest.raises(service.DomainError, match='顺序'):
        case.module.record_application_acceptance('p', 'product', result['export_id'],
            result['render_signature'], 'saved', 'tester')

    expected = [('opened', False), ('saved', False), ('reopened', False), ('accepted', True)]
    for action, verified in expected:
        current = case.module.record_application_acceptance('p', 'product', result['export_id'],
            result['render_signature'], action, 'tester')
        assert current['application_acceptance']['status'] == action
        assert current['app_open_verified'] is verified

    saved = json.loads((directory / 'application-acceptance.json').read_text(encoding='utf-8'))
    assert [event['action'] for event in saved['events']] == [row[0] for row in expected]
    assert all(event['actor'] == 'tester' and event['at'] > 0 for event in saved['events'])
    assert saved['binding']['render_signature'] == result['render_signature']
    assert saved['binding']['package_sha256'] == package_hash
    assert case.module.get('p', 'product')['app_open_verified'] is True
    assert service.file_hash(directory / 'framework-project.zip') == package_hash
    assert service.file_hash(directory / 'status.json') == status_hash


def test_application_acceptance_rejects_stale_or_changed_export(case):
    result = start(case)
    for export_id, signature in (('f' * 32, result['render_signature']),
                                 (result['export_id'], 'f' * 64)):
        with pytest.raises(service.DomainError, match='刷新|过时'):
            case.module.record_application_acceptance('p', 'product', export_id,
                signature, 'opened', 'tester')
    package = Path(result['draft_path']).parent / 'framework-project.zip'
    package.write_bytes(package.read_bytes() + b'changed')
    with pytest.raises(service.DomainError, match='变化'):
        case.module.record_application_acceptance('p', 'product', result['export_id'],
            result['render_signature'], 'opened', 'tester')


@pytest.mark.parametrize('change,expected', [
    (lambda c: c.applied.update(version='old-v1'), '版本'),
    (lambda c: c.applied.update(document_digest='x'), '文案'),
    (lambda c: c.applied.update(audio_signature='x'), '口播'),
    (lambda c: c.applied['reference'].update(sha256='x'), '原片'),
    (lambda c: c.applied['slots'][0].update(review_status='pending'), '确认'),
    (lambda c: c.applied['slots'][0].update(auditioned=False), '试听'),
    (lambda c: c.applied['slots'][0].update(gap_seconds=.1), '缺口'),
    (lambda c: c.applied['slots'][0].update(speech_overrun_seconds=.1), '对白'),
    (lambda c: c.applied['slots'][0].update(picture_speed=.79), '倍速'),
    (lambda c: c.applied['slots'][0].update(voice_speed=1.51), '倍速'),
    (lambda c: c.applied['slots'][0].update(source_end=.9), '映射'),
    (lambda c: c.applied['slots'][1].update(source_start=1.1), '映射'),
    (lambda c: c.applied['slots'][0].update(speech_start_sample=7999), '发声'),
    (lambda c: c.project['slots'][0].update(voice_sha256='x'), '音频'),
])
def test_gates_reject_before_writing(case, change, expected):
    change(case)
    info = case.module.get('p', 'product')
    assert info['status'] == 'blocked'
    assert expected in '；'.join(info['readiness']['blocking_reasons'])
    with pytest.raises(service.DomainError):
        case.module.start('p', 'product', info['render_signature'], 'tester')
    assert not (case.root / 'native-framework-exports').exists()


def test_no_applied_alignment_and_foreign_owner_blocked(case, monkeypatch):
    monkeypatch.setattr(master_alignment, 'read', lambda *args: None)
    assert case.module.get('p', 'product')['status'] == 'blocked'
    with pytest.raises(service.DomainError, match='归属'):
        case.module.get('p', 'another')


def test_stale_signature_and_unknown_artifacts_rejected(case):
    with pytest.raises(service.DomainError, match='刷新'):
        case.module.start('p', 'product', 'f'*64, 'tester')
    assert not (case.root / 'native-framework-exports').exists()
    result = start(case)
    for name in ('../state.json', 'draft/draft_content.json', 'private.key'):
        with pytest.raises(service.DomainError):
            case.module.artifact('p', 'product', result['export_id'], name)
    case.applied['slots'][0]['review_status'] = 'pending'
    with pytest.raises(service.DomainError):
        case.module.artifact('p', 'product', result['export_id'], 'framework-project.zip')


def test_corrupt_export_is_not_reported_as_ready(case):
    result = start(case)
    (Path(result['draft_path']) / 'draft_content.json').write_text('{}', encoding='utf-8')
    assert case.module.get('p', 'product')['status'] == 'failed'
    with pytest.raises(service.DomainError):
        case.module.artifact('p', 'product', result['export_id'], 'framework-project.zip')


def test_non_silent_padding_cannot_be_removed(case):
    path = case.audio / 'S001.wav'
    wav(path, struct.pack('<h', 1234) * 40000)
    case.project['slots'][0]['voice_sha256'] = service.file_hash(path)
    info = case.module.get('p', 'product')
    assert info['status'] == 'blocked'
    assert '静音' in '；'.join(info['readiness']['blocking_reasons'])

def test_untouched_wav_container_metadata_does_not_prevent_export(case):
    # Applied bundle normalizes WAV headers, while unedited source preview may
    # retain a RIFF metadata chunk. Identical PCM must stay exportable.
    source = case.audio / 'S001-speech.wav'
    raw = source.read_bytes()
    extended = raw + b'JUNK' + struct.pack('<I', 4) + b'info'
    extended = extended[:4] + struct.pack('<I', len(extended)-8) + extended[8:]
    source.write_bytes(extended)
    case.applied['slots'][0]['preview_sha256'] = service.file_hash(source)
    row = case.applied['slots'][0]
    row['audition_binding'] = master_alignment._hash({key: row[key] for key in
        ('preview_id', 'preview_sha256', 'voice_speed', 'picture_speed', 'audio_offset_seconds', 'candidate_ids')})
    assert start(case)['status'] == 'ready'


def test_high_voice_speed_cannot_disable_audition_gate(case):
    case.applied['slots'][0].update(requires_audition=False, auditioned=False)
    info = case.module.get('p', 'product')
    assert info['status'] == 'blocked'
    assert '试听' in '；'.join(info['readiness']['blocking_reasons'])


def test_legacy_candidate_binding_requires_evidence(case, monkeypatch):
    row = case.applied['slots'][0]
    row.pop('audition_binding')
    row['candidate_adoption_preview'] = 'a' * 32
    calls = []
    def evidence(identifier, product_id, supplied, reference, zh, th):
        calls.append(supplied['id'])
        assert (identifier, product_id, zh, th) == ('p', 'product', '你好', 'สวัสดีค่ะ')
        assert reference == case.applied['reference']
        return {'kind': 'verified-candidate-adoption'}
    monkeypatch.setattr(case.module.candidate_adoption, 'legacy_review_evidence', evidence)
    assert case.module.get('p', 'product')['readiness']['can_export'] is True
    assert calls == ['S001']
    def rejected(*args):
        raise service.DomainError('历史确认不匹配', 409)
    monkeypatch.setattr(case.module.candidate_adoption, 'legacy_review_evidence', rejected)
    assert case.module.get('p', 'product')['status'] == 'blocked'
    assert not (case.root / 'native-framework-exports').exists()


def test_present_but_wrong_binding_never_uses_legacy_fallback(case, monkeypatch):
    case.applied['slots'][0].update(audition_binding='wrong', candidate_adoption_preview='a' * 32)
    def forbidden(*args):
        pytest.fail('Existing mismatched binding must not use legacy fallback')
    monkeypatch.setattr(case.module.candidate_adoption, 'legacy_review_evidence', forbidden)
    info = case.module.get('p', 'product')
    assert info['status'] == 'blocked'
    assert '参数已不同' in '；'.join(info['readiness']['blocking_reasons'])


def test_fractional_microsecond_boundaries_export_without_overlap(case):
    # 32003 samples rounds up to 1000094 us. The following 32007-sample
    # WAV rounds to 1000219 us, but the absolute end is 2000312 us.
    # Shifting only that second WAV back creates the reported 1-us overlap.
    cursor = 0
    expected_pcm = []
    for index, (length, padding) in enumerate(((32003, 3), (32007, 0))):
        row, slot = case.applied['slots'][index], case.project['slots'][index]
        speech = struct.pack('<h', 1234) * (length-padding)
        expected_pcm.append(speech)
        path = case.audio / slot['voice']
        original = case.audio / (row['id']+'-speech.wav')
        wav(path, b'\0\0'*padding + speech)
        wav(original, speech)
        slot.update(start_sample=cursor, end_sample=cursor+length,
                    speech_start_sample=cursor+padding, speech_end_sample=cursor+length,
                    start=cursor/32000, end=(cursor+length)/32000,
                    voice_sha256=service.file_hash(path))
        row.update(slot)
        row.update(preview_sha256=service.file_hash(original), preview_samples=length-padding,
                   picture_speed=32000/length, leading_padding_seconds=padding/32000,
                   trailing_padding_seconds=0, duration=length/32000)
        row['audition_binding'] = master_alignment._hash({key: row[key] for key in
            ('preview_id', 'preview_sha256', 'voice_speed', 'picture_speed', 'audio_offset_seconds', 'candidate_ids')})
        cursor += length
    case.project['total_samples'] = cursor
    result = start(case)
    assert result['status'] == 'ready'
    draft = Path(result['draft_path'])
    plan = json.loads((draft/'plan.json').read_text(encoding='utf-8'))
    prior = 0
    for item, row, pcm in zip(plan['audio_rows'], case.applied['slots'], expected_pcm):
        assert item['target_start_us'] >= prior
        assert abs(item['target_start_us']-round(row['speech_start_sample']*1e6/32000)) <= 1
        assert abs(item['target_end_us']-round(row['speech_end_sample']*1e6/32000)) <= 1
        with wave.open(str(draft/item['path']), 'rb') as stream:
            assert stream.readframes(stream.getnframes()) == pcm
        prior = item['target_end_us']
    assert prior <= plan['video_segments'][-1]['target_end_us']
    for language in ('zh', 'th'):
        assert [(c['start_us'], c['end_us']) for c in plan['captions'][language]] == [
            (a['target_start_us'], a['target_end_us']) for a in plan['audio_rows']]


@pytest.mark.parametrize('ranges,total', [
    ([(0, 32003), (32003, 64010)], 64010),  # Rounded WAVs cannot fit from zero.
    ([(0, 64000), (32000, 96000)], 96000),  # A real overlap is not rounding noise.
])
def test_timebase_conversion_cannot_hide_unrepresentable_timing(module, ranges, total):
    rows = [{'row': {'id': f'S{i+1:03d}', 'speech_start_sample': a, 'speech_end_sample': b},
             'slot': {'end_sample': total}} for i, (a, b) in enumerate(ranges)]
    with pytest.raises(service.DomainError, match='时码量化'):
        module._audio_spans(rows)


def test_zip_materials_can_rebuild_at_new_location(case, tmp_path):
    result = start(case)
    package = case.module.artifact('p', 'product', result['export_id'], 'framework-project.zip')
    moved = tmp_path / 'moved'
    with zipfile.ZipFile(package) as archive:
        archive.extractall(moved)
    output = tmp_path / 'rebuilt'
    adapter = case.module._adapter()
    plan = json.loads((moved / 'draft' / 'plan.json').read_text(encoding='utf-8'))
    report = adapter.build(plan, output, FF.with_name('ffprobe.exe'), base_dir=moved / 'draft')
    assert report['status'] == 'static_checks_passed' and report['app_open_verified'] is False
    content = json.loads((output / 'draft_content.json').read_text(encoding='utf-8'))
    assert all(Path(row['path']).is_relative_to(output) for key in ('videos', 'audios') for row in content['materials'][key])


def test_source_changed_during_build_never_publishes(case, monkeypatch):
    real = case.module._plan
    def change_after_read(context, stage):
        plan = real(context, stage)
        case.applied['document_digest'] = 'changed'
        return plan
    monkeypatch.setattr(case.module, '_plan', change_after_read)
    with pytest.raises(service.DomainError):
        start(case)
    exports = case.root / 'native-framework-exports'
    assert not list(exports.iterdir())
    assert not list(case.root.glob('.nf-*'))

def test_confirmed_row_with_changed_audition_parameters_is_blocked(case):
    case.applied['slots'][0]['candidate_ids'] = ['changed-after-audition']
    result = case.module.get('p', 'product')
    assert result['status'] == 'blocked'
    assert '试听' in '；'.join(result['readiness']['blocking_reasons'])


def test_source_sample_rounding_uses_original_exact_range(case):
    # Two source windows meet at a fractional sample. Export preserves the
    # approved source cut and the exact PCM axis; it never extends source media.
    case.applied['slots'][0]['source_end'] += .00001
    case.applied['slots'][1]['source_start'] += .00001
    result = start(case)
    plan = json.loads((Path(result['draft_path']) / 'plan.json').read_text(encoding='utf-8'))
    assert plan['video_segments'][0]['source_end_us'] == 1000010
    assert plan['video_segments'][1]['source_start_us'] == 1000010
    assert plan['video_segments'][1]['source_end_us'] == 2000000
    content = json.loads((Path(result['draft_path']) / 'draft_content.json').read_text(encoding='utf-8'))
    video = next(t for t in content['tracks'] if t['type'] == 'video')
    assert all(abs(segment['speed']-.8) * 1.25 <= 1/32000 for segment in video['segments'])

def test_invalid_wav_returns_domain_failure_without_export(case):
    path = case.audio / 'S001.wav'
    path.write_bytes(b'not a wav')
    case.project['slots'][0]['voice_sha256'] = service.file_hash(path)
    with pytest.raises(service.DomainError, match='预检'):
        case.module.start('p', 'product', 'f'*64, 'tester')
    assert not (case.root / 'native-framework-exports').exists()


def test_adapter_failure_is_actionable_and_leaves_no_half_package(case, monkeypatch):
    real = case.module._adapter
    def broken():
        adapter = real()
        def fail(*args, **kwargs):
            raise adapter.PlanError('invalid native field')
        adapter.build = fail
        return adapter
    monkeypatch.setattr(case.module, '_adapter', broken)
    with pytest.raises(service.DomainError, match='工程生成'):
        start(case)
    assert not list((case.root / 'native-framework-exports').iterdir())
    assert not list(case.root.glob('.nf-*'))
