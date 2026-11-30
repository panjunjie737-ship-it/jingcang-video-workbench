"""Read-only alignment triage and separately stored, human-reviewed text candidates.

No function here calls a model/TTS provider, changes production text, or adopts
audio. Accepting a candidate records text review only, never audio approval.
"""
import copy
import hashlib
import json
import re
import time
import unicodedata
import uuid

from . import audio_timeline, master_alignment, master_workspace, material_plan, production, service

STORE_NAME = 'alignment-review.json'
MAX_BYTES = 2_097_152
CATEGORIES = ('ready', 'speed_review', 'too_long', 'pending', 'confirmed')
NUMBER = r'\d+(?:[.,]\d+)?'
OFFER_MARKERS = {
    'discount': r'优惠|立减|直降|折扣|ส่วนลด|ลดราคา|ลด',
    'purchase': r'购买|买|ซื้อ',
    'gift': r'赠送|免费|买一送一|แถม|ฟรี',
    'delivery': r'包邮|免运费|ส่งฟรี',
    'cheaper': r'更便宜|更划算|ถูกกว่าเดิม',
}
UNIT_ALIASES = {
    'ml': ('มิลลิลิตร', '毫升', 'มล.', 'มล', 'ml'),
    'litre': ('ลิตร', '升', 'liters', 'liter', 'litres', 'litre', 'l'),
    'gram': ('กรัม', '公克', '克', 'g'),
    'kg': ('กิโลกรัม', '公斤', '千克', 'กก.', 'กก', 'kg'),
    'cny': ('人民币', '元', '块'), 'thb': ('บาท', '泰铢', 'thb'),
    'percent': ('เปอร์เซ็นต์', '%'), 'discount_tenths': ('折',),
    'bottle': ('ขวด', '瓶'), 'piece': ('ชิ้น', '件'), 'sheet': ('แผ่น', '贴', '片'), 'box': ('กล่อง', '盒'),
    'bag': ('ซอง', '袋'), 'day': ('วัน', '天'), 'hour': ('ชั่วโมง', '小时'),
    'minute': ('นาที', '分钟'), 'second': ('วินาที', '秒'),
}
SLOT_BINDING_KEYS = ('id', 'speaker', 'language', 'source_start', 'source_end',
    'speech_source_start', 'speech_source_end', 'preview_id', 'preview_sha256', 'preview_samples',
    'voice_speed', 'picture_speed', 'audio_offset_seconds', 'candidate_ids', 'removed_seconds')


def _digest(value):
    return hashlib.sha256(service.json_text(value).encode('utf-8')).hexdigest()


def _path(identifier, name=STORE_NAME):
    root = production.folder(identifier)
    return service.safe_path(root / name, [root])


def _read(path):
    try:
        if path.stat().st_size > MAX_BYTES: raise ValueError('size')
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError, TypeError) as error:
        raise service.DomainError('对齐审核记录缺失或损坏，已有内容未修改。', 409) from error


def _store(identifier, product_id):
    path = _path(identifier)
    if not path.is_file():
        return {'schema': 1, 'production_id': identifier, 'product_id': product_id, 'candidates': []}
    value = _read(path)
    if (not isinstance(value, dict) or value.get('schema') != 1
            or value.get('production_id') != identifier or value.get('product_id') != product_id
            or not isinstance(value.get('candidates'), list) or not isinstance(value.get('clarifications', []), list)):
        raise service.DomainError('对齐审核记录不属于当前产品或格式无效。', 409)
    return value


def _context(identifier, product_id):
    state = production.read(identifier, product_id)
    document_digest = material_plan.fingerprint(state['document'])
    path = _path(identifier, master_alignment.PLAN_NAME)
    plan = _read(path) if path.is_file() else None
    if plan and (not isinstance(plan, dict) or plan.get('production_id') != identifier
                 or plan.get('product_id') != product_id):
        raise service.DomainError('对齐方案不属于当前产品。', 409)
    if plan and plan.get('version') != master_alignment.VERSION: plan = None
    reasons = []; unavailable_reason = None
    if plan:
        if plan.get('document_digest') != document_digest: reasons.append('源文案已变化')
        try:
            signature = audio_timeline.load(identifier, product_id)[3]
        except (service.DomainError, OSError, ValueError):
            signature = None
        if not signature or plan.get('source_signature') != signature: reasons.append('口播已变化或不可用')
        reference = master_workspace.reference(state)
        if not reference.get('available'):
            unavailable_reason = '原片暂时无法读取或完成时长核验；现有方案和候选已保留，请刷新重试'
        elif plan.get('reference') != master_workspace.reference_binding(reference):
            reasons.append('原片绑定已变化')
    return state, plan, document_digest, bool(reasons), reasons, unavailable_reason


def _source_line(row):
    return {key: row.get(key) for key in ('script_zh', 'script_th', 'start', 'end', 'edit_notes')}


def _latest(store, slot_id):
    return next((row for row in reversed(store['candidates']) if row.get('slot_id') == slot_id), None)


def _category(row):
    if not row or row.get('status') == 'pending': return 'pending'
    if row.get('status') == 'red' or max(row.get('gap_seconds', 0), row.get('speech_overrun_seconds', 0)) > 1 / 32000:
        limits_reached = row.get('voice_speed', 1) >= 1.5 - 1e-6 and row.get('picture_speed', 1) <= .8 + 1e-6
        return 'too_long' if limits_reached else 'speed_review'
    if row.get('review_status') == 'confirmed': return 'confirmed'
    if row.get('status') == 'yellow' or row.get('voice_speed', 1) > 1.25 or row.get('picture_speed', 1) < .999999:
        return 'speed_review'
    return 'ready'


def _slot_binding(plan, slot_id):
    row = next((row for row in (plan or {}).get('slots', []) if row['id'] == slot_id), {})
    return _digest({key: row.get(key) for key in SLOT_BINDING_KEYS})


def _candidate_view(candidate, plan, document_digest, source, context_stale=False):
    value = copy.deepcopy(candidate)
    value['stale'] = (context_stale or not plan
                      or candidate.get('slot_binding') != _slot_binding(plan, candidate['slot_id'])
                      or candidate.get('source_signature') != (plan or {}).get('source_signature')
                      or candidate.get('reference') != (plan or {}).get('reference')
                      or candidate.get('document_digest') != document_digest
                      or candidate.get('source_line_digest') != _digest(_source_line(source)))
    return value


def get(identifier, product_id):
    with production.LOCK:
        state, plan, document_digest, stale, reasons, unavailable_reason = _context(identifier, product_id)
        store = _store(identifier, product_id)
        mapped = {row['id']: row for row in (plan or {}).get('slots', [])}
        groups = {name: [] for name in CATEGORIES}
        slots = []
        for index, source in enumerate(state['document']['segments'], 1):
            slot_id = f'S{index:03d}'; row = mapped.get(slot_id)
            category = _category(row)
            item = {'id': slot_id, 'category': category,
                    'speaker': (row or {}).get('speaker') or next(iter(production.speaker_map({'segments': [source]}))),
                    'zh': source['script_zh'], 'th': source['script_th'],
                    'reference_start': source.get('start'), 'reference_end': source.get('end'),
                    'original_audio_duration': (row or {}).get('original_audio_duration'),
                    'preview_duration': (row or {}).get('preview_duration'),
                    'voice_speed': (row or {}).get('voice_speed', 1), 'picture_speed': (row or {}).get('picture_speed', 1),
                    'gap_seconds': (row or {}).get('gap_seconds', 0),
                    'speech_overrun_seconds': (row or {}).get('speech_overrun_seconds', 0),
                    'removed_seconds': (row or {}).get('removed_seconds', 0),
                    'review_status': (row or {}).get('review_status', 'pending'),
                    'candidate': None, 'candidate_count': sum(c.get('slot_id') == slot_id for c in store['candidates'])}
            latest = _latest(store, slot_id)
            item['clarifications'] = _line_clarifications(store, slot_id, source)
            if latest:
                item['candidate'] = _candidate_view(latest, plan, document_digest, source, stale)
                if not item['candidate']['stale']:
                    item['candidate'].update(clarifications=item['clarifications'],
                        notes=_clarification_notes(latest.get('notes', ''), item['clarifications']),
                        blocking_issues=_guarded_changes(source, latest['zh'], latest['th'], product_id, item['clarifications']))
            slots.append(item); groups[category].append(item)
        return {'production_id': identifier, 'product_id': product_id,
                'plan_id': (plan or {}).get('plan_id'), 'document_digest': document_digest,
                'source_signature': (plan or {}).get('source_signature'), 'stale': stale, 'stale_reasons': reasons,
                'temporarily_unavailable': bool(unavailable_reason),
                'can_review': bool(plan) and not stale and not unavailable_reason, 'groups': groups,
                'counts': {key: len(rows) for key, rows in groups.items()}, 'slots': slots,
                'message': '；'.join(reasons) + '，请重新生成预对齐方案。' if stale else
                           unavailable_reason + '。' if unavailable_reason else
                           '请先生成预对齐方案。' if not plan else '候选仅供文本审核；不修改正式文案、不生成配音、不代表音画验收通过。'}


def _text(value, label, maximum, allow_empty=False):
    if not isinstance(value, str) or len(value) > maximum or (not allow_empty and not value.strip()):
        raise service.DomainError(label + '为空或超过长度限制。', 422)
    return value.strip()


def _normal(value):
    return unicodedata.normalize('NFKC', value).translate(str.maketrans('๐๑๒๓๔๕๖๗๘๙', '0123456789')).casefold()


def _product_terms(product_id):
    if product_id is None: return []
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,160}', product_id):
        raise service.DomainError('产品编号无效。', 422)
    path = service.settings()['data'] / 'language-rules' / (product_id + '.json')
    value = _read(path) if path.is_file() else {'rules': []}
    if not isinstance(value, dict) or not isinstance(value.get('rules', []), list):
        raise service.DomainError('产品用词规则格式无效，审核未保存。', 409)
    # Older rule files have no kind. Preserve any already used, user-confirmed
    # product phrase without guessing whether it is a brand or a full sentence.
    return sorted({_normal(rule[key]).strip() for rule in value.get('rules', []) if isinstance(rule, dict)
                   for key in ('source', 'replacement') if isinstance(rule.get(key), str) and rule[key].strip()})


def _number_units(value):
    aliases = {alias: unit for unit, group in UNIT_ALIASES.items() for alias in group}
    pattern = '(' + NUMBER + r')\s*(' + '|'.join(re.escape(alias) for alias in sorted(aliases, key=len, reverse=True)) + ')'
    return {(amount, aliases[alias]) for amount, alias in re.findall(pattern, value)}


def _protected_changes(source_zh, source_th, zh, th, product_id=None):
    """Literal safeguards; they cannot certify semantic equivalence or Thai fluency."""
    issues = []
    terms = _product_terms(product_id)
    latin_units = {alias for group in UNIT_ALIASES.values() for alias in group if re.fullmatch('[a-z]+', alias)}
    for language, original, candidate in (('zh', source_zh, zh), ('th', source_th, th)):
        old, new = _normal(original), _normal(candidate)
        checks = [('protected_name_missing', '品牌或拉丁名称',
                   set(re.findall(r'[a-z][a-z0-9_-]{1,}', old)) - set(re.findall(r'[a-z][a-z0-9_-]{1,}', new)) - latin_units),
                  ('protected_number_missing', '数字', set(re.findall(NUMBER, old)) - set(re.findall(NUMBER, new)))]
        for code, label, missing in checks:
            for token in sorted(missing):
                issues.append({'code': code, 'language': language, 'value': token,
                               'message': label + '必须保留：' + token})
        for token in terms:
            if token in old and token not in new:
                issues.append({'code': 'product_term_missing', 'language': language, 'value': token,
                               'message': '已确认产品用词必须保留：' + token})
        for amount, unit in sorted(_number_units(old) - _number_units(new)):
            issues.append({'code': 'number_unit_changed', 'language': language, 'value': amount + ':' + unit,
                           'message': '数字与价格、容量或数量单位的对应关系必须保留：' + amount + ' ' + unit})
        for meaning, pattern in OFFER_MARKERS.items():
            if re.search(pattern, old) and not re.search(pattern, new):
                issues.append({'code': 'offer_marker_missing', 'language': language, 'value': meaning,
                               'message': '优惠或购买条件必须保留：' + meaning})
            old_amounts = set(re.findall('(?:' + pattern + r')[^\d，。；！？]{0,12}(' + NUMBER + ')', old))
            new_amounts = set(re.findall('(?:' + pattern + r')[^\d，。；！？]{0,12}(' + NUMBER + ')', new))
            for amount in sorted(old_amounts - new_amounts):
                issues.append({'code': 'offer_value_changed', 'language': language, 'value': meaning + ':' + amount,
                               'message': '优惠数字与原条件的对应关系必须保留：' + meaning + ' ' + amount})
    return [item | {'id': _digest(item)[:24]} for item in issues]


def _target(identifier, product_id, slot_id, body):
    if not isinstance(body, dict): raise service.DomainError('候选请求无效。', 422)
    state, plan, document_digest, stale, reasons, unavailable_reason = _context(identifier, product_id)
    if not plan or body.get('plan_id') != plan['plan_id']:
        raise service.DomainError('对齐方案已变化，请刷新后再保存或审核候选。', 409)
    if stale:
        raise service.DomainError('；'.join(reasons) + '，请重新生成预对齐方案后再保存或审核候选。', 409)
    if unavailable_reason:
        raise service.DomainError(unavailable_reason + '。', 409)
    if body.get('document_digest') != document_digest:
        raise service.DomainError('源文案已变化，请刷新后再保存或审核候选。', 409)
    if not isinstance(slot_id, str) or not re.fullmatch(r'S\d{3}', slot_id):
        raise service.DomainError('候选片段编号无效。', 422)
    index = int(slot_id[1:]) - 1
    if not 0 <= index < len(state['document']['segments']) or slot_id not in {r['id'] for r in plan['slots']}:
        raise service.DomainError('候选片段不属于当前母版。', 404)
    return state['document']['segments'][index], plan, document_digest


def _revision(body, latest):
    actual = (latest or {}).get('revision', 0)
    if type(body.get('revision')) is not int or body['revision'] != actual:
        raise service.DomainError('候选版本已被更新，请刷新后再操作。', 409)
    return actual + 1


def _write_store(identifier, store):
    if len(service.json_text(store).encode('utf-8')) > MAX_BYTES:
        raise service.DomainError('审核历史已达到本地保存上限，原记录已保留。', 409)
    service.atomic_json(_path(identifier), store)


def _line_clarifications(store, slot_id, source):
    digest = _digest(_source_line(source))
    return [copy.deepcopy(item) for item in store.get('clarifications', [])
            if item.get('slot_id') == slot_id and item.get('source_line_digest') == digest
            and item.get('kind') == 'quantity_is_total_not_gift']


def _clarification_notes(notes, facts):
    for fact in facts:
        line = '用户已确认本句事实：' + fact['confirmation']
        if line not in notes: notes = (notes + '\n' + line).strip()
    return notes


def _gift_quantity_pattern(quantity):
    return r'แถม(?:ให้)?\s*' + str(quantity) + r'\s*แผ่น'


def _quantity_fact_matches(source, quantity):
    zh, th = _normal(source['script_zh']), _normal(source['script_th'])
    return (not re.search(r'赠|免费|买一送一', zh)
            and re.search(r'(?:一|1)\s*件[^。，；!?]{0,10}' + str(quantity) + r'\s*[贴片]', zh)
            and re.search(r'(?:หนึ่ง|1)\s*ชิ้น', th)
            and len(re.findall(_gift_quantity_pattern(quantity), th)) == 1
            and not re.search(r'แถม|ฟรี', re.sub(_gift_quantity_pattern(quantity), '', th)))


def record_clarification(identifier, product_id, slot_id, body, actor):
    """Trusted local call only after explicit user confirmation; never expose as an API.

    This one supported fact corrects a demonstrable Thai gift mistranslation of
    one purchased item containing N sheets. It is not a generic check exemption.
    """
    with production.LOCK:
        source, plan, document_digest = _target(identifier, product_id, slot_id, body)
        source_digest = _digest(_source_line(source))
        if body.get('source_line_digest') != source_digest:
            raise service.DomainError('澄清依据的本句文案已变化。', 409)
        quantity = body.get('quantity')
        if body.get('kind') != 'quantity_is_total_not_gift' or type(quantity) is not int or not 1 <= quantity <= 10000:
            raise service.DomainError('只支持已确认的购买总片数澄清，不能跳过审核规则。', 422)
        confirmation = _text(body.get('confirmation'), '用户确认原话', 1000)
        confirmation_pattern = r'购买\s*(?:一|1)\s*件\s*共\s*' + str(quantity) + r'\s*[片贴].*没有额外赠送'
        if not re.search(confirmation_pattern, _normal(confirmation)) or not _quantity_fact_matches(source, quantity):
            raise service.DomainError('确认内容与本句购买数量或赠送误译不匹配，不能变更校验基准。', 409)
        store = _store(identifier, product_id)
        existing = _line_clarifications(store, slot_id, source)
        same = next((item for item in existing if item['quantity'] == quantity and item['confirmation'] == confirmation), None)
        if same: return {'clarification': same}
        fact = {'id': uuid.uuid4().hex, 'slot_id': slot_id, 'kind': body['kind'], 'quantity': quantity,
                'source_line_digest': source_digest, 'source_zh': source['script_zh'], 'source_th': source['script_th'],
                'plan_id': plan['plan_id'], 'document_digest': document_digest, 'confirmation': confirmation,
                'actor': actor, 'created': time.time(), 'origin': 'explicit_user_confirmation_local_record'}
        store.setdefault('clarifications', []).append(fact)
        _write_store(identifier, store)
        return {'clarification': copy.deepcopy(fact)}


def _guarded_changes(source, zh, th, product_id, facts):
    baseline_th = source['script_th']
    valid = [fact for fact in facts if _quantity_fact_matches(source, fact['quantity'])]
    for fact in valid:
        # Remove only the exact mistaken gift clause's marker. All original
        # names, quantities, units, and other offers remain in the baseline.
        baseline_th = re.sub(_gift_quantity_pattern(fact['quantity']),
                            str(fact['quantity']) + ' แผ่น', baseline_th, count=1)
    issues = _protected_changes(source['script_zh'], baseline_th, zh, th, product_id)
    for fact in valid:
        number = str(fact['quantity'])
        if (re.search(r'แถม|ฟรี', th) or not re.search(r'(?:หนึ่ง|1)\s*ชิ้น', _normal(th))
                or not re.search(number + r'\s*แผ่น', _normal(th))
                or not re.search(r'(?:一|1)\s*件', _normal(zh))
                or not re.search(number + r'\s*[贴片]', _normal(zh))):
            issue = {'code': 'clarified_fact_conflict', 'language': 'th', 'value': 'total:' + number,
                     'message': '已确认购买1件共' + number + '片、没有额外赠送；候选必须保留此事实。'}
            issues.append(issue | {'id': _digest(issue)[:24]})
    return issues


def save_candidate(identifier, product_id, slot_id, body, actor):
    with production.LOCK:
        source, plan, document_digest = _target(identifier, product_id, slot_id, body)
        store = _store(identifier, product_id)
        revision = _revision(body, _latest(store, slot_id))
        facts = _line_clarifications(store, slot_id, source)
        zh = _text(body.get('zh'), '候选中文', 4000)
        th = _text(body.get('th'), '候选泰文', 4000)
        if not re.search(r'[\u0e00-\u0e7f]', th) or re.search(r'[\u3400-\u9fff]', th):
            raise service.DomainError('候选泰文必须包含泰文且不能混入汉字。', 422)
        if not re.search(r'[\u3400-\u9fff]', zh):
            raise service.DomainError('候选中文必须包含中文。', 422)
        candidate = {'candidate_id': uuid.uuid4().hex, 'slot_id': slot_id, 'revision': revision,
            'plan_id': plan['plan_id'], 'document_digest': document_digest,
            'source_signature': plan.get('source_signature'), 'reference': copy.deepcopy(plan.get('reference')),
            'slot_binding': _slot_binding(plan, slot_id),
            'source_line_digest': _digest(_source_line(source)), 'source_zh': source['script_zh'],
            'source_th': source['script_th'], 'zh': zh, 'th': th,
            'notes': _clarification_notes(_text(body.get('notes', ''), '候选备注', 1000, True), facts),
            'clarifications': facts,
            'status': 'pending', 'created': time.time(), 'actor': actor, 'review_history': [],
            'requires_human_review': True, 'requires_audio_review': True, 'audio_generated': False,
            'applied': False, 'validation_scope': 'literal_brand_numbers_offer_checks_not_semantic_approval',
            'blocking_issues': _guarded_changes(source, zh, th, product_id, facts)}
        store['candidates'].append(candidate)
        _write_store(identifier, store)
        return {'candidate': _candidate_view(candidate, plan, document_digest, source)}


def record_review(identifier, product_id, slot_id, body, actor):
    with production.LOCK:
        source, plan, document_digest = _target(identifier, product_id, slot_id, body)
        store = _store(identifier, product_id)
        candidate = _latest(store, slot_id)
        revision = _revision(body, candidate)
        if not candidate or body.get('candidate_id') != candidate['candidate_id']:
            raise service.DomainError('候选版本已变化，请核对当前候选。', 409)
        if _candidate_view(candidate, plan, document_digest, source)['stale']:
            raise service.DomainError('候选依据的文案或方案已变化，请重新保存候选。', 409)
        decision = body.get('decision')
        if decision not in ('accept', 'reject'): raise service.DomainError('候选审核操作无效。', 422)
        # Recompute safeguards from original text; acknowledgements never bypass
        # mandatory brand, amount or offer preservation.
        facts = _line_clarifications(store, slot_id, source)
        blocking = _guarded_changes(source, candidate['zh'], candidate['th'], product_id, facts)
        if decision == 'accept' and blocking:
            raise service.DomainError('候选缺失或改变品牌、数字或优惠条件；请修正文案后再审核，不能通过勾选确认绕过。', 409)
        candidate.update(status='accepted' if decision == 'accept' else 'rejected', revision=revision,
                         blocking_issues=blocking, requires_human_review=decision != 'accept',
                         clarifications=facts, notes=_clarification_notes(candidate.get('notes', ''), facts))
        candidate['review_history'].append({'decision': decision, 'actor': actor, 'at': time.time(),
            'comment': _text(body.get('comment', ''), '审核评语', 2000, True)})
        _write_store(identifier, store)
        return {'candidate': _candidate_view(candidate, plan, document_digest, source)}
