"""Read-only, source-bound picture-purpose evidence; never media/approval inference.

Bindings passed to load/check_clip are flat dictionaries. Pool callers may set
audio_signature/master_signature to None: these two fields are ignored only by
load, because a candidate pool does not use the target audio axis. check_clip
requires both current signatures. The caller still verifies live asset files,
master slot coverage, locked groups, and source reuse with its existing checks.

Record signature = digest(record without its ``signature`` field). An observed
purpose is neither human approval, an endorsement, nor product-efficacy proof.
"""
import copy
import hashlib
import json
import math
import re

from . import production, service

RATE = 32000
MAX_SECONDS = 600
MAX_BYTES = 1024 * 1024
PURPOSES = frozenset({
    'locked_drama', 'dirty_environment', 'cleaning_action', 'cleaning_result',
    'product_display', 'human_expression', 'unknown',
    'skin_before', 'skin_application', 'skin_result', 'product_texture',
})
BINDING_FIELDS = frozenset({
    'production_id', 'product_id', 'material_product_id', 'framework_id',
    'document_digest', 'reference', 'audio_signature', 'master_signature',
})
AXIS_FIELDS = ('audio_signature', 'master_signature')
CONFLICT_CODES = frozenset({
    'purpose_mismatch', 'object_mismatch', 'action_mismatch',
    'source_identity_mismatch', 'source_range_mismatch', 'target_range_mismatch',
    'cross_subspan', 'sample_duration_mismatch', 'asset_invalid', 'locked_drama',
})
OBSERVATION_METHODS = frozenset({'manual_video_review', 'ai_visual_review'})
_HASH = re.compile(r'[a-f0-9]{64}')
_ASSET = re.compile(r'[a-f0-9]{32}')
_SLOT = re.compile(r'S[0-9]{3}')


def digest(value):
    """Canonical SHA-256; non-finite JSON numbers are intentionally rejected."""
    data = json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(data.encode('utf-8')).hexdigest()


def path(identifier):
    root = production.folder(identifier)
    return service.safe_path(root / 'picture-usage.json', [root])


def _finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def _text(value, limit=200):
    return isinstance(value, str) and 0 < len(value) <= limit and value.strip() == value


def _hash(value):
    return isinstance(value, str) and _HASH.fullmatch(value) is not None


def _fields(value, expected):
    if not isinstance(value, dict) or set(value) != set(expected):
        raise ValueError('字段缺失或包含未知字段')


def _seconds(start, end, limit=MAX_SECONDS):
    if not (_finite(start) and _finite(end) and 0 <= start < end <= limit
            and math.floor((end - start) * RATE + 1e-7) >= 1):
        raise ValueError('源时间区间无效')


def _samples(start, end):
    if not (type(start) is int and type(end) is int
            and 0 <= start < end <= RATE * MAX_SECONDS):
        raise ValueError('母版采样区间无效')


def _axis(row):
    start, end = row['target_start_sample'], row['target_end_sample']
    if start is None and end is None:
        return False
    _samples(start, end)
    return True


def _binding(value):
    _fields(value, BINDING_FIELDS)
    for field in ('production_id', 'product_id', 'material_product_id', 'framework_id'):
        if not _text(value[field]):
            raise ValueError('用途证据归属不完整')
    if not _hash(value['document_digest']):
        raise ValueError('文案绑定无效')
    for field in AXIS_FIELDS:
        if value[field] is not None and not _hash(value[field]):
            raise ValueError('音轨或母版绑定无效')
    ref = value['reference']
    _fields(ref, {'intake_id', 'sha256', 'duration'})
    if not _text(ref['intake_id']) or not _hash(ref['sha256']):
        raise ValueError('原片绑定不完整')
    if not _finite(ref['duration']) or not 0 < ref['duration'] <= MAX_SECONDS:
        raise ValueError('原片时长无效')


def _observation(value):
    _fields(value, {'status', 'method', 'evidence'})
    if value['status'] not in ('observed', 'needs_review'):
        raise ValueError('用途观察状态无效')
    if value['method'] not in OBSERVATION_METHODS:
        raise ValueError('未支持的用途观察方法')
    if not _text(value['evidence'], 2000):
        raise ValueError('用途观察缺少说明或证据引用')


def _purpose(row):
    if row['purpose'] not in PURPOSES:
        raise ValueError('未知用途标签')
    for field in ('object', 'action'):
        if row[field] is not None and not _text(row[field], 100):
            raise ValueError('用途对象或动作无效')
    _observation(row['observation'])


def _shape(record):
    _fields(record, {'schema', 'binding', 'slots', 'candidates', 'signature'})
    if type(record['schema']) is not int or record['schema'] != 1:
        raise ValueError('用途证据版本无效')
    if not _hash(record['signature']):
        raise ValueError('用途证据签名无效')
    _binding(record['binding'])
    slots, candidates = record['slots'], record['candidates']
    if not isinstance(slots, list) or not 1 <= len(slots) <= 200:
        raise ValueError('用途证据需包含1至200个槽')
    if not isinstance(candidates, list) or len(candidates) > 4000:
        raise ValueError('用途候选证据数量无效')
    seen, target_ranges, source_ranges = set(), [], []
    count = 0
    for slot in slots:
        _fields(slot, {'id', 'reference_start', 'reference_end',
                       'target_start_sample', 'target_end_sample', 'subspans'})
        if (not isinstance(slot['id'], str) or not _SLOT.fullmatch(slot['id'])
                or slot['id'] in seen):
            raise ValueError('用途槽编号无效或重复')
        seen.add(slot['id'])
        _seconds(slot['reference_start'], slot['reference_end'],
                 record['binding']['reference']['duration'])
        source_ranges.append((slot['reference_start'], slot['reference_end']))
        mapped = _axis(slot)
        if mapped:
            if any(record['binding'][field] is None for field in AXIS_FIELDS):
                raise ValueError('已映射子段缺少音轨或母版绑定')
            target_ranges.append((slot['target_start_sample'], slot['target_end_sample']))
        spans = slot['subspans']
        if not isinstance(spans, list) or not 1 <= len(spans) <= 200:
            raise ValueError('每槽需包含完整的用途子段')
        count += len(spans)
        if count > 2000:
            raise ValueError('用途子段过多')
        ref_cursor, target_cursor = slot['reference_start'], slot['target_start_sample']
        for span in spans:
            _fields(span, {'reference_start', 'reference_end', 'target_start_sample',
                           'target_end_sample', 'purpose', 'object', 'action', 'observation'})
            _seconds(span['reference_start'], span['reference_end'], slot['reference_end'])
            if abs(span['reference_start'] - ref_cursor) > 1e-9 or _axis(span) != mapped:
                raise ValueError('原片用途子段缺失、重叠或映射不完整')
            if mapped and span['target_start_sample'] != target_cursor:
                raise ValueError('母版用途子段缺失、重叠或顺序变化')
            _purpose(span)
            ref_cursor, target_cursor = span['reference_end'], span['target_end_sample']
        if abs(ref_cursor - slot['reference_end']) > 1e-9 or target_cursor != slot['target_end_sample']:
            raise ValueError('用途子段未完整覆盖槽')
    for intervals in (source_ranges, target_ranges):
        ordered = sorted(intervals)
        if any(a[1] > b[0] + 1e-9 for a, b in zip(ordered, ordered[1:])):
            raise ValueError('用途槽区间重叠')
    claims = {}
    identities = {}
    common = {'kind', 'start', 'end', 'purpose', 'object', 'action', 'observation'}
    for candidate in candidates:
        if not isinstance(candidate, dict):
            raise ValueError('候选证据格式无效')
        kind = candidate.get('kind')
        if kind == 'asset':
            _fields(candidate, common | {'asset_id', 'asset_sha256', 'product_id', 'source_id'})
            if (not isinstance(candidate['asset_id'], str)
                    or not _ASSET.fullmatch(candidate['asset_id'])
                    or not _hash(candidate['asset_sha256'])
                    or not _text(candidate['source_id'])
                    or candidate['product_id'] != record['binding']['material_product_id']):
                raise ValueError('候选素材归属或身份无效')
            identity = (candidate['asset_sha256'], candidate['product_id'], candidate['source_id'])
            key = ('asset', candidate['asset_id'])
            claim_keys = [key, ('sha256', candidate['asset_sha256'])]
            if key in identities and identities[key] != identity:
                raise ValueError('同一素材存在冲突身份')
            identities[key] = identity
            limit = MAX_SECONDS
        elif kind == 'reference':
            _fields(candidate, common | {'intake_id', 'sha256'})
            ref = record['binding']['reference']
            if candidate['intake_id'] != ref['intake_id'] or candidate['sha256'] != ref['sha256']:
                raise ValueError('候选原片来源不属于当前框架')
            key, limit = ('reference', ref['sha256']), ref['duration']
            claim_keys = [key]
        else:
            raise ValueError('候选证据类型无效')
        _seconds(candidate['start'], candidate['end'], limit)
        _purpose(candidate)
        for claim_key in claim_keys:
            claims.setdefault(claim_key, []).append((candidate['start'], candidate['end']))
    for intervals in claims.values():
        ordered = sorted(intervals)
        if any(a[1] > b[0] + 1e-9 for a, b in zip(ordered, ordered[1:])):
            raise ValueError('同一候选的用途证据区间重叠')
    expected = digest({k: v for k, v in record.items() if k != 'signature'})
    if record['signature'] != expected:
        raise ValueError('用途证据签名与内容不符')


def _snapshot(status, signature=None, record=None, reason=''):
    return {'status': status, 'signature': signature,
            'record': copy.deepcopy(record), 'reason': reason}


def validate(record, identifier, product_id, context):
    """Pure companion to load, useful for candidate fixtures and frozen evidence."""
    try:
        signature = digest(record)
    except (ValueError, TypeError, RecursionError):
        signature = None
    try:
        _shape(record)
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError) as error:
        return _snapshot('invalid', signature, reason='用途证据无效：' + str(error))
    signature = record['signature']
    try:
        _binding(context)
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
        return _snapshot('stale', signature, record, '当前框架或原片绑定不完整，需重新核对用途')
    binding = record['binding']
    if (binding['production_id'] != identifier or binding['product_id'] != product_id
            or context['production_id'] != identifier or context['product_id'] != product_id):
        return _snapshot('stale', signature, record, '用途证据不属于当前制作任务或产品')
    for key in BINDING_FIELDS:
        if key in AXIS_FIELDS and context[key] is None:
            continue
        if binding[key] != context[key]:
            return _snapshot('stale', signature, record, '原片、框架、文案或时轴已变化，需重新核对用途')
    return _snapshot('ready', signature, record)


def load(identifier, product_id, context):
    """Read only. Missing, malformed, foreign or stale evidence never passes."""
    raw = None
    try:
        target = path(identifier)
        if not target.exists():
            return _snapshot('missing', reason='尚未建立本框架镜头用途证据')
        if target.stat().st_size > MAX_BYTES:
            return _snapshot('invalid', reason='用途证据文件过大')
        raw = target.read_bytes()
        record = json.loads(raw.decode('utf-8-sig'))
        return validate(record, identifier, product_id, context)
    except (OSError, ValueError, TypeError, UnicodeError, RecursionError, service.DomainError):
        signature = hashlib.sha256(raw).hexdigest() if raw is not None else None
        return _snapshot('invalid', signature, reason='用途证据无法读取或格式无效')


def _decision(code, reason, allowed=False):
    return {'allowed': allowed, 'reason': reason, 'code': code}


def _snapshot_error(snapshot):
    if not isinstance(snapshot, dict) or snapshot.get('status') != 'ready':
        state = snapshot.get('status') if isinstance(snapshot, dict) else None
        code = 'usage_' + state if state in ('missing', 'invalid', 'stale') else 'usage_invalid'
        return _decision(code, '用途证据缺失、无效或已过期，不能自动采用')
    record = snapshot.get('record')
    try:
        _shape(record)
        if snapshot.get('signature') != record['signature']:
            raise ValueError('snapshot changed')
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
        return _decision('usage_invalid', '用途证据快照被修改或不完整')
    return None


def _observed(row):
    if row['purpose'] == 'unknown':
        return _decision('usage_unknown', '本区间用途尚未明确')
    if row['observation']['status'] != 'observed':
        return _decision('usage_unobserved', '本区间用途仍待观察核对')
    return None


def _match(snapshot, requirement, media, start, end, candidate_index):
    issue = _observed(requirement)
    if issue:
        return issue
    if requirement['purpose'] == 'locked_drama':
        return _decision('locked_drama', '剧情锁定区间不允许自动替换')
    try:
        _seconds(start, end)
    except (ValueError, TypeError, OverflowError):
        return _decision('asset_invalid', '片段源时间需为有效有限区间')
    if not isinstance(media, dict):
        return _decision('asset_invalid', '片段来源描述无效')
    binding = snapshot['record']['binding']
    kind = media.get('kind', 'asset')
    if kind == 'asset':
        aid = media.get('id', media.get('asset_id'))
        sha = media.get('sha256', media.get('asset_sha256'))
        duration = media.get('actual_duration')
        if (not isinstance(aid, str) or not _ASSET.fullmatch(aid) or not _hash(sha)
                or not _finite(duration) or not 0 < duration <= MAX_SECONDS
                or end > duration + 1e-9):
            return _decision('asset_invalid', '素材身份或实际裁剪边界无效')
        if media.get('product_id') != binding['material_product_id']:
            return _decision('source_identity_mismatch', '素材不属于本产品素材库')
        possible = candidate_index.get(('asset', aid), ())
        if not possible:
            return _decision('asset_evidence_missing', '该素材尚无用途观察证据')
        if any(c['asset_sha256'] != sha or c['source_id'] != media.get('source_id')
               or c['product_id'] != media.get('product_id') for c in possible):
            return _decision('source_identity_mismatch', '素材文件或来源已变化，旧用途证据不可复用')
    elif kind == 'reference':
        ref = binding['reference']
        if media.get('intake_id') != ref['intake_id'] or media.get('sha256') != ref['sha256']:
            return _decision('source_identity_mismatch', '原片来源或内容与证据不一致')
        if end > ref['duration'] + 1e-9:
            return _decision('asset_invalid', '原片裁剪超出时长')
        possible = candidate_index.get(('reference', ref['sha256']), ())
        if not possible:
            return _decision('reference_evidence_missing', '所选原片区间尚无可用用途证据')
    else:
        return _decision('asset_invalid', '未支持的片段来源')
    candidates = [c for c in possible if start >= c['start'] - 1e-9 and end <= c['end'] + 1e-9]
    if not candidates:
        return _decision('source_range_mismatch', '裁剪跨越或超出已观察用途的源区间')
    candidate = candidates[0]
    issue = _observed(candidate)
    if issue:
        return issue
    if candidate['purpose'] != requirement['purpose']:
        return _decision('purpose_mismatch', '候选镜头用途与原片区间不符')
    for field, label in (('object', '对象'), ('action', '动作')):
        expected = requirement[field]
        if expected is not None and candidate[field] is None:
            return _decision(field + '_unknown', '候选镜头缺少所需' + label + '证据')
        if expected is not None and candidate[field] != expected:
            return _decision(field + '_mismatch', '候选镜头' + label + '与原片要求不符')
    return _decision('compatible', '已观察用途与本区间匹配；仍不代表人工审核或功效证明', True)


def _check_pool(snapshot, slot, asset, start, end, candidate_index):
    if len(slot['subspans']) != 1:
        return _decision('mixed_slot', '混合用途段不能用整段候选池自动填充，需按子区间选材')
    return _match(snapshot, slot['subspans'][0], asset, start, end, candidate_index)


def _check_clip(snapshot, slot, media, source_start, source_end,
                target_start_sample, target_end_sample, master_context, candidate_index):
    try:
        _binding(master_context)
        if any(master_context[field] is None for field in AXIS_FIELDS):
            raise ValueError('axis unavailable')
    except (ValueError, TypeError, KeyError, OverflowError):
        return _decision('context_invalid', '母版当前音轨或时轴绑定尚不可用')
    if snapshot['record']['binding'] != master_context:
        return _decision('usage_stale', '母版时轴或框架已变化，请重新核对用途映射')
    if slot['target_start_sample'] is None:
        return _decision('usage_unobserved', '本段还没有经核对的母版用途时间映射')
    try:
        _samples(target_start_sample, target_end_sample)
        _seconds(source_start, source_end)
    except (ValueError, TypeError, OverflowError):
        return _decision('asset_invalid', '片段源时间或目标采样区间无效')
    if (target_start_sample < slot['target_start_sample']
            or target_end_sample > slot['target_end_sample']):
        return _decision('target_range_mismatch', '片段目标时间超出该用途槽')
    spans = [s for s in slot['subspans']
             if s['target_start_sample'] <= target_start_sample
             and target_end_sample <= s['target_end_sample']]
    if len(spans) != 1:
        return _decision('cross_subspan', '单个片段跨越用途子区间，需拆分后按顺序采用')
    samples = math.floor((source_end - source_start) * RATE + 1e-7)
    if samples != target_end_sample - target_start_sample:
        return _decision('sample_duration_mismatch', '源裁剪与母版目标时长不一致，不能隐式变速')
    return _match(snapshot, spans[0], media, source_start, source_end, candidate_index)


class _Checker:
    """Request-local private copy: never cache this between reads/requests."""
    __slots__ = ('__snapshot', '__issue', '__slot_index', '__candidate_index')

    def __init__(self, snapshot):
        # Retain no references to caller-owned dictionaries. Public decisions do
        # not expose any of this copy; a new request must load and verify again.
        try:
            self.__snapshot = copy.deepcopy(snapshot)
            self.__issue = _snapshot_error(self.__snapshot)
        except (TypeError, ValueError, RecursionError):
            self.__snapshot = None
            self.__issue = _decision('usage_invalid', '用途证据快照无法隔离验证')
        self.__slot_index, self.__candidate_index = {}, {}
        if self.__issue is not None:
            return
        record = self.__snapshot['record']
        self.__slot_index = {slot['id']: slot for slot in record['slots']}
        for candidate in record['candidates']:
            key = (('asset', candidate['asset_id']) if candidate['kind'] == 'asset'
                   else ('reference', candidate['sha256']))
            self.__candidate_index.setdefault(key, []).append(candidate)

    def __slot(self, slot_id):
        if self.__issue is not None:
            return None, dict(self.__issue)
        if not isinstance(slot_id, str):
            return None, _decision('slot_missing', '本段尚无原片用途证据')
        slot = self.__slot_index.get(slot_id)
        if slot is None:
            return None, _decision('slot_missing', '本段尚无原片用途证据')
        return slot, None

    def check_pool(self, slot_id, asset, start, end):
        slot, issue = self.__slot(slot_id)
        if issue:
            return issue
        return _check_pool(self.__snapshot, slot, asset, start, end, self.__candidate_index)

    def check_clip(self, slot_id, media, source_start, source_end,
                   target_start_sample, target_end_sample, master_context):
        slot, issue = self.__slot(slot_id)
        if issue:
            return issue
        return _check_clip(self.__snapshot, slot, media, source_start, source_end,
                           target_start_sample, target_end_sample, master_context,
                           self.__candidate_index)


def checker(snapshot):
    """Verify once for a request loop; isolated snapshot and indexes stay private."""
    return _Checker(snapshot)


def check_pool(snapshot, slot_id, asset, start, end):
    """Whole-slot pools accept one purpose; one-off calls always validate afresh."""
    return checker(snapshot).check_pool(slot_id, asset, start, end)


def check_clip(snapshot, slot_id, media, source_start, source_end,
               target_start_sample, target_end_sample, master_context):
    """Check one 1x clip within one ordered, fully mapped purpose subspan."""
    return checker(snapshot).check_clip(slot_id, media, source_start, source_end,
                                       target_start_sample, target_end_sample, master_context)
