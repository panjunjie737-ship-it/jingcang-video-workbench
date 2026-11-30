import copy
import json
import shutil
import unicodedata

import pytest

from workbench import caption_layout as layout, finishing as f, service, batch_render_worker, voiced_render
from test_finishing import case, body, FF

LONG = ('ถ้าห้องน้ำที่บ้านมีคราบปัสสาวะสะสมจนหนักถึงขั้นอยากเปลี่ยนโถใหม่'
        'น้ำยาทำความสะอาดห้องน้ำGLITแบบสเปรย์มีประสิทธิภาพในหนึ่งเดียวตัวนี้คุณต้องลองจริงๆ')


def test_icu_wrap_preserves_thai_marks_characters_and_cue_times(case, tmp_path):
    font = voiced_render.thai_font()
    style = f.DEFAULT_STYLE | {'margin_v': 480}
    cues = [{'slot_id': 'S012', 'start': 61.1234375, 'end': 72.5525, 'text': LONG},
            {'slot_id': 'S022', 'start': 119.1234375, 'end': 124.5273125,
             'text': 'คราบเหลืองกับคราบตะกรันที่น่ารำคาญก็ทำความสะอาดได้หมดเหมาะกับคนขี้เกียจอย่างฉันจริงๆ'}]
    result = layout.prepare(cues, style, font, packaging=True)
    assert result['version'] == layout.VERSION
    for original, shown in zip(cues, result['captions']):
        assert shown['text'].replace('\n', '') == original['text']
        assert (shown['slot_id'], shown['start'], shown['end']) == (original['slot_id'], original['start'], original['end'])
        for line in shown['text'].splitlines():
            assert not unicodedata.category(line[0]).startswith('M')
        bounds = layout.render_rgba(shown['text'], style, font, FF, tmp_path / (original['slot_id']+'.png'))
        assert bounds == shown['bounds']
        assert bounds['left'] >= style['margin_l'] and bounds['right'] <= 720-style['margin_r']
        assert bounds['top'] >= 330 and bounds['bottom'] <= 804
    assert result['warnings']  # Safe width is not a claim of word-level speech alignment.


def test_srt_ass_and_browser_display_use_identical_wrapping(case, tmp_path):
    value = f.get('p', 'product', include_music=False)
    update = body(value); update['captions'][0]['text'] = LONG
    saved = f.save('p', 'product', update)
    assert saved['captions'][0]['text'] == LONG  # Narrated/script editing text unchanged.
    assert saved['display_captions'][0]['lines'] > 2
    assert f.subtitle('p', 'product', 'th') == f.srt_text(saved['display_captions'])
    root = tmp_path/'export'; root.mkdir()
    font = voiced_render.thai_font(); shutil.copyfile(font['path'], root/'ThaiFont.ttf')
    frozen, hashes = f.freeze(root, f.render_config('p', 'product', case.master), saved['slots'])
    batch_render_worker.make_ass(root, {'finishing': frozen, 'font': font, 'slots': []})
    ass = (root/'captions.ass').read_text(encoding='utf-8')
    assert 'WrapStyle: 2' in ass
    assert layout.safe_text(saved['display_captions'][0]['text']) in ass
    assert (root/'th.srt').read_text(encoding='utf-8') == f.subtitle('p', 'product', 'th')
    assert hashes['th.srt'] == service.file_hash(root/'th.srt')


def test_too_tall_subtitle_blocks_save_instead_of_clipping(case):
    value = f.get('p', 'product', include_music=False)
    update = body(value); update['captions'][0]['text'] = 'ทำความสะอาดห้องน้ำ' * 80
    with pytest.raises(service.DomainError, match='气口'):
        f.save('p', 'product', update)
    assert not (case.root/'finishing.json').exists()


def test_renderer_version_invalidates_finishing_signature(case, monkeypatch):
    value = f.get('p', 'product', include_music=False)
    saved = f.save('p', 'product', body(value))
    monkeypatch.setattr(layout, 'VERSION', 'future-layout-with-new-font-geometry')
    changed = f.get('p', 'product', include_music=False)
    assert changed['signature'] != saved['signature'] and changed['revision'] == saved['revision']
