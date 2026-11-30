"""Opt-in music boundaries scoped to one saved framework and unchanged slots.

Reads only verify the saved seconds. Re-resolving happens exclusively during the
existing, explicit finishing rebuild, never while reading or rendering a record.
"""
import copy
import hashlib
import re

from . import production, service

RATE = 32000
VERSION = 'music-slot-boundaries-v1'
REQUEST_FIELDS = {'start_slot_id', 'end_slot_id'}
BINDING_FIELDS = REQUEST_FIELDS | {'version', 'production_id', 'framework_id', 'span_digest'}


def has_bindings(rows):
    return isinstance(rows, list) and any(isinstance(row, dict) and 'timing_binding' in row for row in rows)


def shape(value, allow_request=False):
    if not isinstance(value, dict):
        raise service.DomainError('配乐分段绑定格式无效', 422)
    fields = set(value)
    if fields != BINDING_FIELDS and not (allow_request and fields == REQUEST_FIELDS):
        raise service.DomainError('配乐分段绑定字段无效', 422)
    for key in REQUEST_FIELDS:
        if not isinstance(value[key], str) or not re.fullmatch(r'S[0-9]{3,}', value[key]):
            raise service.DomainError('配乐绑定段落编号无效', 422)
    if fields == BINDING_FIELDS:
        if (value['version'] != VERSION or
                any(not isinstance(value[key], str) or not value[key] or len(value[key]) > 200
                    for key in ('production_id', 'framework_id')) or
                not isinstance(value['span_digest'], str) or not re.fullmatch('[a-f0-9]{64}', value['span_digest'])):
            raise service.DomainError('配乐分段绑定版本或来源无效', 422)
    return copy.deepcopy(value)


def _context(identifier, product_id):
    state = production.read(identifier, product_id)
    framework = (state.get('saved') or {}).get('framework_id')
    if not isinstance(framework, str) or not framework:
        raise service.DomainError('配乐绑定需要当前已保存框架', 409)
    keys = {f'S{index:03}': row.get('key', '')
            for index, row in enumerate(state.get('document', {}).get('segments', []), 1)}
    return {'production_id': identifier, 'framework_id': framework}, keys


def _span(value, slots, keys):
    ids = [row.get('id') for row in slots]
    if len(set(ids)) != len(ids) or value['start_slot_id'] not in ids or value['end_slot_id'] not in ids:
        raise service.DomainError('配乐绑定段落缺失或重复，请重新选择对应段落', 409)
    first, last = ids.index(value['start_slot_id']), ids.index(value['end_slot_id'])
    if first > last:
        raise service.DomainError('配乐绑定段落顺序已变化，请重新选择对应段落', 409)
    covered = slots[first:last + 1]
    identity = [{key: row.get(key, '') for key in ('id', 'speaker', 'zh', 'th')} |
                {'source_key': keys.get(row['id'], '')} for row in covered]
    digest = hashlib.sha256(service.json_text(identity).encode('utf-8')).hexdigest()
    def sample(row, edge):
        exact = row.get(edge + '_sample')
        return exact if type(exact) is int else round(row[edge] * RATE)
    start, end = sample(covered[0], 'start'), sample(covered[-1], 'end')
    if not 0 <= start < end:
        raise service.DomainError('配乐绑定段落时轴无效', 409)
    return digest, start / RATE, end / RATE


def prepare(rows, identifier, product_id, slots, *, rebuild=False, allow_requests=True):
    """Return a copy; never mutate saved rows. Unbound clips remain absolute."""
    result = copy.deepcopy(rows)
    if not has_bindings(result):
        return result
    context, keys = _context(identifier, product_id)
    for item in result:
        if not isinstance(item, dict) or 'timing_binding' not in item:
            continue
        binding = shape(item['timing_binding'], allow_request=allow_requests)
        digest, start, end = _span(binding, slots, keys)
        if set(binding) == REQUEST_FIELDS:
            binding = binding | context | {'version': VERSION, 'span_digest': digest}
        elif any(binding[key] != context[key] for key in context):
            raise service.DomainError('配乐绑定属于其他制作或框架，请重新选择当前段落', 409)
        elif binding['span_digest'] != digest:
            raise service.DomainError('配乐覆盖的文案、说话人或段落顺序已变化，请重新选择对应段落', 409)
        if rebuild:
            item.update(start=start, end=end)
        elif any(type(item.get(key)) not in (int, float) or item[key] != expected
                 for key, expected in (('start', start), ('end', end))):
            raise service.DomainError('配乐边界与绑定段落不一致，请更新时轴并核对；手调秒数请解除该段绑定', 409)
        item['timing_binding'] = binding
    return result


def stale_reasons(rows, identifier, product_id, slots):
    try:
        prepare(rows, identifier, product_id, slots, allow_requests=False)
    except service.DomainError as error:
        return [str(error)]
    return []
