"""Owned candidate TTS auditions, isolated from formal narration and text.

Only generate may invoke the existing paid preview service. No endpoint here
accepts a candidate, adopts audio, edits production, or regenerates other rows.
"""
import hashlib
import json
import math
import re
import shutil
import threading
import time
import uuid
from urllib.parse import quote

from . import alignment_review as review
from . import audio_timeline, master_alignment, material_plan, minimax_audio, production, service

VERSION = 'candidate-audio-audition-v1'
LOCK = threading.Lock()
MAX_MANIFEST_BYTES = 65_536
BODY_KEYS = {'plan_id', 'document_digest', 'candidate_id', 'revision'}


def _hash(value):
    return hashlib.sha256(service.json_text(value).encode('utf-8')).hexdigest()


def _hex(value, length=64):
    return isinstance(value, str) and re.fullmatch('[a-f0-9]{' + str(length) + '}', value)


def _validate(body, actor):
    if not isinstance(body, dict) or set(body) != BODY_KEYS:
        raise service.DomainError('候选试听请求字段无效，请刷新当前候选。', 422)
    if (not _hex(body.get('plan_id')) or not _hex(body.get('document_digest'))
            or not _hex(body.get('candidate_id'), 32) or type(body.get('revision')) is not int
            or body['revision'] < 1):
        raise service.DomainError('候选试听版本无效，请刷新当前候选。', 422)
    if not isinstance(actor, str) or not 1 <= len(actor.strip()) <= 200:
        raise service.DomainError('候选试听操作人无效。', 422)


def _directory(identifier, slot_id, audio_id):
    if not isinstance(slot_id, str) or not re.fullmatch(r'S\d{3}', slot_id) or not _hex(audio_id):
        raise service.DomainError('候选试听文件编号无效。', 404)
    root = production.folder(identifier)
    return service.safe_path(root / 'candidate-audio' / slot_id / audio_id[:24], [root])


def _snapshot(identifier, product_id, slot_id, body=None):
    """Call under production.LOCK; read current bindings without modifying them."""
    state = production.read(identifier, product_id)
    if not isinstance(slot_id, str) or not re.fullmatch(r'S\d{3}', slot_id):
        raise service.DomainError('候选片段编号无效。', 422)
    if not 0 <= int(slot_id[1:]) - 1 < len(state['document']['segments']):
        raise service.DomainError('候选片段不属于当前母版。', 404)
    store = review._store(identifier, product_id)
    candidate = review._latest(store, slot_id)
    if not candidate:
        if body is None: return None
        raise service.DomainError('本段尚无精简候选。', 404)
    if body is None:
        path = review._path(identifier, master_alignment.PLAN_NAME)
        plan_value = review._read(path) if path.is_file() else {}
        body = {'plan_id': plan_value.get('plan_id'), 'document_digest': material_plan.fingerprint(state['document']),
                'candidate_id': candidate['candidate_id'], 'revision': candidate['revision']}
    source, plan, digest = review._target(identifier, product_id, slot_id, body)
    if candidate['candidate_id'] != body.get('candidate_id') or candidate['revision'] != body.get('revision'):
        raise service.DomainError('候选版本已变化，请刷新后试听。', 409)
    if review._candidate_view(candidate, plan, digest, source)['stale']:
        raise service.DomainError('候选依据的文案、口播或原片已变化，请先核对当前候选。', 409)
    if candidate.get('status') not in ('pending', 'accepted'):
        raise service.DomainError('已拒绝的候选不能生成试听，请先保存新的候选。', 409)
    facts = review._line_clarifications(store, slot_id, source)
    if review._guarded_changes(source, candidate['zh'], candidate['th'], product_id, facts):
        raise service.DomainError('候选的品牌、数字、产品用词或优惠条件尚未通过校验，请先修正。', 409)
    text = candidate['th']
    if not isinstance(text, str) or not text.strip() or len(text) > 180:
        raise service.DomainError('候选试听支持完整的1–180字泰文；超过180字请先精简，不会截断配音。', 422)
    speaker = next(iter(production.speaker_map({'segments': [source]})))
    voice = state.get('voices', {}).get(speaker)
    if not isinstance(voice, str) or not voice.strip() or len(voice) > 200:
        raise service.DomainError('本句角色尚未安排有效音色，请先保存音色安排。', 409)
    if not minimax_audio.configured():
        raise service.DomainError('当前配音连接尚未配置；候选和正式口播保持不变。', 409)
    voice = voice.strip()
    row = next(row for row in plan['slots'] if row['id'] == slot_id)
    start, end = row.get('speech_source_start'), row.get('speech_source_end')
    if (type(start) not in (int, float) or type(end) not in (int, float)
            or not math.isfinite(start) or not math.isfinite(end) or end <= start):
        raise service.DomainError('本句原片对白窗口尚未就绪，不能计算候选对齐。', 409)
    binding = {'production_id': identifier, 'product_id': product_id, 'slot_id': slot_id,
        'candidate_id': candidate['candidate_id'], 'revision': candidate['revision'],
        'document_digest': digest, 'source_line_digest': candidate['source_line_digest'],
        'source_signature': plan['source_signature'], 'reference': plan.get('reference'),
        'slot_binding': review._slot_binding(plan, slot_id), 'speaker': speaker, 'voice': voice,
        'voice_revision': state.get('voice_revision', 0), 'account_scope': minimax_audio.cache_scope(),
        'text': text, 'model': 'speech-2.8-hd', 'language': 'Thai', 'speed': 1,
        'clarifications': [fact['id'] for fact in facts]}
    return {'binding': binding, 'audio_id': _hash([VERSION, binding]), 'plan_id': plan['plan_id'],
            'source_duration_sec': end - start, 'body': dict(body)}


def _alignment(duration, source_duration):
    required = duration / source_duration
    voice = max(1.0, min(1.5, math.ceil((required - 1e-12) * 100) / 100))
    output = duration / voice
    picture = max(.8, min(1.0, source_duration / output))
    gap = max(0.0, output - source_duration / picture)
    if gap <= 1 / 32000: gap = 0.0
    return {'source_duration_sec': source_duration, 'voice_speed': voice, 'picture_speed': picture,
            'required_voice_speed': required, 'output_duration_sec': output, 'gap_sec': gap,
            'status': 'gap' if gap else 'fits'}


def _manifest(identifier, product_id, slot_id, snapshot):
    directory = _directory(identifier, slot_id, snapshot['audio_id'])
    path = service.safe_path(directory / 'manifest.json', [production.folder(identifier)])
    if not path.is_file(): return None
    try:
        if path.stat().st_size > MAX_MANIFEST_BYTES: raise ValueError('size')
        value = json.loads(path.read_text(encoding='utf-8'))
        if (value.get('version') != VERSION or value.get('audio_id') != snapshot['audio_id']
                or value.get('binding') != snapshot['binding']): raise ValueError('binding')
        audio = service.safe_path(directory / 'audio.wav', [production.folder(identifier)])
        count = audio_timeline.samples(audio)
        if (count != value['samples'] or count / 32000 != value['duration_sec']
                or service.file_hash(audio) != value['audio_sha256']): raise ValueError('audio')
        return value
    except (OSError, ValueError, KeyError, TypeError, service.DomainError) as error:
        raise service.DomainError('候选试听缓存缺失、损坏或已变化；不会自动重新扣费生成，请先核对。', 409) from error


def _public(value, snapshot, *, cached):
    binding = snapshot['binding']; identifier = binding['production_id']; product_id = binding['product_id']
    return {'status': 'ready', 'audio_id': value['audio_id'],
        'audio_url': '/api/browser/production/' + identifier + '/master/review/candidates/' + binding['slot_id']
                     + '/audio/' + value['audio_id'] + '?product_id=' + quote(product_id, safe=''),
        'candidate_id': binding['candidate_id'], 'revision': binding['revision'], 'plan_id': snapshot['plan_id'],
        'cached': bool(cached), 'duration_sec': value['duration_sec'], 'text': binding['text'],
        'voice': binding['voice'], 'speaker': binding['speaker'], 'usage_characters': value.get('usage_characters'),
        'alignment': _alignment(value['duration_sec'], snapshot['source_duration_sec']),
        'preview_only': True, 'committed': False,
        'message': '候选原声试听；对齐为未剪气口测算，倍率仅供试听比较，尚未采用到正式母版。'}


def get(identifier, product_id, slot_id):
    with production.LOCK:
        snapshot = _snapshot(identifier, product_id, slot_id)
        if snapshot is None: return {'status': 'missing', 'preview_only': True, 'committed': False}
        value = _manifest(identifier, product_id, slot_id, snapshot)
        if value is None:
            return {'status': 'missing', 'candidate_id': snapshot['binding']['candidate_id'],
                    'revision': snapshot['binding']['revision'], 'preview_only': True, 'committed': False}
        return _public(value, snapshot, cached=True)


def generate(identifier, product_id, slot_id, body, actor):
    _validate(body, actor)
    if not LOCK.acquire(blocking=False):
        raise service.DomainError('已有候选试听正在生成，请等待后再试，不会重复提交。', 409)
    try:
        # This is the same connection lock used by existing preview and settings.
        # Production readers stay unblocked while the provider is working.
        if not minimax_audio.CONNECTION_LOCK.acquire(blocking=False):
            raise service.DomainError('正在使用配音连接，请完成后再生成候选试听，不会排队重复提交。', 409)
        try:
            with production.LOCK:
                before = _snapshot(identifier, product_id, slot_id, body)
                existing = _manifest(identifier, product_id, slot_id, before)
                if existing: return _public(existing, before, cached=True)
            preview = minimax_audio.preview(before['binding']['text'], before['binding']['voice'])
            if not isinstance(preview, dict) or not _hex(preview.get('id')):
                raise service.DomainError('配音试听返回格式无效，未写入候选。', 502)
            source = minimax_audio.preview_file(preview['id'])
            count = audio_timeline.samples(source)
            if not 3200 <= count <= 120 * 32000:
                raise service.DomainError('候选试听时长需为0.1至120秒，未写入正式口播。', 422)
            digest = service.file_hash(source)
            usage = preview.get('usage_characters')
            if type(usage) not in (int, float) or not math.isfinite(usage) or usage < 0: usage = None
            with production.LOCK:
                after = _snapshot(identifier, product_id, slot_id, body)
                if after['binding'] != before['binding']:
                    raise service.DomainError('生成期间音色、账号或候选依据发生变化；已有服务缓存保留，请刷新。', 409)
                directory = _directory(identifier, slot_id, before['audio_id'])
                directory.mkdir(parents=True, exist_ok=True)
                temporary = service.safe_path(directory / (uuid.uuid4().hex + '.wav'), [production.folder(identifier)])
                try:
                    shutil.copyfile(source, temporary)
                    if service.file_hash(temporary) != digest or service.file_hash(source) != digest:
                        raise service.DomainError('复制候选音频期间内容变化，未发布试听。', 409)
                    destination = service.safe_path(directory / 'audio.wav', [production.folder(identifier)])
                    temporary.replace(destination)
                    value = {'version': VERSION, 'audio_id': before['audio_id'], 'binding': before['binding'],
                             'plan_id': before['plan_id'], 'samples': count, 'duration_sec': count / 32000,
                             'audio_sha256': digest, 'usage_characters': usage, 'created': time.time(), 'actor': actor}
                    service.atomic_json(directory / 'manifest.json', value)
                finally:
                    temporary.unlink(missing_ok=True)
                return _public(value, after, cached=preview.get('cached', False))
        finally:
            minimax_audio.CONNECTION_LOCK.release()
    finally:
        LOCK.release()


def artifact(identifier, product_id, slot_id, audio_id):
    if not _hex(audio_id): raise service.DomainError('候选试听编号无效。', 404)
    with production.LOCK:
        snapshot = _snapshot(identifier, product_id, slot_id)
        if snapshot is None or snapshot['audio_id'] != audio_id:
            raise service.DomainError('候选试听不属于当前版本，请刷新。', 409)
        if not _manifest(identifier, product_id, slot_id, snapshot):
            raise service.DomainError('候选试听尚未生成。', 404)
        return service.safe_path(_directory(identifier, slot_id, audio_id) / 'audio.wav', [production.folder(identifier)])
