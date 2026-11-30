import copy
import unicodedata

import pytest

from workbench import caption_layout as layout, finishing as f, service
from test_finishing import case, body, FF


def draft(value):
    return {key: copy.deepcopy(value[key]) for key in ('revision', 'master_signature', 'captions', 'style')}


def test_batch_wrap_uses_unsaved_draft_keeps_timing_words_and_persistence(case):
    if not FF.exists(): pytest.skip('local FFmpeg required')
    saved = f.save('p', 'product', body(f.get('p', 'product', include_music=False)))
    original_file = (case.root / 'finishing.json').read_bytes()
    payload = draft(saved)
    payload['style'].update(font_size=32, margin_l=180, margin_r=180)
    payload['captions'][0].update(id='draft-first', text='ฉันจะพาเพื่อนร่วมห้องหนุ่มหล่อสองคนมาอยู่ร่วมกับคุณ')
    payload['captions'][1].update(id='draft-second', text='ทำความสะอาดห้องน้ำ' * 40)
    before = copy.deepcopy(payload)
    result = f.wrap_captions('p', 'product', payload)
    assert result['summary'] == {'total': 2, 'changed': 1, 'unchanged': 0, 'needs_split': 1, 'errors': 0}
    first = result['captions'][0]
    assert len(first['text'].splitlines()) == 2
    assert first['text'].replace('\n', '') == before['captions'][0]['text']
    boundaries, position = set(), 0
    for word in layout._dictionary_words(before['captions'][0]['text']):
        position += len(word)
        boundaries.add(position)
    assert len(first['text'].split('\n')[0]) in boundaries
    assert all(not unicodedata.category(line[0]).startswith('M') for line in first['text'].splitlines())
    for original, changed in zip(before['captions'], result['captions']):
        assert {k: v for k, v in changed.items() if k != 'text'} == {k: v for k, v in original.items() if k != 'text'}
    assert result['captions'][1] == before['captions'][1]
    assert (case.root / 'finishing.json').read_bytes() == original_file
    assert payload == before
    # Retrying with the resulting draft is idempotent and cannot accumulate cuts.
    again = f.wrap_captions('p', 'product', payload | {'captions': result['captions']})
    assert again['captions'] == result['captions']


def test_batch_wrap_conflicts_and_invalid_binding_do_not_mutate(case):
    current = f.get('p', 'product', include_music=False)
    payload = draft(current)
    with pytest.raises(service.DomainError, match='不属于'):
        f.wrap_captions('p', 'other', payload)
    with pytest.raises(service.DomainError, match='其他页面'):
        f.wrap_captions('p', 'product', payload | {'revision': 99})
    with pytest.raises(service.DomainError, match='时轴已变化'):
        f.wrap_captions('p', 'product', payload | {'master_signature': 'old'})
    payload['captions'][0]['end'] = 1.8
    with pytest.raises(service.DomainError, match='对应口播段内'):
        f.wrap_captions('p', 'product', payload)
    assert not (case.root / 'finishing.json').exists()


def test_batch_rechecks_concurrent_time_axis_change(case, monkeypatch):
    payload = draft(f.get('p', 'product', include_music=False))
    def updated(captions, style, **kwargs):
        case.master['audio_signature'] = 'changed'
        return {'captions': captions}
    monkeypatch.setattr(layout, 'reflow_batch', updated)
    with pytest.raises(service.DomainError, match='换行期间'):
        f.wrap_captions('p', 'product', payload)
    assert not (case.root / 'finishing.json').exists()


def test_dictionary_unavailable_never_splits_words_or_thai_graphemes(monkeypatch):
    def unavailable(text):
        raise OSError('no ICU')
    monkeypatch.setattr(layout, '_dictionary_words', unavailable)
    assert layout._whole_word_wrap('unbreakableword', 5, len) is None
    assert layout._whole_word_wrap('ทำความสะอาด', 5, len) is None
    assert layout._whole_word_wrap('one two', 4, len) == 'one \ntwo'


def test_one_render_failure_keeps_its_cue_without_aborting_batch(case, monkeypatch):
    def pixels(text, *args):
        if text == 'bad':
            raise service.DomainError('排版预检失败', 409)
        return {'left': 100, 'right': 400, 'top': 950, 'bottom': 1000}
    monkeypatch.setattr(layout, 'render_rgba', pixels)
    cues = [{'id': 'a', 'slot_id': 'S001', 'start': 0, 'end': 1, 'text': 'bad'},
            {'id': 'b', 'slot_id': 'S002', 'start': 2, 'end': 3, 'text': 'good'}]
    result = layout.reflow_batch(cues, f.DEFAULT_STYLE)
    assert [row['status'] for row in result['results']] == ['error', 'unchanged']
    assert result['captions'] == cues and result['summary']['errors'] == 1


def test_batch_can_reflow_multiline_draft_but_save_still_enforces_two_lines(case):
    value = f.get('p', 'product', include_music=False)
    payload = draft(value)
    payload['captions'][0]['text'] = 'สวัสดี\nค่ะ\nดูตรงนี้'
    result = f.wrap_captions('p', 'product', payload)
    assert result['summary']['changed'] == 1
    assert result['captions'][0]['text'].replace('\n', '') == 'สวัสดีค่ะดูตรงนี้'
    assert len(result['captions'][0]['text'].splitlines()) <= 2
    with pytest.raises(service.DomainError, match='最多两行'):
        f.save('p', 'product', body(value) | {'captions': payload['captions']})
