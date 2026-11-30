import copy
import json
import threading
from array import array
from concurrent.futures import ThreadPoolExecutor

import pytest

from workbench import audio_timeline, master_audio, master_structure as structure
from workbench import master_workspace, material_plan, production, service


@pytest.fixture
def structure_source(tmp_path_factory, monkeypatch):
    folder = tmp_path_factory.mktemp('ms')
    monkeypatch.setattr(service, 'settings', lambda: {'data': folder})
    identifier, product = '12345678-1234-1234-1234-123456789abc', 'one'
    root = production.folder(identifier)
    root.mkdir(parents=True)
    rows, slots, cursor, pcm = [], [], 0, bytearray()
    # Three spoken sections followed by an omitted source range 8.2–20.4.
    ranges = [(0, 2.6), (2.6, 4.2), (4.8, 8.2), (20.4, 21.4), (21.4, 22.4)]
    counts = [32000, 48000, 64000, 32000, 32000]
    for i, ((start, end), count) in enumerate(zip(ranges, counts), 1):
        key, data = f'S{i:03d}', array('h', [i * 100] * count).tobytes()
        master_audio._write_wav(root / (key + '.wav'), data)
        rows.append({'start': start, 'end': end, 'script_zh': '中文' + str(i), 'script_th': 'ไทย' + str(i)})
        slots.append({'id': key, 'start': cursor / 32000, 'end': (cursor + count) / 32000,
                      'start_sample': cursor, 'end_sample': cursor + count, 'reference_start': start,
                      'reference_end': end, 'speaker': '角色' + str(i), 'zh': rows[-1]['script_zh'],
                      'th': rows[-1]['script_th'], 'mode': 'review'})
        cursor += count
        pcm.extend(data)
    master_audio._write_wav(root / 'voiceover.wav', pcm)
    (root / 'zh.srt').write_text('original subtitles', encoding='utf-8')
    (root / 'th.srt').write_text('original thai subtitles', encoding='utf-8')
    state = {'id': identifier, 'product_id': product, 'document': {'segments': rows}}
    service.atomic_json(root / 'state.json', state)
    project = {'total_samples': cursor, 'audio_sha256': service.file_hash(root / 'voiceover.wav')}
    signature = {'value': 'a' * 64}
    def load(i, p):
        production.read(i, p)
        if service.file_hash(root / 'voiceover.wav') != project['audio_sha256']:
            raise service.DomainError('口播文件已变化', 409)
        return state, root, project, signature['value']
    monkeypatch.setattr(audio_timeline, 'load', load)
    base = {'production_id': identifier, 'product_id': product, 'document_digest': material_plan.fingerprint(state['document']),
            'audio_signature': signature['value'], 'audio': {'ready': True, 'duration': cursor / 32000,
            'total_samples': cursor, 'sample_rate': 32000, 'signature': signature['value'],
            'url': '/original.wav', 'waveform': [.2] * 10},
            'reference': {'available': True, 'intake_id': 'b' * 32, 'sha256': 'c' * 64, 'duration': 30},
            'slots': slots, 'batch_generation': {'blocked': False}}
    monkeypatch.setattr(master_workspace, 'get', lambda i, p: copy.deepcopy(base))
    return identifier, product, root, state, project, signature, base


def body(base, revision=0, **changes):
    return {'revision': revision, 'document_digest': base['document_digest'], 'audio_signature': base['audio_signature'],
            'reference': structure._reference(base['reference']), 'insertions': [
            {'id': 'I001', 'after_slot': 'S003', 'reference_start': 8.2, 'reference_end': 20.4,
             'mode': 'locked', 'audio_mode': 'silent', 'reason': '完整保留收拾动作'}]} | changes


def protected(root):
    return {p.name: service.file_hash(p) for p in root.iterdir() if p.is_file() and p.name != 'master-structure.json'}


def test_no_decision_get_never_saves_or_rewrites_base(structure_source):
    i, p, root, _, _, _, base = structure_source
    before = copy.deepcopy(base)
    result = structure.enrich(i, p, base)
    assert base == before and not structure.path(i).exists()
    assert not (root / 'master-structure-cache').exists()
    assert not result['master_structure']['saved'] and result['master_structure']['revision'] == 0
    assert result['master_duration'] == base['audio']['duration']
    assert result['master_audio']['url'] == base['audio']['url']
    assert all(item['kind'] == 'voice' for item in result['timeline'])
    assert all(s['master_start'] == s['start'] for s in result['slots'])


def test_save_inserts_exact_390400_silent_samples_and_preserves_all_originals(structure_source):
    i, p, root, _, project, _, base = structure_source
    before, original_base = protected(root), copy.deepcopy(base)
    result = structure.save(i, p, body(base), 'test-reviewer', base)
    assert result['master_structure']['saved'] and result['master_structure']['revision'] == 1
    assert result['master_duration'] == (project['total_samples'] + 390400) / 32000
    assert result['master_audio']['total_samples'] == project['total_samples'] + 390400
    assert result['audio'] == base['audio'] and base == original_base
    assert result['batch_generation']['blocked']
    timeline = result['timeline']
    assert [item['id'] for item in timeline] == ['S001', 'S002', 'S003', 'I001', 'S004', 'S005']
    extra = timeline[3]
    assert extra['kind'] == 'reference_only' and extra['end_sample'] - extra['start_sample'] == 390400
    assert extra['zh'] == extra['th'] == '' and extra['voice_start'] is None
    for left, right in zip(timeline, timeline[1:]):
        assert left['end_sample'] == right['start_sample']
    assert result['slots'][3]['master_start'] == 16.7 and result['slots'][3]['start'] == 4.5
    signature = result['master_structure']['signature']
    derived = structure.artifact(i, p, signature, 'master-preview.wav')
    original, preview = master_audio._pcm(root / 'voiceover.wav'), master_audio._pcm(derived)
    offset = base['slots'][2]['end_sample'] * 2
    assert preview == original[:offset] + b'\0' * (390400 * 2) + original[offset:]
    assert len(result['master_audio']['waveform']) == 512
    assert protected(root) == before
    for lang in ('zh', 'th'):
        srt = structure.artifact(i, p, signature, 'master-' + lang + '.srt').read_text(encoding='utf-8')
        assert srt.count(' --> ') == len(base['slots'])
        assert '00:00:02,500 --> 00:00:04,500' in srt
        assert '00:00:16,700 --> 00:00:17,700' in srt
        assert '00:00:04,500 --> 00:00:16,700' not in srt


def test_real_target_total_is_12949725_milliseconds_without_changing_original_axis(structure_source):
    i, p, root, state, project, _, base = structure_source
    # Keep a short fixture but extend its final voice to exactly the current
    # production's 117.29725 second source total.
    total = 3753512
    old_total = project['total_samples']
    data = master_audio._pcm(root / 'voiceover.wav') + array('h', [500] * (total - old_total)).tobytes()
    master_audio._write_wav(root / 'voiceover.wav', data)
    project.update(total_samples=total, audio_sha256=service.file_hash(root / 'voiceover.wav'))
    base['slots'][-1].update(end_sample=total, end=total / 32000)
    base['audio'].update(total_samples=total, duration=total / 32000)
    result = structure.save(i, p, body(base), 'reviewer', base)
    assert result['audio']['duration'] == 117.29725
    assert result['master_duration'] == 129.49725
    assert result['master_audio']['total_samples'] == 4143912
    assert result['timeline'][-1]['end'] == 129.49725


@pytest.mark.parametrize('change', [
    {'id': 'I002', 'after_slot': 'S999'}, {'id': '../bad'}, {'after_slot': '../state.json'},
    {'reference_start': True}, {'reference_end': float('inf')}, {'reference_start': 20.4},
    {'reference_start': 8.1}, {'reference_end': 20.5}, {'reference_start': 31, 'reference_end': 32},
    {'mode': 'replaceable'}, {'audio_mode': 'original'}, {'reason': 'x' * 1001}, {'file': '../source.video'},
])
def test_reject_invalid_overlap_missing_slot_or_unapproved_audio_modes(structure_source, change):
    i, p, _, _, _, _, base = structure_source
    value = body(base)
    value['insertions'][0].update(change)
    with pytest.raises(service.DomainError) as error:
        structure.save(i, p, value, 'reviewer', base)
    assert error.value.status == 422 and not structure.path(i).exists()


def test_reject_duplicate_reversed_ranges_and_wrong_placement(structure_source):
    i, p, _, _, _, _, base = structure_source
    value = body(base)
    duplicate = value['insertions'][0]
    for insertions in ([duplicate, duplicate],
                       [duplicate | {'reference_start': 15}, duplicate | {'id': 'I002', 'reference_end': 14}],
                       [duplicate | {'after_slot': 'S002'}]):
        with pytest.raises(service.DomainError):
            structure.save(i, p, body(base, insertions=insertions), 'reviewer', base)
    assert not structure.path(i).exists()


def test_optimistic_revision_and_concurrent_save_only_one_wins(structure_source):
    i, p, _, _, _, _, base = structure_source
    barrier = threading.Barrier(2)
    def submit():
        barrier.wait()
        try:
            return structure.save(i, p, body(base), 'reviewer', base)['master_structure']['revision']
        except service.DomainError as error:
            return error.status
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _: submit(), range(2))) == [1, 409]
    with pytest.raises(service.DomainError, match='其他页面'):
        structure.save(i, p, body(base), 'reviewer', base)


def test_stale_audio_reference_and_document_do_not_silently_apply_structure(structure_source):
    i, p, root, state, _, signature, base = structure_source
    old = structure.save(i, p, body(base), 'reviewer', base)
    signature['value'] = 'd' * 64
    base['audio_signature'] = signature['value']
    result = structure.enrich(i, p, base)
    assert result['master_structure']['stale'] and not result['master_audio']['ready']
    assert result['timeline'] == [] and result['slots'][3]['master_start'] is None
    with pytest.raises(service.DomainError, match='过期'):
        structure.artifact(i, p, old['master_structure']['signature'], 'master-preview.wav')
    signature['value'] = base['audio_signature'] = 'a' * 64
    base['reference']['sha256'] = 'd' * 64
    assert structure.enrich(i, p, base)['master_structure']['stale']
    base['reference']['sha256'] = 'c' * 64
    state['document']['segments'][0]['script_zh'] = '修改稿'
    service.atomic_json(root / 'state.json', state)
    base['document_digest'] = material_plan.fingerprint(state['document'])
    assert structure.enrich(i, p, base)['master_structure']['stale']


def test_cached_files_verified_and_rebuilt_but_old_signatures_cannot_download(structure_source, monkeypatch):
    i, p, _, _, _, _, base = structure_source
    result = structure.save(i, p, body(base), 'reviewer', base)
    signature = result['master_structure']['signature']
    target = structure.artifact(i, p, signature, 'master-preview.wav')
    before = target.read_bytes()
    target.write_bytes(b'broken')
    with pytest.raises(service.DomainError, match='缓存缺失或变化'):
        structure.artifact(i, p, signature, 'master-preview.wav')
    structure.enrich(i, p, base)
    assert target.read_bytes() == before
    original = structure._bundle
    calls = []
    def counted(*args):
        calls.append(True)
        return original(*args)
    monkeypatch.setattr(structure, '_bundle', counted)
    structure.enrich(i, p, base)
    assert calls and target.read_bytes() == before
    replacement = structure.save(i, p, body(base, revision=1, insertions=[]), 'reviewer', base)
    assert replacement['master_duration'] == base['audio']['duration']
    with pytest.raises(service.DomainError, match='过期'):
        structure.artifact(i, p, signature, 'master-preview.wav')


def test_ownership_path_traversal_and_corrupt_structure_refuse_overwrite(structure_source):
    i, p, root, _, _, _, base = structure_source
    with pytest.raises(service.DomainError, match='不属于'):
        structure.enrich(i, 'foreign', base)
    for signature, name in [('../bad', 'master-preview.wav'), ('a' * 64, '../state.json'), ('a' * 64, 'source.video')]:
        with pytest.raises(service.DomainError):
            structure.artifact(i, p, signature, name)
    structure.path(i).write_text('{broken', encoding='utf-8')
    with pytest.raises(service.DomainError, match='不能覆盖'):
        structure.save(i, p, body(base), 'reviewer', base)
    assert structure.path(i).read_text() == '{broken'


def test_render_failure_does_not_publish_partial_structure(structure_source, monkeypatch):
    i, p, root, _, _, _, base = structure_source
    before = protected(root)
    def fail(*args):
        raise service.DomainError('模拟试听失败', 409)
    monkeypatch.setattr(structure, '_bundle', fail)
    with pytest.raises(service.DomainError, match='模拟试听失败'):
        structure.save(i, p, body(base), 'reviewer', base)
    assert not structure.path(i).exists() and protected(root) == before


def test_missing_reference_or_audio_blocks_save_and_total_limit_is_enforced(structure_source):
    i, p, _, _, project, _, base = structure_source
    base['reference']['available'] = False
    with pytest.raises(service.DomainError, match='原视频当前不可用'):
        structure.save(i, p, body(base), 'reviewer', base)
    base['reference']['available'] = True
    base['audio']['ready'] = False
    with pytest.raises(service.DomainError, match='版本已变化'):
        structure.save(i, p, body(base), 'reviewer', base)
    assert not structure.enrich(i, p, base)['master_audio']['ready']
    base['audio'].update(ready=True, total_samples=590 * 32000)
    project['total_samples'] = 590 * 32000
    with pytest.raises(service.DomainError, match='超过 10 分钟'):
        structure.save(i, p, body(base), 'reviewer', base)


def test_old_batch_guard_blocks_saved_and_stale_structure_but_allows_restored_axis(structure_source):
    i, p, _, _, _, signature, base = structure_source
    assert structure.read_structure(i, p) is None
    structure.ensure_batch_generation_allowed(i, p)
    result = structure.save(i, p, body(base), 'reviewer', base)
    with pytest.raises(service.DomainError, match='旧时轴'):
        structure.ensure_batch_generation_allowed(i, p)
    signature['value'] = base['audio_signature'] = 'd' * 64
    stale = structure.enrich(i, p, base)
    assert stale['master_structure']['stale'] and stale['batch_generation']['blocked']
    with pytest.raises(service.DomainError, match='旧时轴'):
        structure.ensure_batch_generation_allowed(i, p)
    structure.save(i, p, body(base, revision=1, insertions=[]), 'reviewer', base)
    structure.ensure_batch_generation_allowed(i, p)
    assert structure.read_structure(i, p)['insertions'] == []


def test_unknown_reference_bounds_cannot_be_treated_as_non_overlapping(structure_source):
    i, p, _, _, _, _, base = structure_source
    base['slots'][1]['reference_start'] = None
    with pytest.raises(service.DomainError, match='原片范围尚未核对'):
        structure.save(i, p, body(base), 'reviewer', base)
    assert not structure.path(i).exists()


def group_body(base, revision=0, **changes):
    return body(base, revision, insertions=[], picture_groups=[{
        'id': 'G001', 'slot_ids': ['S001', 'S002', 'S003'], 'reference_start': 0,
        'reference_end': 20.4, 'mode': 'locked', 'reason': '口播延续到连续收拾画面，整段剧情保留'}], **changes)


def test_picture_group_continuous_coverage_preserves_source_asr_and_whole_voice(structure_source):
    i, p, root, _, project, _, base = structure_source
    before = protected(root)
    original_base = copy.deepcopy(base)
    result = structure.save(i, p, group_body(base), 'reviewer', base)
    group = result['master_structure']['picture_groups'][0]
    assert group['master_start'] == 0 and group['master_end'] == 20.4
    assert group['voice_duration'] == 4.5 and group['silent_duration'] == 15.9
    assert group['tail_id'] == 'I001' and result['master_structure']['insertions'] == []
    members = [item for item in result['timeline'] if item.get('picture_group_id') == 'G001']
    assert [item['id'] for item in members] == ['S001', 'S002', 'S003', 'I001']
    assert members[0]['master_reference_start'] == 0 and members[-1]['master_reference_end'] == 20.4
    for left, right in zip(members, members[1:]):
        assert left['master_reference_end'] == right['master_reference_start']
        assert left['end_sample'] == right['start_sample']
    for item in members:
        assert item['master_reference_end'] - item['master_reference_start'] == pytest.approx(item['end'] - item['start'])
        assert item['master_gap_duration'] == 0
    assert members[2]['reference_start'] == 4.8 and members[2]['master_reference_start'] == 2.5
    assert result['slots'][2]['reference_start'] == 4.8 and result['slots'][2]['master_reference_start'] == 2.5
    assert result['slots'][2]['master_mode'] == result['slots'][2]['mode'] == 'locked'
    assert result['slots'][2]['policy_mode'] == 'review' and result['slots'][2]['master_group_id'] == 'G001'
    assert result['slots'][3]['master_start'] == 20.4
    wav = structure.artifact(i, p, result['master_structure']['signature'], 'master-preview.wav')
    offset = base['slots'][2]['end_sample'] * 2
    original, edited = master_audio._pcm(root / 'voiceover.wav'), master_audio._pcm(wav)
    assert edited == original[:offset] + b'\0' * (508800 * 2) + original[offset:]
    assert result['master_summary']['reference_only_duration'] == 15.9
    assert protected(root) == before and base == original_base


def test_current_117_second_voice_produces_1256344375_second_continuous_master(structure_source):
    i, p, root, _, project, _, base = structure_source
    counts = [113314, 103654, 169042, 200000, 3167502]
    assert sum(counts) == 3753512
    cursor, data = 0, bytearray()
    for index, (slot, count) in enumerate(zip(base['slots'], counts), 1):
        slot.update(start=cursor / 32000, end=(cursor + count) / 32000,
                    start_sample=cursor, end_sample=cursor + count)
        data.extend(array('h', [index * 100] * count).tobytes())
        cursor += count
    master_audio._write_wav(root / 'voiceover.wav', data)
    project.update(total_samples=cursor, audio_sha256=service.file_hash(root / 'voiceover.wav'))
    base['audio'].update(duration=cursor / 32000, total_samples=cursor)
    result = structure.save(i, p, group_body(base), 'reviewer', base)
    assert result['audio']['duration'] == 117.29725
    assert result['master_duration'] == 125.6344375
    assert result['master_audio']['total_samples'] == 4020302
    group = result['master_structure']['picture_groups'][0]
    assert group['voice_duration'] == 12.0628125 and group['silent_duration'] == 8.3371875
    tail = result['timeline'][3]
    assert tail['start'] == tail['reference_start'] == 12.0628125
    assert tail['end'] == tail['reference_end'] == 20.4
    assert result['slots'][3]['master_start'] == 20.4
    assert result['slots'][3]['start'] == 12.0628125
    assert [s['master_reference_start'] for s in result['slots'][:3]] == [0, 3.5410625, 6.78025]
    assert [s['master_reference_end'] for s in result['slots'][:3]] == [3.5410625, 6.78025, 12.0628125]


@pytest.mark.parametrize('change', [
    {'id': 'G001/../../'}, {'slot_ids': ['S001', 'S003']}, {'slot_ids': ['S002', 'S001']},
    {'slot_ids': ['S001', 'S001']}, {'slot_ids': ['S999']}, {'slot_ids': []},
    {'reference_start': .1}, {'reference_end': 7}, {'reference_end': 21},
    {'reference_end': 31}, {'reference_end': float('nan')}, {'mode': 'replaceable'},
    {'audio_mode': 'loop'}, {'reason': 'x' * 1001},
])
def test_invalid_picture_groups_rejected(structure_source, change):
    i, p, _, _, _, _, base = structure_source
    value = group_body(base)
    value['picture_groups'][0].update(change)
    with pytest.raises(service.DomainError) as error:
        structure.save(i, p, value, 'reviewer', base)
    assert error.value.status == 422 and not structure.path(i).exists()


def test_overlong_group_voice_never_freezes_repeats_or_truncates(structure_source):
    i, p, _, _, project, _, base = structure_source
    base['slots'][2]['end_sample'] = 21 * 32000
    with pytest.raises(service.DomainError, match='口播长于连续画面'):
        structure.save(i, p, group_body(base), 'reviewer', base)
    assert not structure.path(i).exists()


def test_group_duplicate_members_or_independent_insertions_cannot_double_picture(structure_source):
    i, p, _, _, _, _, base = structure_source
    value = group_body(base)
    value['picture_groups'].append(value['picture_groups'][0] | {'id': 'G002'})
    with pytest.raises(service.DomainError, match='重复归组'):
        structure.save(i, p, value, 'reviewer', base)
    value = group_body(base)
    value['insertions'] = body(base)['insertions']
    with pytest.raises(service.DomainError, match='与连续剧情组重叠'):
        structure.save(i, p, value, 'reviewer', base)


def test_new_voice_requires_explicit_rebind_and_old_group_signature_cannot_play(structure_source):
    i, p, _, _, _, signature, base = structure_source
    first = structure.save(i, p, group_body(base), 'reviewer', base)
    old_signature = first['master_structure']['signature']
    signature['value'] = base['audio_signature'] = 'e' * 64
    assert structure.enrich(i, p, base)['master_structure']['stale']
    with pytest.raises(service.DomainError, match='过期'):
        structure.artifact(i, p, old_signature, 'master-preview.wav')
    with pytest.raises(service.DomainError, match='旧时轴'):
        structure.ensure_batch_generation_allowed(i, p)
    second = structure.save(i, p, group_body(base, 1), 'reviewer', base)
    assert second['master_structure']['signature'] != old_signature
    assert not second['master_structure']['stale'] and second['master_audio']['ready']
    with pytest.raises(service.DomainError, match='过期'):
        structure.artifact(i, p, old_signature, 'master-preview.wav')


def test_old_callers_preserve_existing_groups_unless_explicitly_cleared(structure_source):
    i, p, _, _, _, _, base = structure_source
    structure.save(i, p, group_body(base), 'reviewer', base)
    second = structure.save(i, p, body(base, 1, insertions=[]), 'reviewer', base)
    assert len(second['master_structure']['picture_groups']) == 1
    cleared = structure.save(i, p, body(base, 2, insertions=[], picture_groups=[]), 'reviewer', base)
    assert cleared['master_structure']['picture_groups'] == []
    assert cleared['master_duration'] == base['audio']['duration']
