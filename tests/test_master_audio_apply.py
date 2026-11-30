"""Adoption/recovery exercises real WAVs and existing master mapping, no network."""
from array import array
import copy
import json

import pytest

from workbench import (audio_timeline, master_audio, master_audio_apply as adopt,
                       master_picture, master_structure, master_workspace,
                       material_plan, minimax_audio, production, service)


@pytest.fixture
def env(tmp_path_factory, monkeypatch):
    tmp_path = tmp_path_factory.mktemp('aa')
    identifier, product = '12345678-1234-1234-1234-123456789abc', 'test-product'
    monkeypatch.setattr(service, 'settings', lambda: {'data': tmp_path})
    root = production.folder(identifier)
    root.mkdir(parents=True)
    ranges = [(0, 1.3), (1.3, 2.6), (4, 5.3), (5.3, 6.3)]
    rows = [{'start': a, 'end': b, 'script_zh': '中文' + str(i), 'script_th': 'ไทย' + str(i),
             'script_original': '原文' + str(i), 'edit_notes': '说话人：角色' + str(i),
             'material_description': '清洁使用', 'role': '功能'} for i, (a, b) in enumerate(ranges, 1)]
    state = {'id': identifier, 'product_id': product, 'name': 'test', 'document': {'segments': rows},
             'voices': {'角色' + str(i): 'voice-' + str(i) for i in range(1, 5)},
             'saved': {'framework_id': 'test'}, 'stage': 'audio_ready', 'voice_revision': 2}
    production.write(state)
    monkeypatch.setattr(material_plan, 'context', lambda i, p: (production.read(i, p), {'id': 'a' * 32, 'categories': []}))
    monkeypatch.setattr(master_picture.product_browser, 'association', lambda p: {'id': 'a' * 32})
    paths = []
    for i in range(1, 5):
        pcm = array('h', [i * 1000] * 12800 + [0] * 16000 + [i * 1000] * 12800).tobytes()
        if i == 4:
            pcm = pcm[:64000]
        path = root / f'S{i:03}.wav'
        master_audio._write_wav(path, pcm)
        paths.append(path)
    times = minimax_audio.combine(paths, root / 'voiceover.wav')
    slots = [{'id': f'S{i:03}', 'voice': path.name, 'start': a, 'end': b,
              'zh': row['script_zh'], 'th': row['script_th']} for i, (path, (a, b), row) in enumerate(zip(paths, times, rows), 1)]
    for lang in ('zh', 'th'):
        (root / (lang + '.srt')).write_text('old ' + lang, encoding='utf-8')
    project = {'slots': slots, 'audio': 'voiceover.wav'}
    audio_timeline.seal(state, root, project, 'fixture')
    service.atomic_json(root / 'production-project.json', project)
    ref = {'available': True, 'intake_id': 'b' * 32, 'sha256': 'c' * 64, 'duration': 9,
           'url': '/api/reference', 'message': ''}
    monkeypatch.setattr(master_workspace, 'reference', lambda state: copy.deepcopy(ref))
    base = master_workspace.get(identifier, product)
    master_workspace.save(identifier, product, {'revision': 0, 'document_digest': base['document_digest'],
        'audio_signature': base['audio_signature'], 'slots': [
            {'id': s['id'], 'mode': 'locked' if j < 2 else 'replaceable', 'note': ''}
            for j, s in enumerate(base['slots'])]}, 'test')
    master_structure.save(identifier, product, {'revision': 0, 'document_digest': base['document_digest'],
        'audio_signature': base['audio_signature'], 'reference': master_structure._reference(ref), 'insertions': [],
        'picture_groups': [{'id': 'G001', 'slot_ids': ['S001', 'S002'], 'reference_start': 0,
            'reference_end': 4, 'mode': 'locked', 'reason': '完整剧情'}]}, 'test')
    assets = {}
    for i in (3, 4):
        key = str(i) * 32
        source = tmp_path / (key + '.mp4')
        source.write_bytes(('source-' + str(i)).encode())
        assets[key] = {'id': key, 'product_id': 'a' * 32, 'source_id': str(i + 1) * 32,
            'path': str(source), 'sha256': service.file_hash(source), 'revision': 1, 'status': 'pending',
            'quality': 'ok', 'actual_duration': 10, 'start': 0, 'end': 10}
    monkeypatch.setattr(master_picture.db, 'rows', lambda sql, params: [copy.deepcopy(assets[params[0]])] if params[0] in assets else [])
    master = master_structure.enrich(identifier, product, master_workspace.get(identifier, product))
    selections = [{'id': f'S{i:03}', 'note': 'original selection', 'clips': [{'kind': 'asset',
        'asset_id': str(i) * 32, 'asset_sha256': assets[str(i) * 32]['sha256'], 'start': 0,
        'end': 1.3 if i == 3 else 1}]} for i in (3, 4)]
    master_picture.save(identifier, product, {'revision': 0, 'document_digest': base['document_digest'],
        'audio_signature': base['audio_signature'], 'master_signature': master['master_audio']['signature'],
        'slots': selections}, 'test')
    monkeypatch.setattr(master_audio, '_detect', lambda path, count, signature, slot_id:
        ([master_audio._candidate(signature, slot_id, 12800, 28800, count)], False))
    return {'id': identifier, 'product': product, 'root': root, 'assets': assets}


def preview(env, slot='S003'):
    info = master_audio.get(env['id'], env['product'], slot)
    result = master_audio.preview(env['id'], env['product'], slot, {'source_signature': info['source_signature'],
        'candidate_ids': [info['candidates'][0]['id']], 'speed': 1})
    return {'source_signature': info['source_signature'], 'preview_id': result['preview_id']}


def apply(env, slot='S003'):
    body = preview(env, slot)
    effect = adopt.impact(env['id'], env['product'], slot, body)
    request = body | {'impact_signature': effect['impact_signature']}
    return adopt.apply(env['id'], env['product'], slot, request, 'test'), request


def master(env):
    return master_picture.enrich(env['id'], env['product'],
        master_structure.enrich(env['id'], env['product'], master_workspace.get(env['id'], env['product'])))


def test_adopt_one_voice_preserves_other_bytes_and_retimes_subtitles_and_picture(env):
    original = {p.name: p.read_bytes() for p in env['root'].glob('*.wav')}
    group = master_structure.read(env['id'], env['product'])['picture_groups']
    old_selection = master_picture._read(env['id'], env['product'])['slots']
    result, request = apply(env)
    state, bundle, project, signature = audio_timeline.load(env['id'], env['product'])
    assert state['voice_revision'] == 3 and result['committed']
    assert result['before_duration'] == 1.3 and result['after_duration'] == 1.1
    assert result['after_master_duration'] == 6.1 and result['before_master_duration'] == 6.3
    for name in ('S001.wav', 'S002.wav', 'S004.wav'):
        assert (bundle / name).read_bytes() == original[name]
    assert all((env['root'] / name).read_bytes() == value for name, value in original.items())
    assert project['slots'][3]['start_sample'] == 118400
    value = master(env)
    assert value['master_duration'] == 6.1 and not value['master_structure']['stale']
    assert master_structure.read(env['id'], env['product'])['picture_groups'] == group
    assert value['slots'][2]['picture_plan']['status'] == 'stale'
    assert value['slots'][3]['picture_plan']['applied'] and value['slots'][3]['master_start'] == 5.1
    stored = master_picture._read(env['id'], env['product'])
    assert stored['slots'] == [old_selection[1]]
    assert result['pending_selection'] == old_selection[0]
    for lang in ('zh', 'th'):
        subtitle = master_structure.artifact(env['id'], env['product'], value['master_audio']['signature'], 'master-' + lang + '.srt').read_text(encoding='utf-8')
        assert '00:00:04,000 --> 00:00:05,100' in subtitle
        assert '00:00:05,100 --> 00:00:06,100' in subtitle
        assert subtitle.count(' --> ') == 4
    assert adopt.apply(env['id'], env['product'], 'S003', request, 'test')['already_applied']
    # An identical body sent to another segment must never inherit idempotence.
    with pytest.raises(service.DomainError, match='版本已变化'):
        adopt.apply(env['id'], env['product'], 'S004', request, 'test')
    assert all(asset['status'] == 'pending' for asset in env['assets'].values())


def test_picture_explicit_resubmission_clears_only_changed_slot_review(env):
    result, _ = apply(env)
    i, p = env['id'], env['product']
    plan = master_picture._read(i, p)
    body = {k: plan['bindings'][k] for k in master_picture.BINDINGS} | {'revision': plan['revision'], 'slots': plan['slots']}
    master_picture.save(i, p, body, 'test')
    assert master(env)['audio_edit_reviews']
    plan = master_picture._read(i, p)
    selection = copy.deepcopy(result['pending_selection'])
    selection['clips'][0]['end'] = 1.1
    body.update(revision=plan['revision'], slots=[selection, *plan['slots']])
    saved = master_picture.save(i, p, body, 'test')
    assert not saved['audio_edit_reviews'] and not master(env)['audio_edit_reviews']
    assert saved['slots'][2]['applied'] and not saved['slots'][2]['reviewed']


def test_locked_group_shortened_voice_keeps_all_picture_and_requires_group_review(env):
    before = master(env)
    result, _ = apply(env, 'S001')
    after = master(env)
    assert result['locked_picture'] and result['review_slots'] == ['S001', 'S002']
    assert before['master_duration'] == after['master_duration'] == 6.3
    assert before['master_structure']['picture_groups'][0]['reference_end'] == after['master_structure']['picture_groups'][0]['reference_end'] == 4
    assert after['master_summary']['reference_only_duration'] == 1.6
    assert len(after['audio_edit_reviews']) == 2 and after['slots'][2]['picture_plan']['applied']
    response = adopt.confirm_review(env['id'], env['product'], 'S001', {'source_signature': after['audio_signature'],
        'operation_id': result['operation_id']}, 'editor')
    assert response['reviewed_slots'] == ['S001', 'S002'] and not master(env)['audio_edit_reviews']


def test_restore_previous_segment_keeps_other_current_audio_and_never_clears_picture_review(env):
    original = (env['root'] / 'S003.wav').read_bytes()
    result, _ = apply(env)
    # A later edit to another slot is retained when restoring the first slot.
    apply(env, 'S001')
    _, current_root, _, signature = audio_timeline.load(env['id'], env['product'])
    other = (current_root / 'S001.wav').read_bytes()
    body = {'source_signature': signature, 'operation_id': result['operation_id']}
    effect = adopt.restore_impact(env['id'], env['product'], 'S003', body)
    restored = adopt.restore(env['id'], env['product'], 'S003', body | {'impact_signature': effect['impact_signature']}, 'editor')
    _, new_root, _, _ = audio_timeline.load(env['id'], env['product'])
    assert (new_root / 'S003.wav').read_bytes() == original
    assert (new_root / 'S001.wav').read_bytes() == other
    assert restored['needs_review'] and master(env)['audio_edit_reviews']


def test_stale_preview_cross_product_and_concurrent_plan_edit_are_rejected(env):
    body = preview(env)
    effect = adopt.impact(env['id'], env['product'], 'S003', body)
    with pytest.raises(service.DomainError, match='不属于'):
        adopt.impact(env['id'], 'wrong', 'S003', body)
    plan = master_picture._read(env['id'], env['product'])
    plan['slots'][1]['note'] = 'a newer editor decision'
    plan['signature'] = master_picture.digest({k: v for k, v in plan.items() if k != 'signature'})
    service.atomic_json(master_picture.path(env['id']), plan)
    with pytest.raises(service.DomainError, match='重新查看'):
        adopt.apply(env['id'], env['product'], 'S003', body | {'impact_signature': effect['impact_signature']}, 'editor')
    apply(env)
    with pytest.raises(service.DomainError, match='版本已变化'):
        adopt.impact(env['id'], env['product'], 'S003', body)


def test_failed_publish_rolls_back_exact_files_and_preserves_bundle_history(env, monkeypatch):
    body = preview(env)
    effect = adopt.impact(env['id'], env['product'], 'S003', body)
    before = {name: (env['root'] / name).read_bytes() for name in adopt.NAMES}
    real_write = service.atomic_json
    failed = {'value': False}
    def fail_once(path, value):
        if str(path) == str(env['root'] / 'master-structure.json') and not failed['value']:
            failed['value'] = True
            raise OSError('simulated disk failure')
        return real_write(path, value)
    monkeypatch.setattr(service, 'atomic_json', fail_once)
    with pytest.raises(OSError, match='disk failure'):
        adopt.apply(env['id'], env['product'], 'S003', body | {'impact_signature': effect['impact_signature']}, 'test')
    assert all((env['root'] / name).read_bytes() == value for name, value in before.items())
    operation_id = next((env['root'] / 'audio-edits').glob('*/operation.json')).parent.name
    operation = adopt._read(env['id'], env['product'], operation_id)
    assert operation['status'] == 'rolled_back'
    assert audio_timeline.load(env['id'], env['product'])[3] == body['source_signature']
    monkeypatch.setattr(service, 'atomic_json', real_write)
    repeated = adopt.apply(env['id'], env['product'], 'S003', body | {'impact_signature': effect['impact_signature']}, 'test')
    assert repeated['committed'] and repeated['operation_id'] != operation_id


def test_crash_recovery_reverts_partial_publish_but_refuses_unrelated_new_state(env, monkeypatch):
    body = preview(env)
    effect = adopt.impact(env['id'], env['product'], 'S003', body)
    before = {name: (env['root'] / name).read_bytes() for name in adopt.NAMES}
    real_write = service.atomic_json
    class Crash(BaseException):
        pass
    def crash(path, value):
        if str(path) == str(env['root'] / 'master-structure.json'):
            raise Crash()
        return real_write(path, value)
    monkeypatch.setattr(service, 'atomic_json', crash)
    with pytest.raises(Crash):
        adopt.apply(env['id'], env['product'], 'S003', body | {'impact_signature': effect['impact_signature']}, 'test')
    monkeypatch.setattr(service, 'atomic_json', real_write)
    state = production.read(env['id'], env['product'])
    state['message'] = 'unrelated later write'
    real_write(env['root'] / 'state.json', state)
    snapshot = {name: (env['root'] / name).read_bytes() for name in adopt.NAMES}
    with pytest.raises(service.DomainError, match='其他修改'):
        adopt.recover()
    assert all((env['root'] / name).read_bytes() == value for name, value in snapshot.items())
    # Remove only the simulated unrelated write to exercise ordinary restart recovery.
    operation = adopt._read(env['id'], env['product'], next((env['root'] / 'audio-edits').glob('*/operation.json')).parent.name)
    state['message'] = '本段口播已采用，母版和中泰字幕已重算；请核对受影响音画。'
    real_write(env['root'] / 'state.json', state)
    assert service.file_hash(env['root'] / 'state.json') == operation['after_hashes']['state.json']
    adopt.recover()
    assert all((env['root'] / name).read_bytes() == value for name, value in before.items())


def test_same_slot_later_edit_cannot_be_overwritten_by_old_restore(env):
    first, _ = apply(env)
    apply(env)
    signature = audio_timeline.load(env['id'], env['product'])[3]
    before = adopt._fingerprints(env['root'])
    with pytest.raises(service.DomainError, match='后续修改'):
        adopt.restore_impact(env['id'], env['product'], 'S003', {
            'source_signature': signature, 'operation_id': first['operation_id']})
    assert adopt._fingerprints(env['root']) == before


def test_changed_preview_file_is_rejected_before_adoption(env):
    body = preview(env)
    path = master_audio.artifact(env['id'], env['product'], 'S003', body['preview_id'])
    path.write_bytes(path.read_bytes() + b'tampered')
    before = adopt._fingerprints(env['root'])
    with pytest.raises(service.DomainError, match='缺失或变化'):
        adopt.impact(env['id'], env['product'], 'S003', body)
    assert adopt._fingerprints(env['root']) == before


def test_slow_voice_that_exceeds_locked_group_is_rejected_without_cutting_picture(env):
    if not master_audio.framework_intake.FFMPEG.is_file():
        pytest.skip('local FFmpeg required')
    i, p = env['id'], env['product']
    stored = master_structure.read(i, p)
    stored['picture_groups'][0]['reference_end'] = 2.6
    saved = master_structure.save(i, p, {k: stored[k] for k in (
        'revision', 'document_digest', 'audio_signature', 'reference', 'insertions', 'picture_groups')}, 'test')
    picture = master_picture._read(i, p)
    master_picture.save(i, p, {'revision': picture['revision'], 'document_digest': saved['document_digest'],
        'audio_signature': saved['audio_signature'], 'master_signature': saved['master_audio']['signature'],
        'slots': picture['slots']}, 'test')
    info = master_audio.get(i, p, 'S001')
    slower = master_audio.preview(i, p, 'S001', {'source_signature': info['source_signature'], 'candidate_ids': [], 'speed': .8})
    before = adopt._fingerprints(env['root'])
    with pytest.raises(service.DomainError, match='口播长于连续画面'):
        adopt.impact(i, p, 'S001', {'source_signature': info['source_signature'], 'preview_id': slower['preview_id']})
    assert adopt._fingerprints(env['root']) == before



def test_extended_audition_cannot_bypass_alignment_confirmation_via_old_adoption(env):
    if not master_audio.framework_intake.FFMPEG.is_file():
        pytest.skip('local FFmpeg required')
    i, p = env['id'], env['product']
    info = master_audio.get(i, p, 'S003')
    result = master_audio.preview(i, p, 'S003', {
        'source_signature': info['source_signature'], 'candidate_ids': [], 'speed': 1.5}, max_speed=1.5)
    before = adopt._fingerprints(env['root'])
    body = {'source_signature': info['source_signature'], 'preview_id': result['preview_id']}
    with pytest.raises(service.DomainError, match='逐段音画对齐'):
        adopt.impact(i, p, 'S003', body)
    with pytest.raises(service.DomainError, match='逐段音画对齐'):
        adopt.apply(i, p, 'S003', body | {'impact_signature': 'e' * 64}, 'test')
    assert adopt._fingerprints(env['root']) == before
    assert not (env['root'] / 'audio-edits').exists()
