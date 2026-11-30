import copy
import wave
from unittest.mock import Mock

import pytest

from workbench import audio_timeline, master_alignment as alignment, service


def _slots():
    return [{'id': 'S001', 'reference_start': 0, 'reference_end': 3.92},
            {'id': 'S002', 'reference_start': 9.28, 'reference_end': 11.56}]


def _wav(path, count=3200):
    with wave.open(str(path), 'wb') as stream:
        stream.setnchannels(1); stream.setsampwidth(2); stream.setframerate(alignment.RATE)
        stream.writeframes(b'\x01\x00' * count)
    return path


def test_source_windows_preserve_nonverbal_action_and_actual_onset():
    rows = alignment._windows(_slots(), 12)
    assert rows[0]['source_start'] == 0 and rows[0]['source_end'] == 3.92
    assert rows[1]['source_start'] == 3.92 and rows[1]['source_end'] == 12
    layout = alignment._layout(rows[1], 1.42)
    assert rows[1]['source_start'] + layout['leading_padding_seconds'] == pytest.approx(9.28)
    assert layout['leading_padding_seconds'] == pytest.approx(5.36)
    assert layout['gap_seconds'] == 0


def test_last_source_anchor_clamps_one_frame_container_drift():
    rows = _slots(); rows[-1]['reference_end'] = 12 + 1 / 30
    windows = alignment._windows(rows, 12)
    assert windows[-1]['source_end'] == 12
    assert windows[-1]['speech_source_end'] == 12


def test_last_source_anchor_rejects_more_than_one_frame_drift():
    rows = _slots(); rows[-1]['reference_end'] = 12.06
    with pytest.raises(service.DomainError): alignment._windows(rows, 12)


@pytest.mark.parametrize('bad', [float('nan'), -1, 3.5])
def test_overlapping_or_invalid_source_anchor_is_not_silently_reallocated(bad):
    rows = _slots(); rows[1]['reference_start'] = bad
    with pytest.raises(service.DomainError): alignment._windows(rows, 12)


def test_padding_preserves_independent_leading_and_trailing_silence(tmp_path):
    source, target = _wav(tmp_path / 'source.wav'), tmp_path / 'target.wav'
    alignment._copy_with_padding(source, target, 800, 400)
    assert audio_timeline.samples(target) == 4400
    with wave.open(str(target), 'rb') as stream: pcm = stream.readframes(4400)
    assert pcm[:800] == b'\x00\x00' * 400
    assert pcm[800:7200] == b'\x01\x00' * 3200
    assert pcm[7200:] == b'\x00\x00' * 800


def _mock_audio(monkeypatch, seconds, candidates=None):
    count = round(seconds * alignment.RATE)
    analysis = {'source_signature': 'audio', 'source_samples': count,
                'source_duration': count / alignment.RATE, 'candidates': candidates or []}
    get = Mock(return_value=analysis)
    def preview(identifier, product_id, slot_id, body, max_speed=1.25):
        assert max_speed == 1.5
        removed = sum(c['cut_end_sample'] - c['cut_start_sample'] for c in analysis['candidates']
                      if c['id'] in body['candidate_ids'])
        samples = round((count - removed) / body['speed'])
        return {'preview_id': 'a' * 64, 'audio_sha256': 'b' * 64, 'duration': samples / alignment.RATE,
                'total_samples': samples, 'removed_samples': removed, 'options': body}
    monkeypatch.setattr(alignment.master_audio, 'get', get)
    monkeypatch.setattr(alignment.master_audio, 'preview', Mock(side_effect=preview))
    return get


def _window(duration=1.88):
    return {'source_start': 0, 'source_end': duration, 'speech_source_start': 0, 'speech_source_end': duration}


def test_audio_speed_is_used_before_slowing_picture(monkeypatch):
    _mock_audio(monkeypatch, 2.3484375)
    row = alignment._plan_row('p', 'q', {'id': 'S006'}, _window(), 'align', {})
    assert row['voice_speed'] == 1.25
    assert row['picture_speed'] == 1
    assert row['gap_seconds'] == 0
    assert row['review_status'] == 'pending'


def test_higher_voice_speed_requires_audition_and_explicit_confirmation(monkeypatch):
    _mock_audio(monkeypatch, 2.8)
    row = alignment._plan_row('p', 'q', {'id': 'S006'}, _window(), 'align', {})
    assert row['voice_speed'] == 1.5
    assert row['requires_audition'] is True
    assert row['review_status'] == 'pending' and row['auditioned'] is False


def test_impossible_segment_keeps_picture_floor_and_honest_gap(monkeypatch):
    _mock_audio(monkeypatch, 5.02)
    row = alignment._plan_row('p', 'q', {'id': 'S008'}, _window(2.24), 'align', {})
    assert row['voice_speed'] == 1.5 and row['picture_speed'] == .8
    assert row['status'] == 'red'
    assert row['gap_seconds'] > .5 and row['speech_overrun_seconds'] > .5
    assert row['covered_duration'] == pytest.approx(2.8)


def test_silence_only_does_not_change_existing_speeds(monkeypatch):
    _mock_audio(monkeypatch, 2.8, [{'id': 'c', 'cut_start_sample': 100, 'cut_end_sample': 6500}])
    row = alignment._plan_row('p', 'q', {'id': 'S006'}, _window(), 'silence', {},
                              {'voice_speed': 1.2, 'picture_speed': .9, 'audio_offset_seconds': .1})
    assert row['voice_speed'] == 1.2 and row['picture_speed'] == .9
    assert row['audio_offset_seconds'] == .1 and row['removed_seconds'] == .2


@pytest.mark.parametrize('options', [{'voice_speed': 1.51}, {'picture_speed': .79},
                                   {'voice_speed': float('nan')}, {'audio_offset_seconds': -3}])
def test_manual_settings_cannot_bypass_limits(monkeypatch, options):
    _mock_audio(monkeypatch, 2.8)
    with pytest.raises(service.DomainError):
        alignment._plan_row('p', 'q', {'id': 'S006'}, _window(), 'align', options)


def _base():
    return {'audio_signature': 'audio', 'document_digest': 'doc', 'slots': _slots(),
            'reference': {'intake_id': 'intake', 'sha256': 'video', 'duration': 12},
            'audio': {'duration': 3}}


def _plan_fixture(tmp_path, monkeypatch):
    monkeypatch.setattr(alignment, '_root', lambda _: tmp_path)
    monkeypatch.setattr(alignment, '_base', lambda *_: _base())
    monkeypatch.setattr(alignment, 'read', lambda *_: None)
    monkeypatch.setattr(alignment.master_audio, '_source', lambda *args: (None, None, tmp_path / 'source.wav', 32000, 'audio'))
    _wav(tmp_path / 'source.wav', 32000)
    monkeypatch.setattr(alignment, '_build_plan_preview', lambda *args: tmp_path / 'source.wav')
    monkeypatch.setattr(alignment, '_waveform', lambda *_: [.1])
    return _mock_audio(monkeypatch, 1)


def test_selected_plan_analyzes_only_selected_and_preserves_confirmed_neighbour(tmp_path, monkeypatch):
    get = _plan_fixture(tmp_path, monkeypatch)
    value = alignment.plan('p', 'q', 'S001')
    assert get.call_count == 1 and get.call_args.args[-1] == 'S001'
    assert value['slots'][1]['mode'] == 'original'
    value['slots'][0]['review_status'] = 'confirmed'
    alignment.service.atomic_json(alignment._file('p', alignment.PLAN_NAME), value)
    original = copy.deepcopy(value['slots'][0])
    value = alignment.plan('p', 'q', 'S002')
    assert value['slots'][0] == original
    assert get.call_count == 2 and get.call_args.args[-1] == 'S002'
    assert value['slots'][1]['speech_start'] == pytest.approx(9.28)


def test_review_requires_current_audition_and_actual_gap_zero(tmp_path, monkeypatch):
    _plan_fixture(tmp_path, monkeypatch)
    value = alignment.plan('p', 'q', 'S001')
    monkeypatch.setattr(alignment, '_row_source', lambda *args: tmp_path / 'source.wav')
    value['slots'][0]['preview_sha256'] = service.file_hash(tmp_path / 'source.wav')
    service.atomic_json(alignment._file('p', alignment.PLAN_NAME), value)
    with pytest.raises(service.DomainError, match='完整试听'):
        alignment.review('p', 'q', value['plan_id'], 'S001', 'confirm', 'user')
    alignment.review('p', 'q', value['plan_id'], 'S001', 'audition', 'user')
    accepted = alignment.review('p', 'q', value['plan_id'], 'S001', 'confirm', 'user')['plan']
    assert accepted['slots'][0]['review_status'] == 'confirmed'
    assert accepted['slots'][1]['review_status'] == 'pending'
    events = alignment._history_value('p')['events']
    assert events[-1]['kind'] == 'confirm'
    assert all(event['kind'] != 'audition' for event in events)
    with pytest.raises(service.DomainError, match='逐段试听'):
        alignment._read_plan('p', 'q', value['plan_id'])


def test_history_persists_undo_redo_and_preserves_source_files(tmp_path, monkeypatch):
    _plan_fixture(tmp_path, monkeypatch)
    first = alignment.plan('p', 'q', 'S001')
    second = alignment.plan('p', 'q', 'S002')
    source_hash = service.file_hash(tmp_path / 'source.wav')
    result = alignment.history('p', 'q', 'undo', 'user', second['plan_id'])
    assert result['plan'] == first and result['history']['can_redo']
    result = alignment.history('p', 'q', 'redo', 'user', first['plan_id'])
    assert result['plan'] == second and not result['history']['can_redo']
    assert service.file_hash(tmp_path / 'source.wav') == source_hash


def test_history_rejects_stale_page_and_external_edits(tmp_path, monkeypatch):
    _plan_fixture(tmp_path, monkeypatch)
    value = alignment.plan('p', 'q', 'S001')
    with pytest.raises(service.DomainError, match='刷新'):
        alignment.history('p', 'q', 'undo', 'user', 'old')
    value['slots'][0]['voice_speed'] = 1.1
    service.atomic_json(alignment._file('p', alignment.PLAN_NAME), value)
    with pytest.raises(service.DomainError, match='其他修改'):
        alignment.history('p', 'q', 'undo', 'user', value['plan_id'])


def test_new_edit_after_undo_invalidates_redo_branch(tmp_path, monkeypatch):
    _plan_fixture(tmp_path, monkeypatch)
    alignment.plan('p', 'q', 'S001')
    value = alignment.plan('p', 'q', 'S002')
    alignment.history('p', 'q', 'undo', 'user', value['plan_id'])
    alignment.plan('p', 'q', 'S001', options={'voice_speed': 1.1})
    assert not alignment._history_flags('p')['can_redo']


def test_legacy_plan_is_blocked_from_apply(tmp_path, monkeypatch):
    monkeypatch.setattr(alignment, '_root', lambda _: tmp_path)
    service.atomic_json(tmp_path / alignment.PLAN_NAME, {'version': 'whole-master-alignment-v1'})
    with pytest.raises(service.DomainError, match='旧对齐方案'):
        alignment._read_plan('p', 'q', allow_blocked=True)


def test_tampered_picture_rate_is_blocked(tmp_path, monkeypatch):
    _plan_fixture(tmp_path, monkeypatch)
    value = alignment.plan('p', 'q', 'S001'); value['slots'][0]['picture_speed'] = .79
    service.atomic_json(tmp_path / alignment.PLAN_NAME, value)
    with pytest.raises(service.DomainError, match='速度超出'):
        alignment._read_plan('p', 'q', allow_blocked=True)


def test_waveform_uses_actual_pcm_and_padding(tmp_path):
    path = _wav(tmp_path / 'audio.wav', 32000)
    values = alignment._waveform(path, bins=4)
    assert len(values) == 4 and values == [round(1 / 32768, 6)] * 4


def _applied_operation(tmp_path, monkeypatch):
    monkeypatch.setattr(alignment, '_root', lambda _: tmp_path)
    operation_id = 'c' * 32
    directory = tmp_path / 'alignment-edits' / operation_id
    for name in ('before', 'after'): (directory / name).mkdir(parents=True)
    for name, value in (('before', {'stage': 'before'}), ('after', {'stage': 'after'})):
        service.atomic_json(directory / name / 'state.json', value)
    service.atomic_json(tmp_path / 'state.json', {'stage': 'after'})
    before = {name: None for name in alignment.SNAPSHOT_NAMES}
    after = dict(before)
    before['state.json'] = service.file_hash(directory / 'before' / 'state.json')
    after['state.json'] = service.file_hash(directory / 'after' / 'state.json')
    operation = {'id': operation_id, 'production_id': 'p', 'product_id': 'q', 'status': 'committed',
                 'before_hashes': before, 'after_hashes': after, 'result': {'operation_id': operation_id},
                 'plan_hash': alignment._hash(None)}
    service.atomic_json(directory / 'operation.json', operation)
    monkeypatch.setattr(alignment.audio_timeline, 'load', lambda *args: None)
    return operation_id, directory


def test_applied_operation_undo_redo_restores_same_saved_state_without_reprocessing(tmp_path, monkeypatch):
    operation_id, directory = _applied_operation(tmp_path, monkeypatch)
    alignment.restore('p', 'q', operation_id, 'user')
    assert alignment._read_json(tmp_path / 'state.json') == {'stage': 'before'}
    assert alignment._read_json(directory / 'operation.json')['status'] == 'rolled_back'
    alignment.redo('p', 'q', operation_id, 'user')
    assert alignment._read_json(tmp_path / 'state.json') == {'stage': 'after'}
    assert alignment._read_json(directory / 'operation.json')['status'] == 'committed'


def test_applied_undo_refuses_newer_work_without_changing_files(tmp_path, monkeypatch):
    operation_id, _ = _applied_operation(tmp_path, monkeypatch)
    service.atomic_json(tmp_path / 'state.json', {'stage': 'new-user-work'})
    with pytest.raises(service.DomainError, match='其他修改'):
        alignment.restore('p', 'q', operation_id, 'user')
    assert alignment._read_json(tmp_path / 'state.json') == {'stage': 'new-user-work'}


def test_applied_redo_validates_all_backups_before_mutation(tmp_path, monkeypatch):
    operation_id, directory = _applied_operation(tmp_path, monkeypatch)
    alignment.restore('p', 'q', operation_id, 'user')
    service.atomic_json(directory / 'after' / 'state.json', {'stage': 'corrupted'})
    with pytest.raises(service.DomainError, match='备份校验'):
        alignment.redo('p', 'q', operation_id, 'user')
    assert alignment._read_json(tmp_path / 'state.json') == {'stage': 'before'}


def test_plan_update_rejects_stale_expected_plan_before_analysis(tmp_path, monkeypatch):
    get = _plan_fixture(tmp_path, monkeypatch)
    value = alignment.plan('p', 'q', 'S001')
    with pytest.raises(service.DomainError, match='其他页面'):
        alignment.plan('p', 'q', 'S002', expected_plan_id='old')
    assert get.call_count == 1
    alignment.plan('p', 'q', 'S002', expected_plan_id=value['plan_id'])
    assert get.call_count == 2


def test_hidden_v1_plan_allows_first_v2_edit_with_empty_cas(tmp_path, monkeypatch):
    _plan_fixture(tmp_path, monkeypatch)
    service.atomic_json(tmp_path / alignment.PLAN_NAME,
                        {'version': 'whole-master-alignment-v1', 'plan_id': 'legacy'})
    value = alignment.plan('p', 'q', 'S001', expected_plan_id='')
    assert value['version'] == alignment.VERSION


def test_failed_history_write_rolls_plan_back_and_keeps_undo_usable(tmp_path, monkeypatch):
    _plan_fixture(tmp_path, monkeypatch)
    first = alignment.plan('p', 'q', 'S001')
    original_write = service.atomic_json
    def fail_history(path, value):
        if path.name == alignment.HISTORY_NAME: raise OSError('injected history write failure')
        return original_write(path, value)
    monkeypatch.setattr(service, 'atomic_json', fail_history)
    with pytest.raises(OSError, match='injected'):
        alignment.plan('p', 'q', 'S002')
    assert alignment._read_json(tmp_path / alignment.PLAN_NAME) == first
    monkeypatch.setattr(service, 'atomic_json', original_write)
    result = alignment.history('p', 'q', 'undo', 'user', first['plan_id'])
    assert result['plan'] is None


def test_prepared_plan_transaction_recovers_after_interrupted_second_write(tmp_path, monkeypatch):
    _plan_fixture(tmp_path, monkeypatch)
    first = alignment.plan('p', 'q', 'S001')
    before_history = alignment._history_value('p')
    changed = copy.deepcopy(first); changed['slots'][0]['voice_speed'] = 1.1
    directory = tmp_path / 'alignment-plan-transactions' / ('d' * 32)
    directory.mkdir(parents=True)
    journal = {'status': 'prepared', 'before': {alignment.PLAN_NAME: first, alignment.HISTORY_NAME: before_history},
               'after': {alignment.PLAN_NAME: changed, alignment.HISTORY_NAME: {'events': [], 'cursor': 0}}}
    service.atomic_json(tmp_path / alignment.PLAN_NAME, changed)
    alignment._recover_plan_transaction(directory, journal)
    assert alignment._read_json(tmp_path / alignment.PLAN_NAME) == first
    assert alignment._history_value('p') == before_history


def test_applied_redo_is_invalidated_by_new_plan_edit(tmp_path, monkeypatch):
    operation_id, _ = _applied_operation(tmp_path, monkeypatch)
    alignment.restore('p', 'q', operation_id, 'user')
    service.atomic_json(tmp_path / alignment.PLAN_NAME, {'new': 'edit'})
    with pytest.raises(service.DomainError, match='修改对齐方案'):
        alignment.redo('p', 'q', operation_id, 'user')
    assert alignment._read_json(tmp_path / 'state.json') == {'stage': 'before'}
