"""Real PCM, FFmpeg previews and audio bundles; no network or production data."""
from array import array
import copy

import pytest

from workbench import (audio_timeline, master_alignment as alignment, master_audio,
                       master_picture, master_structure, master_workspace,
                       material_plan, minimax_audio, production, service)


@pytest.fixture
def lifecycle(tmp_path_factory, monkeypatch):
    tmp_path = tmp_path_factory.mktemp('av2')
    identifier, product = '12345678-1234-1234-1234-123456789abc', 'alignment-test'
    monkeypatch.setattr(service, 'settings', lambda: {'data': tmp_path})
    root = production.folder(identifier)
    root.mkdir(parents=True)
    ranges = [(0, 1), (2, 2.7), (3.3, 4.6), (4.6, 5.6)]
    rows = [{'start': a, 'end': b, 'script_zh': '中文' + str(i), 'script_th': 'ไทย' + str(i),
             'script_original': '原文' + str(i), 'edit_notes': '说话人：角色' + str(i),
             'material_description': '清洁使用', 'role': '功能'} for i, (a, b) in enumerate(ranges, 1)]
    state = {'id': identifier, 'product_id': product, 'name': 'test', 'document': {'segments': rows},
             'voices': {'角色' + str(i): 'voice-' + str(i) for i in range(1, 5)},
             'saved': {'framework_id': 'test'}, 'stage': 'audio_ready', 'voice_revision': 2}
    production.write(state)
    monkeypatch.setattr(material_plan, 'context', lambda i, p:
                        (production.read(i, p), {'id': 'a' * 32, 'categories': []}))
    monkeypatch.setattr(master_picture.product_browser, 'association', lambda p: {'id': 'a' * 32})
    paths = []
    for i in range(1, 5):
        pcm = array('h', [i * 1000] * 12800 + [0] * 16000 + [i * 1000] * 12800).tobytes()
        if i == 4: pcm = pcm[:64000]
        path = root / f'S{i:03}.wav'
        master_audio._write_wav(path, pcm)
        paths.append(path)
    times = minimax_audio.combine(paths, root / 'voiceover.wav')
    slots = [{'id': f'S{i:03}', 'voice': path.name, 'start': a, 'end': b,
              'zh': row['script_zh'], 'th': row['script_th']}
             for i, (path, (a, b), row) in enumerate(zip(paths, times, rows), 1)]
    for lang in ('zh', 'th'): (root / (lang + '.srt')).write_text('old ' + lang, encoding='utf-8')
    project = {'slots': slots, 'audio': 'voiceover.wav'}
    audio_timeline.seal(state, root, project, 'fixture')
    service.atomic_json(root / 'production-project.json', project)
    ref = {'available': True, 'intake_id': 'b' * 32, 'sha256': 'c' * 64, 'duration': 6,
           'url': '/api/reference', 'message': ''}
    monkeypatch.setattr(master_workspace, 'reference', lambda state: copy.deepcopy(ref))
    base = master_workspace.get(identifier, product)
    master_workspace.save(identifier, product, {'revision': 0, 'document_digest': base['document_digest'],
        'audio_signature': base['audio_signature'], 'slots': [
            {'id': s['id'], 'mode': 'locked', 'note': ''} for s in base['slots']]}, 'test')
    master_structure.save(identifier, product, {'revision': 0, 'document_digest': base['document_digest'],
        'audio_signature': base['audio_signature'], 'reference': master_structure._reference(ref),
        'insertions': [], 'picture_groups': []}, 'test')
    master = master_structure.enrich(identifier, product, master_workspace.get(identifier, product))
    master_picture.save(identifier, product, {'revision': 0, 'document_digest': base['document_digest'],
        'audio_signature': base['audio_signature'], 'master_signature': master['master_audio']['signature'],
        'slots': []}, 'test')
    monkeypatch.setattr(master_audio, '_detect', lambda path, count, signature, slot_id:
        ([master_audio._candidate(signature, slot_id, 12800, 28800, count)], False))
    return {'id': identifier, 'product': product, 'root': root}


def _confirm_all(env):
    identifier, product = env['id'], env['product']
    value = alignment.plan(identifier, product)
    assert value['summary']['red'] == 0
    for row in value['slots']:
        alignment.review(identifier, product, value['plan_id'], row['id'], 'audition', 'fixture-editor')
        value = alignment.review(identifier, product, value['plan_id'], row['id'], 'confirm', 'fixture-editor')['plan']
    assert value['status'] == 'ready'
    return value


def _master(env):
    i, p = env['id'], env['product']
    return alignment.enrich(i, p, master_structure.enrich(i, p, master_workspace.get(i, p)))


def test_bulk_confirm_atomic_heard_only_and_one_undo(lifecycle):
    env = lifecycle
    i, p = env['id'], env['product']
    value = alignment.plan(i, p)
    before = (env['root'] / alignment.PLAN_NAME).read_bytes()
    # A partly heard selection must not silently approve the remainder.
    with pytest.raises(service.DomainError):
        alignment.review_batch(i, p, value['plan_id'], ['S001', 'S002'], ['S001'], 'editor')
    assert (env['root'] / alignment.PLAN_NAME).read_bytes() == before
    for ids, heard in [([], []), (['S001', 'S001'], ['S001']), (['S999'], ['S999']),
                       (['S001'], ['S002'])]:
        with pytest.raises(service.DomainError):
            alignment.review_batch(i, p, value['plan_id'], ids, heard, 'editor')
    assert (env['root'] / alignment.PLAN_NAME).read_bytes() == before
    result = alignment.review_batch(i, p, value['plan_id'], ['S001', 'S002'], ['S001', 'S002'], 'editor')
    assert result['plan']['summary']['confirmed'] == 2
    assert result['plan']['slots'][2]['review_status'] != 'confirmed'
    assert result['plan']['slots'][0]['confirmed_actor'] == 'editor'
    assert alignment._history_value(i)['events'][-1]['kind'] == 'confirm_batch'
    alignment.history(i, p, 'undo', 'editor', expected_plan_id=value['plan_id'])
    assert (env['root'] / alignment.PLAN_NAME).read_bytes() == before
    alignment.history(i, p, 'redo', 'editor', expected_plan_id=value['plan_id'])
    assert alignment.status(i, p)['plan']['summary']['confirmed'] == 2


def test_bulk_confirm_rejects_stale_plan_or_changed_audio(lifecycle):
    env = lifecycle
    i, p = env['id'], env['product']
    value = alignment.plan(i, p)
    with pytest.raises(service.DomainError):
        alignment.review_batch(i, p, 'f' * 64, ['S001'], ['S001'], 'editor')
    source = alignment._row_source(i, p, value['slots'][1])
    source.write_bytes(source.read_bytes() + b'changed')
    before = (env['root'] / alignment.PLAN_NAME).read_bytes()
    with pytest.raises(service.DomainError):
        alignment.review_batch(i, p, value['plan_id'], ['S001', 'S002'], ['S001', 'S002'], 'editor')
    assert (env['root'] / alignment.PLAN_NAME).read_bytes() == before


def test_bulk_confirm_keeps_gap_and_persisted_audition_guards(lifecycle):
    env = lifecycle
    i, p = env['id'], env['product']
    value = alignment.plan(i, p)
    alignment.review(i, p, value['plan_id'], 'S001', 'audition', 'editor')
    result = alignment.review_batch(i, p, value['plan_id'], ['S001'], [], 'editor')
    assert result['plan']['summary']['confirmed'] == 1
    broken = result['plan']
    broken['slots'][1]['status'] = 'red'
    broken['slots'][1]['gap_seconds'] = .5
    service.atomic_json(env['root'] / alignment.PLAN_NAME, broken)
    before = (env['root'] / alignment.PLAN_NAME).read_bytes()
    with pytest.raises(service.DomainError):
        alignment.review_batch(i, p, value['plan_id'], ['S002', 'S003'], ['S002', 'S003'], 'editor')
    assert (env['root'] / alignment.PLAN_NAME).read_bytes() == before


def test_actual_bundle_plan_review_apply_enrich_undo_redo(lifecycle):
    env = lifecycle
    identifier, product, root = env['id'], env['product'], env['root']
    original_audio = {path.name: path.read_bytes() for path in root.glob('*.wav')}
    original_files = {name: (root / name).read_bytes() if (root / name).is_file() else None
                      for name in alignment.SNAPSHOT_NAMES}
    original_signature = audio_timeline.load(identifier, product)[3]
    value = _confirm_all(env)
    assert value['slots'][1]['voice_speed'] == 1.5
    assert value['slots'][1]['picture_speed'] >= .8
    assert value['slots'][1]['speech_start'] > value['slots'][1]['start']
    result = alignment.apply(identifier, product, value['plan_id'], 'fixture-editor')
    after_files = {name: (root / name).read_bytes() if (root / name).is_file() else None
                   for name in alignment.SNAPSHOT_NAMES}
    state, bundle, project, signature = audio_timeline.load(identifier, product)
    assert signature == result['audio_signature'] and signature != original_signature
    assert state['voice_revision'] == 3 and bundle != root
    assert (bundle / 'production-package.zip').is_file()
    assert audio_timeline.samples(bundle / 'voiceover.wav') == project['total_samples']
    assert project['slots'][1]['speech_start_sample'] > project['slots'][1]['start_sample']
    for lang in ('zh', 'th'):
        subtitles = (bundle / (lang + '.srt')).read_text(encoding='utf-8')
        assert subtitles.count(' --> ') == 4
        expected = alignment.copy_export.timestamp(project['slots'][1]['speech_start'])
        assert expected + ' --> ' in subtitles
    master = _master(env)
    assert master['alignment']['applied'] and not master['master_structure']['stale']
    assert master['master_summary']['gap_seconds'] == 0
    for slot, timeline, row in zip(master['slots'], master['timeline'], value['slots']):
        assert slot['picture_playback_rate'] == timeline['picture_playback_rate'] == row['picture_speed']
        assert slot['speech_start_sample'] == timeline['speech_start_sample'] == row['speech_start_sample']
        assert slot['master_reference_start'] == row['source_start']
        assert slot['master_reference_end'] == row['source_end']
    alignment.restore(identifier, product, result['operation_id'], 'fixture-editor')
    assert audio_timeline.load(identifier, product)[3] == original_signature
    assert not _master(env)['alignment']['applied']
    for name, content in original_files.items():
        assert ((root / name).read_bytes() if (root / name).is_file() else None) == content
    assert alignment.status(identifier, product)['redo_operation_id'] == result['operation_id']
    alignment.redo(identifier, product, result['operation_id'], 'fixture-editor')
    assert audio_timeline.load(identifier, product)[3] == signature
    assert _master(env)['alignment']['applied']
    for name, content in after_files.items():
        assert ((root / name).read_bytes() if (root / name).is_file() else None) == content
    assert all((root / name).read_bytes() == content for name, content in original_audio.items())


def test_confirmed_auto_plan_preserves_audio_and_applied_plan_cannot_double_speed(lifecycle, monkeypatch):
    env = lifecycle
    i, p = env['id'], env['product']
    value = _confirm_all(env)
    original = copy.deepcopy(value['slots'])
    def unexpected(*args, **kwargs): raise AssertionError('confirmed segment was reprocessed')
    monkeypatch.setattr(master_audio, 'get', unexpected)
    monkeypatch.setattr(master_audio, 'preview', unexpected)
    again = alignment.plan(i, p, expected_plan_id=value['plan_id'])
    assert again['slots'] == original
    alignment.apply(i, p, again['plan_id'], 'fixture-editor')
    before = alignment._fingerprints(i)
    with pytest.raises(service.DomainError, match='避免重复加速'):
        alignment.plan(i, p, 'S002')
    assert alignment._fingerprints(i) == before


def test_real_apply_failure_rolls_back_all_existing_files(lifecycle, monkeypatch):
    env = lifecycle
    i, p, root = env['id'], env['product'], env['root']
    value = _confirm_all(env)
    before = alignment._fingerprints(i)
    original_write = service.atomic_json
    failed = False
    def fail_once(path, data):
        nonlocal failed
        if path == root / 'master-structure.json' and not failed:
            failed = True
            raise OSError('injected publish failure')
        return original_write(path, data)
    monkeypatch.setattr(service, 'atomic_json', fail_once)
    with pytest.raises(OSError, match='injected'):
        alignment.apply(i, p, value['plan_id'], 'fixture-editor')
    assert alignment._fingerprints(i) == before
    assert audio_timeline.load(i, p)[3] == value['source_signature']
    assert not _master(env)['alignment']['applied']
