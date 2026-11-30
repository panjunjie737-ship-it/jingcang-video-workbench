"""Owned, content-bound same-frame derivatives for a locked picture group.

Registration probes both owned videos. It never accepts a local path or URL,
changes the original intake, edits audio, or marks footage editorially approved.
"""
import hashlib
import json
import math
import re
import subprocess
import time
from decimal import Decimal
from urllib.parse import quote

from . import db, framework_intake, master_workspace, product_browser, production, service

METHOD = 'identity-pts-v1'
MAX_FRAMES = 18000


def digest(value):
    return hashlib.sha256(service.json_text(value).encode('utf-8')).hexdigest()


def _hex(value):
    return isinstance(value, str) and re.fullmatch(r'[a-f0-9]{64}', value)


def _path(identifier, variant_id):
    if not _hex(variant_id):
        raise service.DomainError('同帧画面版本编号无效', 422)
    root = production.folder(identifier)
    return service.safe_path(root / 'reference-variants' / (variant_id + '.json'), [root])


def _source(source_id, material_id):
    if not _hex(source_id) or not material_id:
        raise service.DomainError('同帧画面来源编号或产品归属无效', 409)
    rows = db.rows('SELECT s.* FROM sources s JOIN product_sources p ON p.source_id=s.id '
                   'WHERE s.id=? AND p.product_id=?', (source_id, material_id))
    if not rows:
        raise service.DomainError('同帧画面来源不属于当前产品素材库', 409)
    try:
        path = service.data_path(rows[0]['path'])
        if not path.is_file() or service.file_hash(path) != source_id:
            raise ValueError('content')
    except (OSError, ValueError) as error:
        raise service.DomainError('同帧画面来源缺失或内容已变化', 409) from error
    return path


def _owned(identifier, product_id):
    state = production.read(identifier, product_id)
    ref = master_workspace.reference(state)
    material = product_browser.association(product_id)
    if not ref.get('available') or not _hex(ref.get('sha256')) or not material:
        raise service.DomainError('原片或素材产品归属尚不可用', 409)
    return ref, material['id']


def _probe(path):
    ffprobe = service.settings()['engine'] / 'tools' / 'ffmpeg' / 'bin' / 'ffprobe.exe'
    try:
        result = subprocess.run([str(ffprobe), '-v', 'error', '-select_streams', 'v:0',
            '-show_streams', '-show_frames', '-show_entries',
            'stream=width,height,duration:frame=best_effort_timestamp_time', '-of', 'json', str(path)],
            capture_output=True, timeout=45, check=True,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        value = json.loads(result.stdout)
        stream, = value['streams']
        frames = value['frames']
        if not 1 <= len(frames) <= MAX_FRAMES:
            raise ValueError('count')
        pts = [Decimal(frame['best_effort_timestamp_time']) for frame in frames]
        duration = float(stream['duration'])
        if (any(not t.is_finite() or t < 0 for t in pts) or pts[0] != 0 or
                any(a >= b for a, b in zip(pts, pts[1:])) or
                not math.isfinite(duration) or duration <= float(pts[-1])):
            raise ValueError('timestamps')
        return {'width': int(stream['width']), 'height': int(stream['height']),
                'duration': duration, 'pts': [str(t.normalize()) for t in pts]}
    except (OSError, KeyError, ValueError, TypeError, ArithmeticError, subprocess.SubprocessError) as error:
        raise service.DomainError('同帧画面的逐帧时间戳校验失败', 409) from error


def register(identifier, product_id, body, actor):
    """Register an existing product-owned source; no source copy or mutation."""
    if (not isinstance(body, dict) or set(body) != {'source_id', 'original_sha256'} or
            not _hex(body.get('source_id')) or not _hex(body.get('original_sha256')) or
            not isinstance(actor, str) or not 1 <= len(actor) <= 200):
        raise service.DomainError('同帧画面登记参数无效', 422)
    with production.LOCK:
        ref, material_id = _owned(identifier, product_id)
        if body['original_sha256'] != ref['sha256']:
            raise service.DomainError('原片版本已变化，请重新核对', 409)
        original = framework_intake.folder(ref['intake_id']) / 'source.video'
        source = _source(body['source_id'], material_id)
        if service.file_hash(original) != ref['sha256']:
            raise service.DomainError('原片内容已变化', 409)
        a, b = _probe(original), _probe(source)
        if (a['width'], a['height'], a['pts']) != (b['width'], b['height'], b['pts']):
            raise service.DomainError('净版与原片帧数、画幅或逐帧时间戳不一致', 409)
        # Probe may run for seconds. Do not freeze evidence for changed files.
        if service.file_hash(original) != ref['sha256'] or service.file_hash(source) != body['source_id']:
            raise service.DomainError('画面文件在校验中变化，请重试', 409)
        value = {'schema': 1, 'production_id': identifier, 'product_id': product_id,
                 'material_product_id': material_id, 'intake_id': ref['intake_id'],
                 'original_sha256': ref['sha256'], 'variant_id': body['source_id'],
                 'variant_sha256': body['source_id'], 'mapping': METHOD,
                 'frame_count': len(a['pts']), 'pts_sha256': digest(a['pts']),
                 'width': a['width'], 'height': a['height'],
                 'original_duration': a['duration'], 'variant_duration': b['duration']}
        value['mapping_signature'] = digest(value)
        value.update(actor=actor, registered_at=time.time(), reviewed=False)
        service.atomic_json(_path(identifier, value['variant_id']), value)
        return {k: v for k, v in value.items() if k not in {'actor', 'registered_at'}}


def resolve(identifier, product_id, variant_id, *, verify_original=False):
    ref, material_id = _owned(identifier, product_id)
    try:
        target = _path(identifier, variant_id)
        if target.stat().st_size > 16384:
            raise ValueError('size')
        value = json.loads(target.read_text(encoding='utf-8'))
        expected = {k: v for k, v in value.items()
                    if k not in {'mapping_signature', 'actor', 'registered_at', 'reviewed'}}
        if (value.get('schema') != 1 or value.get('production_id') != identifier or
                value.get('product_id') != product_id or value.get('material_product_id') != material_id or
                value.get('intake_id') != ref['intake_id'] or value.get('original_sha256') != ref['sha256'] or
                value.get('variant_id') != variant_id or value.get('variant_sha256') != variant_id or
                value.get('mapping') != METHOD or value.get('mapping_signature') != digest(expected) or
                type(value.get('frame_count')) is not int or not 1 <= value['frame_count'] <= MAX_FRAMES or
                not _hex(value.get('pts_sha256')) or
                any(type(value.get(k)) not in (float, int) or not math.isfinite(value[k]) or
                    value[k] <= 0 for k in ('original_duration', 'variant_duration'))):
            raise ValueError('binding')
        path = _source(variant_id, material_id)
        if verify_original:
            original = framework_intake.folder(ref['intake_id']) / 'source.video'
            if service.file_hash(original) != ref['sha256']:
                raise ValueError('original content')
        return path, value
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise service.DomainError('同帧画面登记缺失、损坏或原片绑定已变化', 409) from error


def shape(groups):
    if not isinstance(groups, list) or len(groups) > 1:
        raise service.DomainError('当前同帧净版仅支持G001剧情组', 422)
    for row in groups:
        fields = {'group_id', 'variant_id', 'original_sha256', 'variant_sha256', 'source_start', 'source_end'}
        if (not isinstance(row, dict) or set(row) != fields or row.get('group_id') != 'G001' or
                any(not _hex(row.get(k)) for k in ('variant_id', 'original_sha256', 'variant_sha256')) or
                any(type(row.get(k)) not in (float, int) or not math.isfinite(row[k]) for k in ('source_start', 'source_end')) or
                not 0 <= row['source_start'] < row['source_end'] <= 600):
            raise service.DomainError('剧情组净版绑定格式无效', 422)


def present(identifier, product_id, rows, base):
    shape(rows)
    groups = {g['id']: g for g in base.get('master_structure', {}).get('picture_groups', [])}
    result = []
    for row in rows:
        group = groups.get(row['group_id'])
        if (not group or group.get('mode') != 'locked' or
                row['source_start'] != group['reference_start'] or row['source_end'] != group['reference_end'] or
                row['original_sha256'] != base['reference']['sha256']):
            raise service.DomainError('剧情组或原片区间已变化，请重新核对净版绑定', 409)
        _, value = resolve(identifier, product_id, row['variant_id'], verify_original=True)
        if (value['variant_sha256'] != row['variant_sha256'] or
                value['original_sha256'] != row['original_sha256'] or
                row['source_end'] > min(value['original_duration'], value['variant_duration'])):
            raise service.DomainError('净版内容或可用时长已变化', 409)
        result.append({**row, 'applied': True, 'stale': False, 'available': True,
            'mapping': METHOD, 'mapping_signature': value['mapping_signature'],
            'frame_count': value['frame_count'], 'reviewed': False, 'pending_review': True,
            'url': '/api/browser/production/' + identifier + '/master/reference-variants/' + row['variant_id'] +
                   '/media?product_id=' + quote(product_id, safe='')})
    return result
