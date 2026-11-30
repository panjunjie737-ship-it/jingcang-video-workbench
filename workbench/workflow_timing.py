"""Append-only timing evidence for one intake-to-project machine run.

Only queued and executing spans are accumulated. Gaps between operations are
human review time and are deliberately excluded from the five-minute metric.
"""
import json
import math
import re
import threading
import time
import uuid

from . import service

LOCK = threading.RLock()
FILE_NAME = 'workflow-timing.json'
STAGES = ('source', 'copy', 'voice', 'process', 'alignment', 'project')
TERMINAL = ('completed', 'failed')


def _root():
    return service.settings()['data'] / 'framework-intake'


def _identity(intake_id, product_id):
    if not isinstance(intake_id, str) or not re.fullmatch(r'[a-f0-9]{32}', intake_id):
        raise service.DomainError('全流程计时的原片任务编号无效。', 422)
    if not isinstance(product_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,160}', product_id):
        raise service.DomainError('全流程计时的产品编号无效。', 422)


def _path(intake_id):
    return _root() / intake_id / FILE_NAME


def _fresh(intake_id, product_id):
    return {'schema_version': 1, 'run_id': intake_id, 'intake_id': intake_id,
            'product_id': product_id, 'human_wait_excluded': True, 'events': []}


def read(intake_id, product_id):
    _identity(intake_id, product_id)
    path = _path(intake_id)
    with LOCK:
        if not path.is_file():
            return _fresh(intake_id, product_id)
        try:
            value = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError, TypeError, AttributeError) as error:
            raise service.DomainError('全流程计时记录无法读取。', 409) from error
    if (value.get('schema_version') != 1 or value.get('run_id') != intake_id
            or value.get('intake_id') != intake_id):
        raise service.DomainError('全流程计时记录身份不匹配。', 409)
    if value.get('product_id') != product_id:
        raise service.DomainError('全流程计时记录不属于当前产品。', 409)
    if value.get('human_wait_excluded') is not True or not isinstance(value.get('events'), list):
        raise service.DomainError('全流程计时记录结构不完整。', 409)
    return value


def _save(value):
    path = _path(value['intake_id'])
    path.parent.mkdir(parents=True, exist_ok=True)
    service.atomic_json(path, value)


def _at(value):
    moment = time.time() if value is None else value
    if type(moment) not in (int, float) or not math.isfinite(moment) or moment < 0:
        raise service.DomainError('全流程计时时间无效。', 422)
    return float(moment)


def _operation(value, operation_id):
    rows = [event for event in value['events'] if event.get('operation_id') == operation_id]
    if not rows:
        raise service.DomainError('全流程计时操作不存在。', 409)
    return rows


def begin(intake_id, product_id, stage, operation_id=None, at=None, actor='system'):
    _identity(intake_id, product_id)
    if stage not in STAGES:
        raise service.DomainError('全流程计时阶段无效。', 422)
    operation_id = operation_id or uuid.uuid4().hex
    if not isinstance(operation_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,160}', operation_id):
        raise service.DomainError('全流程计时操作编号无效。', 422)
    with LOCK:
        value = read(intake_id, product_id)
        if any(event.get('operation_id') == operation_id for event in value['events']):
            raise service.DomainError('全流程计时操作已存在。', 409)
        value['events'].append({'event_id': uuid.uuid4().hex, 'operation_id': operation_id,
            'stage': stage, 'status': 'queued', 'at': _at(at), 'actor': str(actor)[:160]})
        _save(value)
    return operation_id


def running(intake_id, product_id, operation_id, at=None):
    with LOCK:
        value = read(intake_id, product_id)
        rows = _operation(value, operation_id)
        if [row['status'] for row in rows] != ['queued']:
            raise service.DomainError('全流程计时操作顺序无效。', 409)
        moment = _at(at)
        if moment < rows[0]['at']:
            raise service.DomainError('全流程计时操作顺序无效。', 409)
        value['events'].append({'event_id': uuid.uuid4().hex, 'operation_id': operation_id,
            'stage': rows[0]['stage'], 'status': 'running', 'at': moment})
        _save(value)


def finish(intake_id, product_id, operation_id, status='completed', at=None, detail=None):
    if status not in TERMINAL:
        raise service.DomainError('全流程计时结果无效。', 422)
    with LOCK:
        value = read(intake_id, product_id)
        rows = _operation(value, operation_id)
        if [row['status'] for row in rows] != ['queued', 'running']:
            raise service.DomainError('全流程计时操作顺序无效。', 409)
        moment = _at(at)
        if moment < rows[-1]['at']:
            raise service.DomainError('全流程计时操作顺序无效。', 409)
        event = {'event_id': uuid.uuid4().hex, 'operation_id': operation_id,
                 'stage': rows[0]['stage'], 'status': status, 'at': moment}
        if detail:
            event['detail'] = str(detail)[:500]
        value['events'].append(event)
        _save(value)


def summary(intake_id, product_id):
    value = read(intake_id, product_id)
    grouped = {}
    for event in value['events']:
        grouped.setdefault(event.get('operation_id'), []).append(event)
    stages = {stage: {'status': 'not_started', 'attempts': 0, 'failed_attempts': 0,
                      'elapsed_seconds': 0.0, 'queue_seconds': 0.0,
                      'compute_seconds': 0.0} for stage in STAGES}
    for rows in grouped.values():
        if not rows or rows[0].get('stage') not in stages:
            continue
        rows = sorted(rows, key=lambda item: item.get('at', -1))
        stage = stages[rows[0]['stage']]
        stage['attempts'] += 1
        statuses = [row.get('status') for row in rows]
        if len(rows) >= 2 and statuses[0] == 'queued' and statuses[1] == 'running':
            queue = max(0.0, rows[1]['at'] - rows[0]['at'])
            stage['queue_seconds'] += queue
            if len(rows) >= 3 and statuses[2] in TERMINAL:
                compute = max(0.0, rows[2]['at'] - rows[1]['at'])
                stage['compute_seconds'] += compute
                stage['elapsed_seconds'] += queue + compute
                if statuses[2] == 'failed':
                    stage['failed_attempts'] += 1
                stage['status'] = 'complete' if statuses[2] == 'completed' else 'failed'
            else:
                stage['status'] = 'running'
        else:
            stage['status'] = 'queued'
    for stage in stages.values():
        for key in ('elapsed_seconds', 'queue_seconds', 'compute_seconds'):
            stage[key] = round(stage[key], 6)
    return {'schema_version': 1, 'run_id': intake_id, 'intake_id': intake_id,
            'product_id': product_id, 'human_wait_excluded': True, 'stages': stages,
            'machine_elapsed_seconds': round(sum(item['elapsed_seconds'] for item in stages.values()), 6),
            'queue_seconds': round(sum(item['queue_seconds'] for item in stages.values()), 6),
            'compute_seconds': round(sum(item['compute_seconds'] for item in stages.values()), 6)}
