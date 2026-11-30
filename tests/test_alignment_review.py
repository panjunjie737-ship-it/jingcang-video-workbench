"""Concentrated alignment review must never modify approved text or audio."""
import copy
import importlib
import importlib.util
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from workbench import audio_timeline, framework_intake, master_alignment, master_workspace, material_plan, production, service


def _module():
    assert importlib.util.find_spec('workbench.alignment_review') is not None, '集中异常审核模块尚未实现'
    return importlib.import_module('workbench.alignment_review')


@pytest.fixture
def context(tmp_path, monkeypatch):
    identifier, product = '12345678-1234-1234-1234-123456789abc', 'review-test'
    monkeypatch.setattr(service, 'settings', lambda: {'data': tmp_path})
    rows = [{'start': i * 3.0, 'end': i * 3.0 + 2,
             'script_zh': 'GLIT 优惠50元，买2瓶。', 'script_th': 'GLIT ส่วนลด 50 บาท ซื้อ 2 ขวด',
             'edit_notes': '说话人：女声', 'script_original': '原文', 'role': '功能',
             'material_description': '产品展示'} for i in range(5)]
    state = {'id': identifier, 'product_id': product, 'name': 'test', 'document': {'segments': rows},
             'stage': 'audio_ready', 'voices': {'女声': 'test'}}
    production.write(state)
    root = production.folder(identifier)
    plan_slots = []
    for i in range(5):
        plan_slots.append({'id': f'S{i+1:03}', 'speaker': '女声', 'status': 'green',
            'review_status': 'pending', 'original_audio_duration': 3.0, 'preview_duration': 2.0,
            'voice_speed': 1.2, 'picture_speed': 1.0, 'gap_seconds': 0.0, 'speech_overrun_seconds': 0.0,
            'speech_source_start': i*3, 'speech_source_end': i*3+2, 'source_start': i*3, 'source_end': i*3+2,
            'removed_seconds': .1})
    plan_slots[1].update(status='yellow', voice_speed=1.4)
    plan_slots[2].update(status='red', voice_speed=1.5, picture_speed=.8, gap_seconds=.5, speech_overrun_seconds=.5)
    plan_slots[3].update(status='pending', voice_speed=1)
    plan_slots[4].update(review_status='confirmed')
    value = {'version': master_alignment.VERSION, 'production_id': identifier, 'product_id': product,
        'plan_id': 'a'*64, 'document_digest': material_plan.fingerprint(state['document']),
        'source_signature': 'b'*64, 'reference': {'intake_id': 'ref', 'sha256': 'd'*64, 'duration': 15},
        'slots': plan_slots}
    monkeypatch.setattr(audio_timeline, 'load', lambda *args: (None, None, None, 'b'*64))
    monkeypatch.setattr(master_workspace, 'reference', lambda source: value['reference'] | {'available': True})
    service.atomic_json(root / master_alignment.PLAN_NAME, value)
    return {'id': identifier, 'product': product, 'root': root, 'plan': value, 'state': state}


def _body(env, **changes):
    return {'plan_id': env['plan']['plan_id'], 'document_digest': env['plan']['document_digest'],
            'revision': 0, 'zh': 'GLIT 优惠50元，买2瓶。', 'th': 'GLIT ส่วนลด 50 บาท ซื้อ 2 ขวด',
            'notes': '保留品牌和优惠；待试听', **changes}


def test_grouped_report_has_real_slot_data_and_performs_no_writes(context):
    module = _module(); env = context
    before = {p.name: p.read_bytes() for p in env['root'].glob('*') if p.is_file()}
    result = module.get(env['id'], env['product'])
    assert result['counts'] == {'ready': 1, 'speed_review': 1, 'too_long': 1, 'pending': 1, 'confirmed': 1}
    row = result['groups']['too_long'][0]
    assert row['id'] == 'S003' and row['zh'] == env['state']['document']['segments'][2]['script_zh']
    assert row['th'] == env['state']['document']['segments'][2]['script_th']
    assert row['reference_start'] == 6 and row['reference_end'] == 8
    assert row['gap_seconds'] == .5 and row['voice_speed'] == 1.5 and row['picture_speed'] == .8
    assert {p.name: p.read_bytes() for p in env['root'].glob('*') if p.is_file()} == before


def test_save_candidate_is_separate_pending_text_and_preserves_source(context):
    module = _module(); env = context
    before_state = (env['root'] / 'state.json').read_bytes()
    before_plan = (env['root'] / master_alignment.PLAN_NAME).read_bytes()
    result = module.save_candidate(env['id'], env['product'], 'S003', _body(env), 'editor')
    candidate = result['candidate']
    assert candidate['status'] == 'pending' and candidate['requires_human_review']
    assert candidate['applied'] is False and candidate['audio_generated'] is False
    assert candidate['source_zh'] == env['state']['document']['segments'][2]['script_zh']
    assert candidate['source_th'] == env['state']['document']['segments'][2]['script_th']
    assert candidate['revision'] == 1 and not candidate['blocking_issues']
    assert (env['root'] / 'state.json').read_bytes() == before_state
    assert (env['root'] / master_alignment.PLAN_NAME).read_bytes() == before_plan
    stored = module.get(env['id'], env['product'])['slots'][2]['candidate']
    assert stored['candidate_id'] == candidate['candidate_id'] and not stored['stale']


@pytest.mark.parametrize('changes,kind', [({'zh': '优惠50元，买2瓶。', 'th': 'ส่วนลด 50 บาท ซื้อ 2 ขวด'}, 'protected_name_missing'),
    ({'zh': 'GLIT 买2瓶。', 'th': 'GLIT ซื้อ 2 ขวด'}, 'protected_number_missing'),
    ({'zh': 'GLIT 50元，2瓶。', 'th': 'GLIT 50 บาท 2 ขวด'}, 'offer_marker_missing')])
def test_core_brand_number_offer_loss_is_visible_and_cannot_be_accepted(context, changes, kind):
    module = _module(); env = context
    candidate = module.save_candidate(env['id'], env['product'], 'S003', _body(env, **changes), 'editor')['candidate']
    assert kind in {issue['code'] for issue in candidate['blocking_issues']}
    body = {'plan_id': env['plan']['plan_id'], 'document_digest': env['plan']['document_digest'],
            'candidate_id': candidate['candidate_id'], 'revision': 1, 'decision': 'accept',
            'comment': '已经看过', 'acknowledged_warnings': [issue['id'] for issue in candidate['blocking_issues']]}
    with pytest.raises(service.DomainError, match='品牌|数字|优惠'):
        module.record_review(env['id'], env['product'], 'S003', body, 'editor')
    assert module.get(env['id'], env['product'])['slots'][2]['candidate']['status'] == 'pending'


def test_accept_is_only_text_review_not_audio_or_formal_adoption(context):
    module = _module(); env = context
    before = (env['root'] / 'state.json').read_bytes()
    candidate = module.save_candidate(env['id'], env['product'], 'S003', _body(env), 'editor')['candidate']
    result = module.record_review(env['id'], env['product'], 'S003', {
        'plan_id': env['plan']['plan_id'], 'document_digest': env['plan']['document_digest'],
        'candidate_id': candidate['candidate_id'], 'revision': 1, 'decision': 'accept', 'comment': '含义一致'}, 'editor')
    assert result['candidate']['status'] == 'accepted'
    assert result['candidate']['requires_audio_review'] and not result['candidate']['applied']
    assert result['candidate']['review_history'][-1]['comment'] == '含义一致'
    assert (env['root'] / 'state.json').read_bytes() == before


def test_reject_keeps_candidate_history_and_new_version_does_not_replace_source(context):
    module = _module(); env = context
    candidate = module.save_candidate(env['id'], env['product'], 'S003', _body(env), 'editor')['candidate']
    module.record_review(env['id'], env['product'], 'S003', {
        'plan_id': env['plan']['plan_id'], 'document_digest': env['plan']['document_digest'],
        'candidate_id': candidate['candidate_id'], 'revision': 1, 'decision': 'reject', 'comment': '仍然太长'}, 'editor')
    newer = module.save_candidate(env['id'], env['product'], 'S003', _body(env, revision=2, notes='第二个候选'), 'editor')['candidate']
    assert newer['candidate_id'] != candidate['candidate_id'] and newer['revision'] == 3
    assert newer['status'] == 'pending'
    assert module.get(env['id'], env['product'])['slots'][2]['candidate_count'] == 2


def test_stale_plan_doc_candidate_revision_and_wrong_product_are_rejected(context):
    module = _module(); env = context
    with pytest.raises(service.DomainError): module.save_candidate(env['id'], 'wrong', 'S003', _body(env), 'editor')
    with pytest.raises(service.DomainError): module.save_candidate(env['id'], env['product'], 'S999', _body(env), 'editor')
    with pytest.raises(service.DomainError, match='方案'):
        module.save_candidate(env['id'], env['product'], 'S003', _body(env, plan_id='c'*64), 'editor')
    with pytest.raises(service.DomainError, match='文案'):
        module.save_candidate(env['id'], env['product'], 'S003', _body(env, document_digest='c'*64), 'editor')
    module.save_candidate(env['id'], env['product'], 'S003', _body(env), 'editor')
    with pytest.raises(service.DomainError, match='版本'):
        module.save_candidate(env['id'], env['product'], 'S003', _body(env), 'editor')
    changed = copy.deepcopy(env['plan']); changed['plan_id'] = 'c'*64
    changed['slots'][2]['voice_speed'] = 1.4
    service.atomic_json(env['root'] / master_alignment.PLAN_NAME, changed)
    assert module.get(env['id'], env['product'])['slots'][2]['candidate']['stale']


def test_thai_numeric_digits_are_equivalent_but_missing_language_is_rejected(context):
    module = _module(); env = context
    candidate = module.save_candidate(env['id'], env['product'], 'S003',
        _body(env, th='GLIT ส่วนลด ๕๐ บาท ซื้อ ๒ ขวด'), 'editor')['candidate']
    assert not candidate['blocking_issues']
    with pytest.raises(service.DomainError, match='泰文'):
        module.save_candidate(env['id'], env['product'], 'S003', _body(env, revision=1, th='GLIT only'), 'editor')


def test_report_marks_actual_changed_document_stale_and_blocks_saving(context):
    module = _module(); env = context
    current = production.read(env['id'], env['product'])
    current['document']['segments'][2]['script_zh'] = '新的中文'
    production.write(current)
    result = module.get(env['id'], env['product'])
    assert result['stale'] and not result['can_review']
    with pytest.raises(service.DomainError, match='文案'):
        module.save_candidate(env['id'], env['product'], 'S003', _body(env), 'editor')


def test_gap_before_speed_limits_is_speed_review_not_forced_text_shortening(context):
    module = _module(); env = context
    value = copy.deepcopy(env['plan'])
    value['slots'][2].update(voice_speed=1.0, picture_speed=1.0)
    service.atomic_json(env['root'] / master_alignment.PLAN_NAME, value)
    assert module.get(env['id'], env['product'])['slots'][2]['category'] == 'speed_review'


def test_same_numbers_under_changed_offer_conditions_are_blocked(context):
    module = _module(); env = context
    candidate = module.save_candidate(env['id'], env['product'], 'S003',
        _body(env, zh='GLIT 优惠2元，买50瓶。', th='GLIT ส่วนลด 2 บาท ซื้อ 50 ขวด'), 'editor')['candidate']
    assert 'offer_value_changed' in {issue['code'] for issue in candidate['blocking_issues']}


def test_missing_plan_reports_all_pending_without_writing(context):
    module = _module(); env = context
    (env['root'] / master_alignment.PLAN_NAME).unlink()
    before = sorted(path.name for path in env['root'].iterdir())
    result = module.get(env['id'], env['product'])
    assert result['counts']['pending'] == 5 and not result['can_review']
    assert result['plan_id'] is None
    assert sorted(path.name for path in env['root'].iterdir()) == before


def test_stale_candidate_cannot_be_accepted_under_new_plan(context):
    module = _module(); env = context
    candidate = module.save_candidate(env['id'], env['product'], 'S003', _body(env), 'editor')['candidate']
    value = copy.deepcopy(env['plan']); value['plan_id'] = 'c'*64
    value['slots'][2]['voice_speed'] = 1.4
    service.atomic_json(env['root'] / master_alignment.PLAN_NAME, value)
    with pytest.raises(service.DomainError, match='依据'):
        module.record_review(env['id'], env['product'], 'S003', {
            'plan_id': value['plan_id'], 'document_digest': value['document_digest'],
            'candidate_id': candidate['candidate_id'], 'revision': 1, 'decision': 'accept'}, 'editor')


@pytest.mark.parametrize('changed', ['audio', 'reference'])
def test_changed_audio_or_reference_blocks_candidate_save_and_review(context, monkeypatch, changed):
    module = _module(); env = context
    candidate = module.save_candidate(env['id'], env['product'], 'S003', _body(env), 'editor')['candidate']
    if changed == 'audio':
        monkeypatch.setattr(audio_timeline, 'load', lambda *args: (None, None, None, 'e'*64))
    else:
        monkeypatch.setattr(master_workspace, 'reference', lambda source:
            env['plan']['reference'] | {'available': True, 'intake_id': 'different-reference'})
    result = module.get(env['id'], env['product'])
    assert result['stale'] and not result['can_review']
    assert result['slots'][2]['candidate']['stale']
    with pytest.raises(service.DomainError, match='口播|原片'):
        module.save_candidate(env['id'], env['product'], 'S003', _body(env, revision=1), 'editor')
    with pytest.raises(service.DomainError, match='口播|原片'):
        module.record_review(env['id'], env['product'], 'S003', {
            'plan_id': env['plan']['plan_id'], 'document_digest': env['plan']['document_digest'],
            'candidate_id': candidate['candidate_id'], 'revision': 1, 'decision': 'accept'}, 'editor')


@pytest.mark.parametrize('original,candidate', [
    ('GLIT 19元100ml，买2瓶。', 'GLIT 100元19ml，买2瓶。'),
    ('GLIT ราคา 19 บาท 100 มล. ซื้อ 2 ขวด', 'GLIT ราคา 100 บาท 19 มล. ซื้อ 2 ขวด'),
])
def test_same_numbers_with_swapped_price_and_volume_are_blocked(original, candidate):
    issues = _module()._protected_changes(original, '', candidate, '')
    assert 'number_unit_changed' in {issue['code'] for issue in issues}


def test_numeric_unit_aliases_and_thai_digits_are_allowed():
    issues = _module()._protected_changes('容量100毫升，售价19元。', 'ขนาด ๑๐๐ มิลลิลิตร ราคา ๑๙ บาท',
        '售价19元，容量100ml。', 'ขนาด 100 มล. ราคา 19 บาท')
    assert not issues


@pytest.mark.parametrize('rule,zh,th', [
    ({'kind': 'brand', 'source': '玉美露', 'replacement': 'ยูเมลักซ์'}, '玉美露优惠50元，买2瓶。', 'ยูเมลักซ์ ส่วนลด 50 บาท ซื้อ 2 ขวด'),
    ({'source': '玉美露眼膜', 'replacement': '玉美露胶原蛋白冻干眼膜'}, '玉美露胶原蛋白冻干眼膜优惠50元，买2瓶。', 'ส่วนลด 50 บาท ซื้อ 2 ขวด'),
])
def test_product_terms_protect_chinese_thai_names_and_known_phrases(context, rule, zh, th):
    module = _module(); env = context
    current = production.read(env['id'], env['product'])
    current['document']['segments'][2].update(script_zh=zh, script_th=th)
    production.write(current)
    env['plan']['document_digest'] = material_plan.fingerprint(current['document'])
    service.atomic_json(env['root'] / master_alignment.PLAN_NAME, env['plan'])
    service.atomic_json(service.settings()['data'] / 'language-rules' / (env['product'] + '.json'), {'revision': 1, 'rules': [rule]})
    result = module.save_candidate(env['id'], env['product'], 'S003', _body(env,
        zh='优惠50元，买2瓶。', th='ส่วนลด 50 บาท ซื้อ 2 ขวด'), 'editor')['candidate']
    assert 'product_term_missing' in {issue['code'] for issue in result['blocking_issues']}
    with pytest.raises(service.DomainError, match='品牌|数字|优惠|产品'):
        module.record_review(env['id'], env['product'], 'S003', {'plan_id': env['plan']['plan_id'],
            'document_digest': env['plan']['document_digest'], 'candidate_id': result['candidate_id'],
            'revision': 1, 'decision': 'accept'}, 'editor')


def test_reviewing_another_slot_preserves_unchanged_candidate_but_cas_still_applies(context):
    module = _module(); env = context
    candidate = module.save_candidate(env['id'], env['product'], 'S003', _body(env), 'editor')['candidate']
    changed = copy.deepcopy(env['plan']); changed['plan_id'] = 'c'*64
    changed['slots'][0].update(review_status='confirmed', auditioned=True, confirmed_at=123.0)
    service.atomic_json(env['root'] / master_alignment.PLAN_NAME, changed)
    assert not module.get(env['id'], env['product'])['slots'][2]['candidate']['stale']
    body = {'plan_id': env['plan']['plan_id'], 'document_digest': env['plan']['document_digest'],
            'candidate_id': candidate['candidate_id'], 'revision': 1, 'decision': 'accept'}
    with pytest.raises(service.DomainError, match='方案'):
        module.record_review(env['id'], env['product'], 'S003', body, 'editor')
    body['plan_id'] = changed['plan_id']
    assert module.record_review(env['id'], env['product'], 'S003', body, 'editor')['candidate']['status'] == 'accepted'


def _quantity_context(env):
    source = production.read(env['id'], env['product'])
    source['document']['segments'][2].update(
        script_zh='现在下单一件发40贴，你看看这个价格。',
        script_th='ตอนนี้สั่งหนึ่งชิ้น แถมให้ 40 แผ่น ลองดูสิว่าราคาเท่าไหร่')
    production.write(source)
    env['plan']['document_digest'] = material_plan.fingerprint(source['document'])
    service.atomic_json(env['root'] / master_alignment.PLAN_NAME, env['plan'])
    return source['document']['segments'][2]


def _clarify_body(env, source, **changes):
    module = _module()
    return {'plan_id': env['plan']['plan_id'], 'document_digest': env['plan']['document_digest'],
            'source_line_digest': module._digest(module._source_line(source)),
            'kind': 'quantity_is_total_not_gift', 'quantity': 40,
            'confirmation': '是，购买1件共40片，没有额外赠送', **changes}


def _record_clarification(module, *args):
    assert hasattr(module, 'record_clarification'), '本句事实澄清审计接口尚未实现'
    return module.record_clarification(*args)


def test_confirmed_quantity_clarification_corrects_only_gift_baseline_without_adopting(context):
    module = _module(); env = context; source = _quantity_context(env)
    before = (env['root'] / 'state.json').read_bytes()
    candidate_body = _body(env, zh=source['script_zh'], th='สั่งหนึ่งชิ้น รับ 40 แผ่น ดูราคานี้สิ')
    # An arbitrary client request field cannot relax the safeguards.
    candidate_body['clarification'] = _clarify_body(env, source)
    original = module.save_candidate(env['id'], env['product'], 'S003', candidate_body, 'editor')['candidate']
    assert any(issue['value'].startswith('gift') for issue in original['blocking_issues'])
    clarified = _record_clarification(module, env['id'], env['product'], 'S003', _clarify_body(env, source), 'local-agent')
    assert clarified['clarification']['confirmation'] == '是，购买1件共40片，没有额外赠送'
    assert clarified['clarification']['source_line_digest'] == original['source_line_digest']
    assert module.get(env['id'], env['product'])['slots'][2]['candidate']['status'] == 'pending'
    revised = module.save_candidate(env['id'], env['product'], 'S003', candidate_body | {'revision': 1}, 'editor')['candidate']
    assert not revised['blocking_issues']
    assert revised['clarifications'][0]['kind'] == 'quantity_is_total_not_gift'
    assert '购买1件共40片' in revised['notes']
    assert not revised['applied'] and not revised['audio_generated'] and revised['status'] == 'pending'
    assert (env['root'] / 'state.json').read_bytes() == before


@pytest.mark.parametrize('slot,changes', [('S999', {}), ('S003', {'source_line_digest': '0'*64}),
    ('S003', {'quantity': 50}), ('S003', {'kind': 'skip_offer_checks'}),
    ('S003', {'confirmation': '不用校验赠送'})])
def test_quantity_clarification_rejects_unknown_slot_source_and_unbounded_override(context, slot, changes):
    module = _module(); env = context; source = _quantity_context(env)
    with pytest.raises(service.DomainError):
        _record_clarification(module, env['id'], env['product'], slot, _clarify_body(env, source, **changes), 'local-agent')
    assert not (env['root'] / module.STORE_NAME).exists()


def test_clarification_is_bound_to_line_and_other_promos_numbers_still_block(context):
    module = _module(); env = context; source = _quantity_context(env)
    source.update(script_zh=source['script_zh'] + 'GLIT优惠50元。',
                  script_th=source['script_th'] + ' GLIT ส่วนลด 50 บาท')
    current = production.read(env['id'], env['product']); current['document']['segments'][2] = source
    production.write(current); env['plan']['document_digest'] = material_plan.fingerprint(current['document'])
    service.atomic_json(env['root'] / master_alignment.PLAN_NAME, env['plan'])
    _record_clarification(module, env['id'], env['product'], 'S003', _clarify_body(env, source), 'local-agent')
    candidate = module.save_candidate(env['id'], env['product'], 'S003', _body(env,
        zh=source['script_zh'], th='สั่งหนึ่งชิ้น รับ 40 แผ่น ดูราคานี้สิ'), 'editor')['candidate']
    assert {'protected_name_missing', 'protected_number_missing', 'offer_marker_missing'} <= {i['code'] for i in candidate['blocking_issues']}
    # Changing the exact original invalidates the fact even after a new valid plan.
    current['document']['segments'][2]['script_zh'] += '今日限定。'
    production.write(current); env['plan']['document_digest'] = material_plan.fingerprint(current['document'])
    service.atomic_json(env['root'] / master_alignment.PLAN_NAME, env['plan'])
    newer = module.save_candidate(env['id'], env['product'], 'S003', _body(env, revision=1,
        zh=current['document']['segments'][2]['script_zh'], th='สั่งหนึ่งชิ้น รับ 40 แผ่น ดูราคานี้สิ GLIT ส่วนลด 50 บาท'), 'editor')['candidate']
    assert any(i['value'].startswith('gift') for i in newer['blocking_issues'])
    assert not newer['clarifications']


def test_clarified_total_cannot_still_be_described_as_free_gift(context):
    module = _module(); env = context; source = _quantity_context(env)
    _record_clarification(module, env['id'], env['product'], 'S003', _clarify_body(env, source), 'local-agent')
    candidate = module.save_candidate(env['id'], env['product'], 'S003', _body(env,
        zh=source['script_zh'], th=source['script_th']), 'editor')['candidate']
    assert 'clarified_fact_conflict' in {i['code'] for i in candidate['blocking_issues']}


def test_video_probe_retries_timeout_once_and_keeps_ten_second_limit(monkeypatch):
    master_workspace._video_duration.cache_clear(); calls = []
    def run(*args, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1: raise subprocess.TimeoutExpired('probe', 10)
        return SimpleNamespace(returncode=0, stdout=b'{"streams":[{"duration":"192.133"}]}')
    monkeypatch.setattr(master_workspace.subprocess, 'run', run)
    assert master_workspace._video_duration('test-reference', 1, 1, 1) == 192.133
    assert len(calls) == 2 and all(call['timeout'] == 10 for call in calls)
    master_workspace._video_duration.cache_clear()


def test_two_probe_timeouts_leave_reference_unavailable_without_faking_duration(tmp_path, monkeypatch):
    master_workspace._video_duration.cache_clear(); calls = []
    source = tmp_path / 'source.video'; source.write_bytes(b'reference')
    monkeypatch.setattr(production, 'reference_intake_id', lambda state: 'a'*32)
    monkeypatch.setattr(framework_intake, 'folder', lambda key: tmp_path)
    monkeypatch.setattr(framework_intake, 'read', lambda *args: {'duration': 192.145, 'sha256': 'b'*64})
    def run(*args, **kwargs):
        calls.append(kwargs); raise subprocess.TimeoutExpired('probe', 10)
    monkeypatch.setattr(master_workspace.subprocess, 'run', run)
    result = master_workspace.reference({'product_id': 'test'})
    assert len(calls) == 2
    assert not result['available'] and result['duration'] is None
    assert result['url'] is None
    master_workspace._video_duration.cache_clear()


@pytest.mark.parametrize('failure', ['permission', 'returncode', 'invalid_result'])
def test_video_probe_does_not_retry_non_timeout_errors(monkeypatch, failure):
    master_workspace._video_duration.cache_clear(); calls = []
    def run(*args, **kwargs):
        calls.append(kwargs)
        if failure == 'permission': raise PermissionError('test denied')
        return SimpleNamespace(returncode=1 if failure == 'returncode' else 0, stdout=b'{"streams":[{"duration":"-1"}]}')
    monkeypatch.setattr(master_workspace.subprocess, 'run', run)
    with pytest.raises((PermissionError, ValueError)):
        master_workspace._video_duration('test-reference', 1, 1, 1)
    assert len(calls) == 1
    master_workspace._video_duration.cache_clear()


def test_temporary_reference_unavailability_preserves_candidate_and_recovers_on_refresh(context, monkeypatch):
    module = _module(); env = context
    candidate = module.save_candidate(env['id'], env['product'], 'S003', _body(env), 'editor')['candidate']
    before = {path.name: path.read_bytes() for path in env['root'].iterdir() if path.is_file()}
    with monkeypatch.context() as patch:
        patch.setattr(master_workspace, 'reference', lambda state: {'available': False, 'intake_id': None,
            'duration': None, 'sha256': None, 'message': '原视频画面轨时长尚未核验，暂不计算可用画面覆盖。'})
        result = module.get(env['id'], env['product'])
        assert not result['can_review'] and not result['stale']
        assert result['temporarily_unavailable'] and '刷新' in result['message'] and '重新生成' not in result['message']
        assert result['slots'][2]['candidate']['candidate_id'] == candidate['candidate_id']
        assert not result['slots'][2]['candidate']['stale']
        with pytest.raises(service.DomainError, match='刷新'):
            module.save_candidate(env['id'], env['product'], 'S003', _body(env, revision=1), 'editor')
    refreshed = module.get(env['id'], env['product'])
    assert refreshed['can_review'] and not refreshed['stale'] and not refreshed['temporarily_unavailable']
    assert refreshed['slots'][2]['candidate']['candidate_id'] == candidate['candidate_id']
    assert {path.name: path.read_bytes() for path in env['root'].iterdir() if path.is_file()} == before
