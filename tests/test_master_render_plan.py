"""Pure snapshot tests: no file/DB/network/media access is needed by compiler."""
import copy
import math

import pytest

from workbench.master_render_plan import compile

RATE = 32000
ASSET = 'a' * 32
SHA = 'b' * 64


def master(lengths=(32000, 48000, 40000)):
    result = {'audio': {'ready': True}, 'audio_signature': 'c' * 64,
              'document_digest': 'd' * 64, 'stale': False,
              'master_audio': {'ready': True, 'sample_rate': RATE, 'total_samples': sum(lengths),
                               'signature': 'c' * 64},
              'reference': {'available': True, 'duration': 200.0, 'url': '/api/original'},
              'master_structure': {'stale': False, 'picture_groups': [], 'insertions': []},
              'picture_plan': {'saved': False, 'available': True, 'stale': False},
              'policy': {'stale': False}, 'slots': [], 'timeline': []}
    cursor = 0
    for i, count in enumerate(lengths):
        key = f'S{i + 1:03}'
        source = i * 30.0
        row = {'id': key, 'kind': 'voice', 'start': cursor / RATE, 'end': (cursor + count) / RATE,
               'start_sample': cursor, 'end_sample': cursor + count,
               'master_reference_start': source, 'master_reference_end': source + count / RATE,
               'master_covered_duration': count / RATE, 'master_group_id': None,
               'zh': f'理解稿 {i + 1}', 'th': f'ไทย {i + 1}', 'speaker': '角色'}
        result['timeline'].append(row)
        result['slots'].append({'id': key, 'start': cursor / RATE, 'end': (cursor + count) / RATE,
                                'master_start': row['start'], 'master_end': row['end'],
                                'master_start_sample': cursor, 'master_end_sample': cursor + count,
                                'reference_start': source, 'reference_end': source + count / RATE,
                                'zh': '故意不同的旧字幕', 'th': 'old',
                                'picture_plan': {'status': 'unassigned', 'segments': []}})
        cursor += count
    return result


def shift(row, count, prefix=''):
    for key in ('start_sample', 'end_sample'):
        row[prefix + key] += count
    for key in ('start', 'end'):
        row[prefix + key] += count / RATE


def insert(value, index, start, end, grouped=False):
    previous = value['timeline'][index]
    count = round((end - start) * RATE)
    a = previous['end_sample']
    row = {'kind': 'reference_only', 'id': 'I001', 'start': a / RATE, 'end': (a + count) / RATE,
           'start_sample': a, 'end_sample': a + count, 'master_reference_start': start,
           'master_reference_end': end, 'master_covered_duration': count / RATE,
           'zh': '不应进入字幕', 'th': 'not a subtitle', 'master_group_id': 'G001' if grouped else None}
    for future in value['timeline'][index + 1:]:
        shift(future, count)
    for slot in value['slots'][index + 1:]:
        shift(slot, count, 'master_')
    value['timeline'].insert(index + 1, row)
    value['master_audio']['total_samples'] += count
    if not grouped:
        value['master_structure']['insertions'] = [{'id': 'I001', 'after_slot': previous['id'],
             'reference_start': start, 'reference_end': end, 'mode': 'locked', 'audio_mode': 'silent'}]
    return row


def grouped_master():
    value = master((113314, 103654, 169042, 64000))
    end = 20.2333125
    voice_end = value['timeline'][2]['end']
    insert(value, 2, voice_end, end, grouped=True)
    value['master_structure']['picture_groups'] = [{'id': 'G001', 'slot_ids': ['S001', 'S002', 'S003'],
          'mode': 'locked', 'reference_start': 0, 'reference_end': end, 'tail_id': 'I001'}]
    for row in value['timeline'][:3]:
        row.update(master_group_id='G001', master_reference_start=row['start'], master_reference_end=row['end'])
    for slot in value['slots'][:3]:
        slot['picture_plan']['status'] = 'locked'
    return value


def clip(a, b, start=0.0, kind='asset', pending=True):
    result = {'kind': kind, 'start_sample': a, 'end_sample': b, 'start': a / RATE, 'end': b / RATE,
              'source_start': start if kind != 'gap' else None,
              'source_end': start + (b - a) / RATE if kind != 'gap' else None,
              'url': '/api/media/' + ASSET, 'playback_rate': 1, 'pending_review': pending}
    if kind == 'asset':
        result.update(asset_id=ASSET, asset_sha256=SHA, asset_status='pending' if pending else 'approved')
    return result


def assign(value, index, clips):
    value['slots'][index]['picture_plan'] = {'status': 'assigned', 'applied': True,
                                           'stale': False, 'segments': clips}


def assert_partition(plan):
    cursor = 0
    for row in sorted(plan['segments'] + plan['gaps'], key=lambda s: s['start_sample']):
        assert row['start_sample'] == cursor
        assert row['end_sample'] > cursor
        cursor = row['end_sample']
    assert cursor == plan['total_samples']


def test_complete_reference_plan_uses_new_subtitles_without_mutating_snapshot():
    value = master()
    before = copy.deepcopy(value)
    plan = compile(value)
    assert value == before
    assert plan['can_render_review'] and not plan['gaps']
    assert plan['total_samples'] == 120000 and plan['frames'] == 113
    assert [s['zh'] for s in plan['slots']] == ['理解稿 1', '理解稿 2', '理解稿 3']
    assert 'url' not in str(plan) and 'path' not in str(plan)
    assert_partition(plan)


def test_continuous_group_is_one_segment_including_silent_tail_not_double_counted():
    value = grouped_master()
    plan = compile(value)
    assert plan['can_render_review']
    assert len(plan['segments']) == 2 and len(plan['slots']) == 4
    group = plan['segments'][0]
    assert group['source_start'] == 0 and group['source_end'] == 20.2333125
    assert group['end_sample'] == 647466 and group['group_id'] == 'G001'
    assert group['timeline_ids'] == ['S001', 'S002', 'S003', 'I001']
    assert [s['id'] for s in plan['slots']] == ['S001', 'S002', 'S003', 'S004']
    assert plan['slots'][3]['start_sample'] == 647466
    assert value['slots'][3]['start'] == 12.0628125  # old voice axis remains untouched
    assert_partition(plan)


def test_independent_insertion_retains_old_129_second_axis_and_has_no_subtitle():
    value = master((113314, 103654, 169042, 3367502))  # 117.29725 seconds
    value['reference']['duration'] = 300
    insert(value, 2, 8.2, 20.4)
    plan = compile(value)
    assert plan['can_render_review']
    assert plan['total_samples'] / RATE == 129.49725
    inserted = next(s for s in plan['segments'] if s['slot_id'] == 'I001')
    assert inserted['after_slot'] == 'S003'
    assert inserted['end_sample'] - inserted['start_sample'] == 390400
    assert all(s['id'] != 'I001' for s in plan['slots'])
    assert plan['slots'][3]['start'] == 24.2628125
    assert_partition(plan)


def test_picture_assignment_has_priority_and_preserves_hash_pending_set():
    value = master((64000,))
    assign(value, 0, [clip(0, 32000, 2), clip(32000, 64000, 4)])
    plan = compile(value)
    assert plan['can_render_review']
    assert all(s['kind'] == 'asset' and s['asset_sha256'] == SHA for s in plan['segments'])
    assert plan['pending_assets'] == [ASSET]
    assert [s['source_start'] for s in plan['segments']] == [2, 4]
    assert_partition(plan)


def test_approved_asset_is_not_reclassified_pending():
    value = master((64000,))
    assign(value, 0, [clip(0, 64000, pending=False)])
    assert compile(value)['pending_assets'] == []


@pytest.mark.parametrize('explicit', [True, False])
def test_partial_assignment_never_falls_back_to_reference(explicit):
    value = master((64000,))
    clips = [clip(0, 32000)] + ([clip(32000, 64000, kind='gap')] if explicit else [])
    assign(value, 0, clips)
    plan = compile(value)
    assert not plan['can_render_review']
    assert len(plan['segments']) == 1 and plan['segments'][0]['kind'] == 'asset'
    assert plan['gaps'][0]['start_sample'] == 32000
    assert plan['gaps'][0]['end_sample'] == 64000
    assert_partition(plan)


def test_reference_fallback_trims_to_available_source_with_exact_gap():
    value = master((64000,))
    value['timeline'][0].update(master_reference_start=1, master_reference_end=3,
                                 master_covered_duration=2)
    value['reference']['duration'] = 2.123456
    plan = compile(value)
    safe_count = math.floor((2.123456 - 1) * RATE + 1e-7)
    assert not plan['can_render_review']
    assert plan['segments'][0]['end_sample'] == safe_count
    assert plan['segments'][0]['source_end'] <= 2.123456
    assert plan['gaps'][0]['start_sample'] == safe_count
    assert_partition(plan)


def test_missing_reference_is_full_gap_without_fake_freeze():
    value = master((64000,))
    value['reference']['available'] = False
    plan = compile(value)
    assert not plan['can_render_review'] and plan['segments'] == []
    assert plan['gaps'][0]['end_sample'] == 64000
    assert_partition(plan)


@pytest.mark.parametrize('field', ['stale', 'master_structure', 'picture_plan', 'policy', 'slot'])
def test_stale_snapshot_blocks_without_successful_reference_fallback(field):
    value = master()
    if field == 'stale':
        value['stale'] = True
    elif field == 'slot':
        value['slots'][0]['picture_plan'].update(status='stale', stale=True)
    else:
        value[field]['stale'] = True
    plan = compile(value)
    assert not plan['can_render_review'] and '过期' in plan['blocking_reasons'][0]
    assert plan['segments'] == []
    assert_partition(plan)


def test_binding_mismatch_blocks_even_if_stale_flag_was_false():
    value = master()
    value['picture_plan']['bindings'] = {'audio_signature': 'f' * 64}
    plan = compile(value)
    assert not plan['can_render_review'] and '绑定不一致' in plan['blocking_reasons'][0]


def test_frame_boundaries_round_cumulative_samples_not_each_clip():
    value = master((1067, 1067, 1067))
    plan = compile(value)
    assert plan['can_render_review']
    assert plan['frames'] == 4  # per-clip ceil would incorrectly yield 6
    assert [(s['start_frame'], s['end_frame']) for s in plan['segments']] == [(0, 2), (2, 3), (3, 4)]
    assert sum(s['end_frame'] - s['start_frame'] for s in plan['segments']) == plan['frames']


@pytest.mark.parametrize('count', [1, 500, 1066])
def test_shorter_than_one_frame_is_preserved_and_blocked(count):
    plan = compile(master((count,)))
    assert not plan['can_render_review']
    assert len(plan['segments']) == 1
    assert plan['segments'][0]['end_sample'] == count
    assert '不足一帧' in plan['blocking_reasons'][0]


def test_zero_allocated_frame_is_not_silently_omitted():
    plan = compile(master((1067, 1, 32000)))
    assert not plan['can_render_review']
    assert len(plan['segments']) == 3
    assert plan['segments'][1]['start_frame'] == plan['segments'][1]['end_frame'] == 2
    assert_partition(plan)


@pytest.mark.parametrize('mutation', ['overlap', 'hole', 'missing_slot', 'wrong_master_axis', 'wrong_seconds'])
def test_inconsistent_master_timeline_fails_closed(mutation):
    value = master()
    if mutation in ('overlap', 'hole'):
        shift(value['timeline'][1], -1 if mutation == 'overlap' else 1)
    elif mutation == 'missing_slot':
        value['slots'].pop()
    elif mutation == 'wrong_master_axis':
        value['slots'][1]['master_start_sample'] += 1
    else:
        value['timeline'][1]['start'] += 0.01
    plan = compile(value)
    assert not plan['can_render_review'] and not plan['segments']
    assert_partition(plan)


@pytest.mark.parametrize('mutation', ['overlap', 'source_short', 'bad_hash', 'bad_id', 'speed', 'nan'])
def test_invalid_assigned_media_is_rejected(mutation):
    value = master((64000,))
    first, second = clip(0, 32000), clip(32000, 64000, 3)
    if mutation == 'overlap':
        second['start_sample'] -= 1
        second['start'] -= 1 / RATE
    elif mutation == 'source_short':
        first['source_end'] -= 1 / RATE
    elif mutation == 'bad_hash':
        first['asset_sha256'] = 'wrong'
    elif mutation == 'bad_id':
        first['asset_id'] = '../other.mp4'
    elif mutation == 'speed':
        first['playback_rate'] = 1.25
    else:
        first['source_start'] = float('nan')
    assign(value, 0, [first, second])
    plan = compile(value)
    assert not plan['can_render_review'] and not plan['segments']


@pytest.mark.parametrize('mutation', ['wrong_mapping', 'overlap_assignment', 'missing_tail', 'source_overrun', 'undeclared'])
def test_invalid_groups_never_duplicate_or_extend_source(mutation):
    value = grouped_master()
    if mutation == 'wrong_mapping':
        value['timeline'][1]['master_reference_start'] -= .1
    elif mutation == 'overlap_assignment':
        assign(value, 0, [clip(0, 113314)])
    elif mutation == 'missing_tail':
        value['timeline'][3]['master_group_id'] = None
    elif mutation == 'source_overrun':
        value['reference']['duration'] = 20
    else:
        value['master_structure']['picture_groups'] = []
    plan = compile(value)
    assert not plan['can_render_review'] and not plan['segments']


def test_locked_group_without_silent_tail_still_compiles_once():
    value = master((32000, 32000))
    value['master_structure']['picture_groups'] = [{'id': 'G001', 'slot_ids': ['S001', 'S002'],
         'mode': 'locked', 'reference_start': 0, 'reference_end': 2}]
    for row in value['timeline']:
        row.update(master_group_id='G001', master_reference_start=row['start'], master_reference_end=row['end'])
    plan = compile(value)
    assert plan['can_render_review'] and len(plan['segments']) == 1
    assert len(plan['slots']) == 2 and plan['frames'] == 60


@pytest.mark.parametrize('value', [None, [], {}, {'master_audio': {'total_samples': True}},
                                  {'master_audio': {'total_samples': 32000, 'sample_rate': 16000}}])
def test_missing_or_invalid_master_returns_blocked_plan(value):
    plan = compile(value)
    assert not plan['can_render_review'] and plan['blocking_reasons']


@pytest.mark.parametrize('field', ['audio', 'group_plan'])
def test_nested_invalid_types_return_blocked_plan(field):
    value = grouped_master()
    if field == 'audio':
        value['audio'] = []
    else:
        value['slots'][0]['picture_plan'] = []
    plan = compile(value)
    assert not plan['can_render_review'] and plan['blocking_reasons']



def test_aligned_reference_uses_speed_and_captions_only_during_speech():
    value = master((4 * RATE,))
    row, slot = value['timeline'][0], value['slots'][0]
    row.update(master_reference_start=10., master_reference_end=13.2,
               picture_playback_rate=.8, master_covered_duration=4.,
               speech_start_sample=RATE, speech_end_sample=3 * RATE)
    slot.update(picture_playback_rate=.8)
    result = compile(value)
    assert result['can_render_review'], result['blocking_reasons']
    assert result['segments'][0]['source_end'] == pytest.approx(13.2)
    assert result['segments'][0]['playback_rate'] == .8
    assert result['segments'][0]['end_sample'] == 4 * RATE
    assert result['slots'][0]['start_sample'] == RATE
    assert result['slots'][0]['end_sample'] == 3 * RATE
    assert_partition(result)


@pytest.mark.parametrize('rate', [.79, 1.01, 0, float('nan'), float('inf'), '0.8'])
def test_alignment_export_rejects_invalid_picture_speed(rate):
    value = master((RATE,))
    value['timeline'][0]['picture_playback_rate'] = rate
    assert not compile(value)['can_render_review']


def test_alignment_export_keeps_real_gap_at_speed_floor():
    value = master((4 * RATE,))
    value['timeline'][0].update(master_reference_start=10., master_reference_end=12.4,
                                picture_playback_rate=.8, master_covered_duration=3.)
    result = compile(value)
    assert not result['can_render_review']
    assert result['gaps'][0]['end_sample'] - result['gaps'][0]['start_sample'] == RATE
    assert result['segments'][0]['source_end'] == pytest.approx(12.4)


@pytest.mark.parametrize('start,end', [(-1, 1000), (0, RATE + 1), (100, 100)])
def test_alignment_export_rejects_invalid_speech_interval(start, end):
    value = master((RATE,))
    value['timeline'][0].update(speech_start_sample=start, speech_end_sample=end)
    assert not compile(value)['can_render_review']


def test_alignment_stale_mapping_cannot_export():
    value = master()
    value['alignment'] = {'stale': True}
    assert not compile(value)['can_render_review']



def test_alignment_sample_rounding_preserves_exact_source_end_without_false_gap():
    value = master((4 * RATE,))
    end = 3.199992  # .32 sample short after 0.8x conversion and PCM rounding.
    value['timeline'][0].update(master_reference_start=0., master_reference_end=end,
                                picture_playback_rate=.8, master_covered_duration=end / .8)
    result = compile(value)
    assert result['can_render_review'], result['blocking_reasons']
    assert not result['gaps']
    assert result['segments'][0]['source_end'] == end
    assert result['segments'][0]['end_sample'] == 4 * RATE


def test_alignment_two_missing_samples_are_not_hidden_as_rounding():
    value = master((4 * RATE,))
    end = (4 - 2 / RATE) * .8
    value['timeline'][0].update(master_reference_start=0., master_reference_end=end,
                                picture_playback_rate=.8, master_covered_duration=end / .8)
    result = compile(value)
    assert not result['can_render_review']
    assert result['gaps']
