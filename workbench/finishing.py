"""Versioned local subtitle presentation and music, shared by preview and export.

This module never changes narrated copy, regenerates speech, downloads media or
marks editorial review complete. Times are absolute seconds on the master axis.
"""
import copy
import hashlib
import json
import math
import re
import shutil
import subprocess
import threading
import time
import uuid
import wave
from pathlib import Path
from urllib.parse import quote

from . import audio_timeline, master_structure, master_workspace, production, service, master_alignment
from . import finishing_audio, finishing_packaging, finishing_timing, caption_layout, voice_balance

RATE = 32000
MUSIC_ROOT = Path(r'D:\泰国BGM')
MUSIC_EXTENSIONS = {'.mp3', '.wav', '.m4a', '.aac', '.flac', '.ogg', '.opus', '.mp4', '.mov'}
DEFAULT_STYLE = {'font_size': 40, 'margin_v': 260, 'margin_l': 50, 'margin_r': 120, 'outline': 2}
DEFAULT_BGM = {'enabled': False, 'asset_id': '', 'start': 0, 'end': 0,
               'source_start': 0, 'gain_db': -12, 'ducking': True, 'fade_in': .3, 'fade_out': .5}
_DURATIONS = {}
_PREVIEW_LOCK = threading.Lock()

# Public facade: API callers need not know the product asset storage layout.
image_upload = finishing_packaging.image_upload
image_cutout = finishing_packaging.image_cutout
image_catalog = finishing_packaging.image_catalog
image_artifact = finishing_packaging.image_artifact
product_default = finishing_packaging.product_default
save_product_default = finishing_packaging.save_product_default


def digest(value):
    return hashlib.sha256(service.json_text(value).encode('utf-8')).hexdigest()


def _path(identifier):
    return production.folder(identifier) / 'finishing.json'


def _finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def _ffmpeg():
    return service.settings()['engine'] / 'tools/ffmpeg/bin/ffmpeg.exe'


def _execute(args, timeout=180, cwd=None):
    try:
        return subprocess.run([str(x) for x in args], check=True, capture_output=True,
                              cwd=cwd, timeout=timeout,
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)).stdout
    except (OSError, subprocess.SubprocessError) as error:
        # Do not send FFmpeg arguments or local paths back to the client.
        raise service.DomainError('本地音频处理未完成，请检查文件是否可播放后重试', 422) from error


def _music_files():
    root = MUSIC_ROOT.resolve()
    if not root.is_dir():
        return {}
    result = {}
    for path in root.rglob('*'):
        if not path.is_file() or path.suffix.lower() not in MUSIC_EXTENSIONS:
            continue
        try:
            source = service.safe_path(path, [root])
        except service.DomainError:
            continue  # A junction/symlink must not extend the approved directory.
        relative = source.relative_to(root).as_posix()
        key = digest(['local-music-v1', relative.casefold()])[:32]
        result[key] = source
        if len(result) >= 2000:
            break
    return result


def _music(identifier):
    if not isinstance(identifier, str) or not re.fullmatch(r'[a-f0-9]{32}', identifier):
        raise service.DomainError('配乐编号无效', 422)
    path = _music_files().get(identifier)
    if not path:
        raise service.DomainError('配乐不存在或已移出允许目录', 404)
    return path


def _duration(path):
    stat = path.stat()
    key = (str(path), stat.st_size, stat.st_mtime_ns)
    if key not in _DURATIONS:
        probe = _ffmpeg().with_name('ffprobe.exe')
        data = json.loads(_execute([probe, '-v', 'error', '-select_streams', 'a:0',
            '-show_entries', 'stream=codec_type,duration:format=duration', '-of', 'json', path], timeout=20))
        if not data.get('streams'):
            raise service.DomainError('文件没有可用音轨', 422)
        value = data['streams'][0].get('duration', data.get('format', {}).get('duration'))
        try:
            value = float(value)
        except (ValueError, TypeError):
            raise service.DomainError('配乐时长无法读取', 422)
        if not math.isfinite(value) or not 0 < value <= 86400:
            raise service.DomainError('配乐时长无效', 422)
        _DURATIONS[key] = value
    return _DURATIONS[key]


def catalog(identifier, product_id):
    production.read(identifier, product_id)
    items, unreadable = [], 0
    for key, path in sorted(_music_files().items(), key=lambda pair: pair[1].name.casefold()):
        try:
            seconds = _duration(path)
        except (service.DomainError, OSError):
            unreadable += 1
            continue
        url = f'/api/browser/production/{quote(identifier)}/finishing/bgm/{key}/audio?product_id={quote(product_id)}'
        items.append({'id': key, 'name': path.name, 'duration': seconds, 'url': url})
    return {'items': items, 'unreadable': unreadable,
            'warnings': ['仅列出授权目录中的可播放音轨；未自动判断是否含人声或广告。'] +
                        ([] if MUSIC_ROOT.is_dir() else ['配乐目录当前不可用'])}


def bgm_audio(identifier, product_id, asset_id):
    production.read(identifier, product_id)
    path = _music(asset_id)
    _duration(path)
    return path


def _master(identifier, product_id, master=None):
    production.read(identifier, product_id)
    if master is None:
        master = master_alignment.enrich(identifier, product_id, master_structure.enrich(
            identifier, product_id, master_workspace.get(identifier, product_id)))
    if master.get('production_id') != identifier or master.get('product_id') != product_id:
        raise service.DomainError('母版不属于当前产品', 409)
    audio = master.get('master_audio', {})
    total = audio.get('total_samples')
    if not audio.get('ready') or type(total) is not int or not 0 < total <= RATE * 600:
        raise service.DomainError('真实口播时轴尚未就绪，请先完成口播制作', 409)
    slots = []
    for row in master.get('timeline', []):
        if row.get('kind') != 'voice':
            continue
        segment_a, segment_b = row.get('start_sample'), row.get('end_sample')
        a = row.get('speech_start_sample', segment_a)
        b = row.get('speech_end_sample', segment_b)
        if (type(segment_a) is not int or type(segment_b) is not int or
                type(a) is not int or type(b) is not int or not segment_a <= a < b <= segment_b):
            raise service.DomainError('实际发声范围超出母版片段', 409)
        if type(a) is not int or type(b) is not int or not 0 <= a < b <= total:
            raise service.DomainError('母版口播分段时轴无效', 409)
        slots.append({'id': row['id'], 'start': a / RATE, 'end': b / RATE,
                      **{key: row.get(key, '') for key in ('zh', 'th', 'speaker')}})
    if not slots or len({s['id'] for s in slots}) != len(slots):
        raise service.DomainError('母版口播分段缺失或重复', 409)
    binding = {'document_digest': master.get('document_digest'),
               'audio_signature': master.get('audio_signature'),
               'master_signature': audio.get('signature'), 'total_samples': total}
    reasons = []
    if any(master.get(key, {}).get('stale') for key in ('master_structure', 'policy', 'alignment')) or master.get('stale'):
        reasons.append('母版文案或时轴已变化，请先更新母版')
    return master, slots, binding, reasons


def _read(identifier, product_id):
    path = _path(identifier)
    if not path.exists():
        return None
    try:
        if path.stat().st_size > 1024 * 1024:
            raise ValueError('size')
        record = json.loads(path.read_text(encoding='utf-8'))
        if record['production_id'] != identifier or record['product_id'] != product_id:
            raise service.DomainError('字幕配乐记录不属于当前产品', 409)
        if record.get('schema') != 1 or type(record.get('revision')) is not int or record['revision'] < 1:
            raise ValueError('schema')
        if record.get('record_hash') != digest({k: v for k, v in record.items() if k != 'record_hash'}):
            raise ValueError('hash')
        return record
    except service.DomainError:
        raise
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise service.DomainError('字幕配乐记录损坏，请从历史记录恢复，不能自动覆盖', 409) from error


def _normal_text(text):
    return re.sub(r'\s+', '', text)


def _validate(captions, style, bgm, slots, duration, verify_music=True, allow_line_reflow=False):
    if not isinstance(captions, list) or not 1 <= len(captions) <= 1000:
        raise service.DomainError('字幕需要1至1000条', 422)
    index = {slot['id']: slot for slot in slots}
    result, previous = [], -1
    covered = set()
    for cue in captions:
        if not isinstance(cue, dict) or set(cue) - {'id', 'slot_id', 'start', 'end', 'text'}:
            raise service.DomainError('字幕字段无效', 422)
        slot, a, b, text = index.get(cue.get('slot_id')), cue.get('start'), cue.get('end'), cue.get('text')
        # Previously persisted seven-decimal times can land 0.00000005 seconds
        # below an odd 32 kHz sample boundary. Tolerate only that serialization
        # scale (far less than one sample), then snap back to the exact boundary.
        epsilon = 1e-7
        if (not slot or not _finite(a) or not _finite(b) or
                not slot['start'] - epsilon <= a < b <= slot['end'] + epsilon):
            raise service.DomainError('字幕时间必须位于对应口播段内，且结束晚于开始', 422)
        if abs(a - slot['start']) <= epsilon:
            a = slot['start']
        if abs(b - slot['end']) <= epsilon:
            b = slot['end']
        if a < previous - 1e-7 or round(b * 1000) <= round(a * 1000):
            raise service.DomainError('字幕不能重叠、倒序或短于可表示的毫秒', 422)
        if (not isinstance(text, str) or not text.strip() or len(text) > 2000 or
                any(ord(c) < 32 and c not in '\r\n\t' for c in text)):
            raise service.DomainError('字幕正文为空、过长或含控制字符', 422)
        clean = text.replace('\r\n', '\n').replace('\r', '\n').replace('\t', ' ').strip()
        if not allow_line_reflow and ('\n\n' in clean or len(clean.splitlines()) > 2):
            raise service.DomainError('每条字幕最多两行；较长内容请拆分字幕并指定实际时间', 422)
        previous = b
        covered.add(slot['id'])
        result.append({'slot_id': slot['id'],
                       'start': a if a == slot['start'] else round(a, 7),
                       'end': b if b == slot['end'] else round(b, 7), 'text': clean})
    if covered != set(index):
        raise service.DomainError('每个口播段都需保留至少一条字幕，避免漏句', 422)
    if not isinstance(style, dict) or set(style) - set(DEFAULT_STYLE):
        raise service.DomainError('字幕样式字段无效', 422)
    style = DEFAULT_STYLE | style
    for key, low, high in [('font_size', 24, 64), ('margin_v', 120, 620),
                           ('margin_l', 20, 180), ('margin_r', 20, 180), ('outline', 1, 5)]:
        if not _finite(style[key]) or not low <= style[key] <= high:
            raise service.DomainError('字幕样式超出允许范围：' + key, 422)
    if not isinstance(bgm, dict) or set(bgm) - set(DEFAULT_BGM):
        raise service.DomainError('配乐设置字段无效', 422)
    bgm = DEFAULT_BGM | bgm
    if type(bgm['enabled']) is not bool or type(bgm['ducking']) is not bool:
        raise service.DomainError('配乐开关格式无效', 422)
    for key in ('start', 'end', 'source_start', 'gain_db', 'fade_in', 'fade_out'):
        if not _finite(bgm[key]):
            raise service.DomainError('配乐参数必须为有限数值', 422)
    if (not -36 <= bgm['gain_db'] <= 0 or not 0 <= bgm['fade_in'] <= 5 or
            not 0 <= bgm['fade_out'] <= 5 or bgm['source_start'] < 0 or
            bgm['start'] < 0 or bgm['end'] < 0):
        raise service.DomainError('配乐音量或区间无效', 422)
    if bgm['enabled']:
        span = bgm['end'] - bgm['start']
        if not 0 <= bgm['start'] < bgm['end'] <= duration + 1e-7:
            raise service.DomainError('配乐区间超出当前母版，请调整区间后保存', 422)
        if bgm['fade_in'] + bgm['fade_out'] > span + 1e-7:
            raise service.DomainError('配乐淡入淡出不能超过选中时长', 422)
        if verify_music and bgm['source_start'] + span > _duration(_music(bgm['asset_id'])) + 1e-7:
            raise service.DomainError('配乐源片段不足，不能自动循环补长', 422)
    elif not isinstance(bgm['asset_id'], str) or (bgm['asset_id'] and not re.fullmatch(r'[a-f0-9]{32}', bgm['asset_id'])):
        raise service.DomainError('配乐编号无效', 422)
    return result, style, bgm


def wrap_captions(identifier, product_id, payload):
    """Reflow the caller's current draft without saving or touching narration."""
    if (not isinstance(payload, dict) or
            set(payload) - {'revision', 'master_signature', 'captions', 'style'}):
        raise service.DomainError('字幕批量换行字段无效', 422)
    with production.LOCK:
        master, slots, binding, reasons = _master(identifier, product_id)
        record = _read(identifier, product_id)
        revision = record['revision'] if record else 0
        if type(payload.get('revision')) is not int or payload['revision'] != revision:
            raise service.DomainError('字幕已在其他页面更新，请刷新后再换行', 409)
        if payload.get('master_signature') != digest(binding) or reasons:
            raise service.DomainError('母版时轴已变化，请刷新后核对', 409)
        _, style, _ = _validate(payload.get('captions'), payload.get('style'), DEFAULT_BGM,
                                slots, binding['total_samples'] / RATE, allow_line_reflow=True)
        package = (record or {}).get('packaging', {})
    result = caption_layout.reflow_batch(payload['captions'], style, packaging=package.get('enabled', False))
    with production.LOCK:
        latest = _read(identifier, product_id)
        latest_revision = latest['revision'] if latest else 0
        if latest_revision != revision or _master(identifier, product_id)[2] != binding:
            raise service.DomainError('换行期间字幕或母版已更新，请刷新后重试', 409)
    return result


def _warnings(captions, slots):
    messages = []
    for slot in slots:
        text = ''.join(c['text'] for c in captions if c['slot_id'] == slot['id'])
        if _normal_text(text) != _normal_text(slot['th']):
            messages.append(slot['id'] + ' 展示字幕与已配音原稿不同；保存字幕不会修改口播，请核对听感和含义。')
    messages.append('字幕按已保存口播时轴显示；手动拆分需要真实气口时刻，不以平均时长代替对齐。')
    return messages


def get(identifier, product_id, include_music=True, master=None):
    master, slots, binding, reasons = _master(identifier, product_id, master)
    record = _read(identifier, product_id)
    captions = (copy.deepcopy(record['captions']) if record else
                [{'slot_id': s['id'], 'start': s['start'], 'end': s['end'], 'text': s['th']} for s in slots])
    style = copy.deepcopy(record['style']) if record else dict(DEFAULT_STYLE)
    bgm = copy.deepcopy(record['bgm']) if record else dict(DEFAULT_BGM)
    bgm_segments = copy.deepcopy((record or {}).get('bgm_segments'))
    effects = copy.deepcopy((record or {}).get('effects', []))
    inherited = finishing_packaging.inherit(identifier, product_id, master, slots) if record is None else None
    if inherited:
        style = inherited['style']
    package = copy.deepcopy((record or {}).get('packaging') or (inherited or {}).get('packaging') or
                            finishing_packaging.defaults(identifier, product_id, master, slots))
    resolved = None
    package_hashes = copy.deepcopy((record or {}).get('packaging_image_hashes', {}))
    try:
        package, resolved = finishing_packaging.validate(package, identifier, product_id, master, slots, style)
        actual_hashes = {image['id']: image['sha256'] for image in resolved['images']}
        if record and record.get('packaging') and actual_hashes != package_hashes:
            reasons.append('商品原图版本已变化，请重新选择并保存包装')
        if not record:
            package_hashes = actual_hashes
    except service.DomainError as error:
        reasons.append(str(error))
    if record and record['binding'] != binding:
        reasons.append('口播或文案版本已变化；原字幕和配乐仍保留，请重新对齐并核对')
    if record and record.get('needs_review'):
        reasons.append('已保留人工字幕并迁移到新时轴，请核对实际气口后保存确认')
    music_sha = record.get('bgm_sha256') if record else None
    if bgm['enabled'] and bgm_segments is None:
        if not 0 <= bgm['start'] < bgm['end'] <= binding['total_samples'] / RATE + 1e-7:
            reasons.append('已保留的配乐区间超出当前母版，请调整结束位置后保存；没有自动裁剪')
        try:
            if not music_sha or service.file_hash(_music(bgm['asset_id'])) != music_sha:
                reasons.append('选中配乐源文件已变化，请试听并重新保存选择')
        except (service.DomainError, OSError):
            reasons.append('选中配乐当前不可读取，原设置仍保留，请重新选择')
    warnings = _warnings(captions, slots)
    display = {'captions': copy.deepcopy(captions), 'version': caption_layout.VERSION, 'warnings': []}
    try:
        display = caption_layout.prepare(captions, style, packaging=package.get('enabled', False))
        if resolved is not None:
            finishing_packaging.validate_caption_overlap(display, resolved, package)
    except service.DomainError as error:
        reasons.append(str(error))
    warnings += display['warnings']
    saved_binding = record['binding'] if record else binding
    effective = {'binding': saved_binding, 'captions': captions, 'style': style, 'bgm': bgm, 'bgm_sha256': music_sha}
    balance_fields = {}
    if record and 'voice_balance' in record:
        balance_fields['voice_balance'] = voice_balance.validate(record['voice_balance'])
        if balance_fields['voice_balance']['enabled']:
            balance_fields.update(voice_balance_source_sha256=record.get('voice_balance_source_sha256'),
                                  voice_balance_segments=copy.deepcopy(record.get('voice_balance_segments')))
            try:
                actual_source = voice_balance.source_hash(_audio_source(identifier, product_id, master), binding['total_samples'])
                if actual_source != balance_fields['voice_balance_source_sha256']:
                    reasons.append('均衡口播来源已变化，请核对后重新保存设置')
                if voice_balance.segments(slots, binding['total_samples']) != balance_fields['voice_balance_segments']:
                    reasons.append('均衡口播段落已变化，请按新母版重新保存设置')
            except (service.DomainError, OSError) as error:
                reasons.append(str(error) if isinstance(error, service.DomainError) else '均衡口播源当前不可读取')
    elif inherited and 'voice_balance' in inherited:
        balance_fields['voice_balance'] = voice_balance.validate(inherited['voice_balance'])
        if balance_fields['voice_balance']['enabled']:
            try:
                balance_fields['voice_balance_source_sha256'] = voice_balance.source_hash(
                    _audio_source(identifier, product_id, master), binding['total_samples'])
                balance_fields['voice_balance_segments'] = voice_balance.segments(slots, binding['total_samples'])
            except (service.DomainError, OSError) as error:
                reasons.append(str(error) if isinstance(error, service.DomainError) else '均衡口播源当前不可读取')
    effective.update(balance_fields)
    effective['caption_renderer'] = {'version': caption_layout.VERSION, 'font_sha256': display.get('font_sha256'),
                                     'texts': [c['text'] for c in display['captions']]}
    if bgm_segments is not None or effects:
        effective.update(bgm_segments=bgm_segments, effects=effects)
        reasons += finishing_audio.stale_reasons(effective, binding['total_samples'] / RATE)
        reasons += finishing_timing.stale_reasons(bgm_segments, identifier, product_id, slots)
    if (record or {}).get('packaging') or inherited:
        effective.update(packaging=package, packaging_image_hashes=package_hashes)
    if package.get('enabled'):
        from . import packaging_render, voiced_render
        effective['packaging_renderer'] = {'version': packaging_render.RENDER_VERSION,
                                           'font_sha256': voiced_render.thai_font()['sha256']}
    return {'production_id': identifier, 'product_id': product_id,
            'revision': record['revision'] if record else 0, 'saved': bool(record),
            'signature': digest(effective), 'master_signature': digest(binding),
            'binding': saved_binding, 'current_binding': binding, 'stale': bool(reasons),
            'reasons': reasons, 'needs_review': bool(record and record.get('needs_review')),
            'duration': binding['total_samples'] / RATE, 'slots': slots,
            'captions': captions, 'style': style, 'bgm': bgm, 'bgm_sha256': music_sha,
            'display_captions': display['captions'], 'caption_layout_version': display['version'],
            'caption_font_sha256': display.get('font_sha256'), 'caption_warnings': display['warnings'],
            'music': catalog(identifier, product_id)['items'] if include_music else [],
            'bgm_segments': bgm_segments, 'effects': effects,
            'packaging': package, 'packaging_resolved': resolved,
            'packaging_image_hashes': package_hashes,
            'images': finishing_packaging.image_catalog(identifier, product_id)['items'],
            'inherited_from': (inherited or {}).get('inherited_from'),
            'voice_balance_default': {'enabled': True, 'method': voice_balance.VERSION},
            **balance_fields, 'warnings': warnings}


def save(identifier, product_id, payload):
    with production.LOCK:
        if not isinstance(payload, dict) or set(payload) - {'revision', 'master_signature', 'captions', 'style', 'bgm', 'rebuild', 'bgm_segments', 'effects', 'packaging', 'voice_balance'}:
            raise service.DomainError('字幕配乐保存字段无效', 422)
        current = get(identifier, product_id, include_music=False)
        if type(payload.get('revision')) is not int or payload['revision'] != current['revision']:
            raise service.DomainError('字幕配乐已在其他页面更新，请刷新后再保存', 409)
        if payload.get('master_signature') != current['master_signature']:
            raise service.DomainError('母版时轴已变化，请刷新后核对', 409)
        if type(payload.get('rebuild', False)) is not bool:
            raise service.DomainError('重建标记无效', 422)
        previous = _read(identifier, product_id)
        balance_fields = {}
        if 'voice_balance' in payload or 'voice_balance' in current:
            balance_fields['voice_balance'] = voice_balance.validate(payload.get('voice_balance', current.get('voice_balance')))
            if balance_fields['voice_balance']['enabled']:
                balance_master = _master(identifier, product_id)[0]
                balance_fields['voice_balance_source_sha256'] = voice_balance.source_hash(_audio_source(identifier, product_id, balance_master), current['current_binding']['total_samples'])
                balance_fields['voice_balance_segments'] = voice_balance.segments(current['slots'], current['current_binding']['total_samples'])
        needs_review = False
        new_segments = copy.deepcopy(payload.get('bgm_segments', current['bgm_segments']))
        new_effects = copy.deepcopy(payload.get('effects', current['effects']))
        if payload.get('rebuild'):
            old_slots = {s['id']: s for s in (previous or {}).get('slots', current['slots'])}
            new_slots = {s['id']: s for s in current['slots']}
            cues = []
            for cue in current['captions']:
                old, new = old_slots.get(cue['slot_id']), new_slots.get(cue['slot_id'])
                if old is None or new is None:
                    raise service.DomainError('文案分段编号已变化；原字幕保留，请手动匹配对应段落', 409)
                ratio = (new['end'] - new['start']) / (old['end'] - old['start'])
                cues.append(cue | {k: new['start'] + (cue[k] - old['start']) * ratio for k in ('start', 'end')})
            present = {c['slot_id'] for c in cues}
            cues.extend({'slot_id': s['id'], 'start': s['start'], 'end': s['end'], 'text': s['th']}
                        for s in current['slots'] if s['id'] not in present)
            cues.sort(key=lambda c: c['start'])
            # Rebuilding the caption axis must remain possible even when the
            # old music range now exceeds a shorter master. Preserve that range
            # visibly for correction; never trim or silently disable it.
            captions, style, bgm = _validate(cues, current['style'], current['bgm'] | {'enabled': False},
                                             current['slots'], current['duration'])
            bgm['enabled'] = current['bgm']['enabled']
            needs_review = True
            # Explicitly bound music follows this framework's unchanged covered
            # clauses only on this user-requested rebuild. Absolute legacy beds
            # keep their old behavior. The submitted draft can fix a fade or
            # detach/remove a binding before retrying a rejected rebuild.
            if finishing_timing.has_bindings(current['bgm_segments']) or finishing_timing.has_bindings(new_segments):
                new_segments = finishing_timing.prepare(new_segments, identifier, product_id, current['slots'], rebuild=True)
                extended = finishing_audio.validate(bgm, new_segments, new_effects, current['slots'], current['duration'])
                new_segments, new_effects = extended['bgm_segments'], extended['effects']
            else:
                new_segments = current['bgm_segments']
                new_effects = current['effects']
            package = current['packaging']
            package_hashes = current['packaging_image_hashes']
        else:
            legacy = copy.deepcopy(payload.get('bgm'))
            if new_segments is not None and isinstance(legacy, dict):
                legacy['enabled'] = False
            captions, style, bgm = _validate(payload.get('captions'), payload.get('style'), legacy,
                                             current['slots'], current['duration'])
            if new_segments is not None:
                # Keep the legacy choice for compatibility, but explicit music
                # segments (including []) are the sole music authority.
                bgm['enabled'] = payload['bgm'].get('enabled', False)
            new_segments = finishing_timing.prepare(new_segments, identifier, product_id, current['slots'])
            extended = finishing_audio.validate(bgm, new_segments, new_effects, current['slots'], current['duration'])
            new_segments, new_effects = extended['bgm_segments'], extended['effects']
            package, resolved = finishing_packaging.validate(payload.get('packaging', current['packaging']),
                identifier, product_id, _master(identifier, product_id)[0], current['slots'], style)
            package_hashes = {image['id']: image['sha256'] for image in resolved['images']}
            display = caption_layout.prepare(captions, style, packaging=package.get('enabled', False))
            finishing_packaging.validate_caption_overlap(display, resolved, package)
        # Recheck the base after potentially slow media probing, under the owner lock.
        if get(identifier, product_id, include_music=False)['master_signature'] != current['master_signature']:
            raise service.DomainError('保存期间口播时轴变化，请刷新后重试', 409)
        if voice_balance.enabled(balance_fields.get('voice_balance')) and voice_balance.source_hash(
                _audio_source(identifier, product_id, balance_master), current['current_binding']['total_samples']) != balance_fields['voice_balance_source_sha256']:
            raise service.DomainError('保存期间口播来源变化，请刷新后重试', 409)
        record = {'schema': 1, 'production_id': identifier, 'product_id': product_id,
                  'revision': current['revision'] + 1, 'binding': current['current_binding'],
                  'slots': current['slots'], 'captions': captions, 'style': style, 'bgm': bgm,
                  'bgm_sha256': (current['bgm_sha256'] if payload.get('rebuild') or new_segments is not None else
                                 service.file_hash(_music(bgm['asset_id'])) if bgm['enabled'] else None),
                  'needs_review': needs_review, 'updated': time.time()}
        record.update(balance_fields)
        if new_segments is not None or new_effects or (previous and ('bgm_segments' in previous or 'effects' in previous)):
            record.update(bgm_segments=new_segments, effects=new_effects)
        if 'packaging' in payload or (previous and 'packaging' in previous) or current.get('inherited_from'):
            record.update(packaging=package, packaging_image_hashes=package_hashes)
        record['record_hash'] = digest(record)
        if previous:
            history = production.folder(identifier) / 'finishing-history' / (str(previous['revision']) + '-' + previous['record_hash'][:16] + '.json')
            if not history.exists():
                service.atomic_json(history, previous)
        service.atomic_json(_path(identifier), record)
        return get(identifier, product_id, include_music=False)


def _srt_time(seconds):
    value = round(seconds * 1000)
    return f'{value//3600000:02}:{value//60000%60:02}:{value//1000%60:02},{value%1000:03}'


def srt_text(cues):
    return '\n\n'.join(f'{i}\n{_srt_time(c["start"])} --> {_srt_time(c["end"])}\n{c["text"]}'
                        for i, c in enumerate(cues, 1)) + '\n'


def _ready(value):
    if value['stale']:
        raise service.DomainError('字幕配乐需重新核对：' + '；'.join(value['reasons']), 409)
    legacy = value['bgm'] if value.get('bgm_segments') is None else value['bgm'] | {'enabled': False}
    _validate(value['captions'], value['style'], legacy, value['slots'], value['duration'])


def subtitle(identifier, product_id, lang):
    if lang not in ('zh', 'th'):
        raise service.DomainError('字幕语言无效', 422)
    value = get(identifier, product_id, include_music=False)
    _ready(value)
    cues = value['display_captions'] if lang == 'th' else [
        {'start': s['start'], 'end': s['end'], 'text': s['zh']} for s in value['slots']]
    return srt_text(cues)


def render_config(identifier, product_id, master):
    """Absent records preserve old signatures and exact rendering behavior."""
    if not _path(identifier).exists():
        return None
    value = get(identifier, product_id, include_music=False, master=master)
    _ready(value)
    return {k: copy.deepcopy(value[k]) for k in ('production_id', 'product_id', 'signature', 'binding', 'captions', 'style', 'bgm', 'bgm_sha256',
            'display_captions', 'caption_layout_version', 'caption_font_sha256',
            'bgm_segments', 'effects', 'packaging', 'packaging_resolved', 'packaging_image_hashes', 'warnings',
            'voice_balance', 'voice_balance_source_sha256', 'voice_balance_segments') if k in value}


def freeze(root, value, slots):
    """Write only into a new/versioned export or preview directory."""
    # Recheck bound intervals against the exact frozen slots before writing any
    # artifacts. Reading/rendering never resolves them onto a different axis.
    finishing_timing.prepare(value.get('bgm_segments'), value.get('production_id'), value.get('product_id'),
                             slots, allow_requests=False)
    frozen = copy.deepcopy(value)
    frozen['slots'] = slots
    names = ['finishing.json', 'th.srt', 'zh.srt']
    extra_hashes = {}
    (root / 'th.srt').write_text(srt_text(value.get('display_captions', value['captions'])), encoding='utf-8')
    (root / 'zh.srt').write_text(srt_text([{'start': s.get('start', s.get('start_sample', 0) / RATE),
        'end': s.get('end', s.get('end_sample', 0) / RATE), 'text': s['zh']} for s in slots]), encoding='utf-8')
    if voice_balance.enabled(value.get('voice_balance')):
        balance_fields, balance_hashes = voice_balance.freeze(root, value, slots, _ffmpeg())
        frozen.update(balance_fields)
        extra_hashes.update(balance_hashes)
    if value.get('bgm_segments') is not None or value.get('effects') or voice_balance.enabled(value.get('voice_balance')):
        audio_fields, audio_hashes = finishing_audio.freeze(root, frozen)
        frozen.update(audio_fields)
        extra_hashes.update(audio_hashes)
    elif value['bgm']['enabled']:
        source = _music(value['bgm']['asset_id'])
        expected = service.file_hash(source)
        if value.get('bgm_sha256') != expected:
            raise service.DomainError('配乐源文件已变化，请重新保存后导出', 409)
        target = root / ('bgm-source' + source.suffix.lower())
        shutil.copyfile(source, target)
        if service.file_hash(target) != expected or service.file_hash(source) != expected:
            raise service.DomainError('冻结配乐时源文件已变化，请重试', 409)
        frozen['bgm_file'], frozen['bgm_sha256'] = target.name, expected
        names.append(target.name)
    if value.get('packaging', {}).get('enabled'):
        package, image_hashes = finishing_packaging.freeze(root, value)
        frozen['packaging'] = package
        extra_hashes.update(image_hashes)
    service.atomic_json(root / 'finishing.json', frozen)
    return frozen, {name: service.file_hash(root / name) for name in names} | extra_hashes


def mix_audio(root, finishing, total_samples, ffmpeg, execute=None):
    """Exact-length derived mix; narration source is never overwritten."""
    if finishing.get('bgm_segments') is not None or finishing.get('effects') or voice_balance.enabled(finishing.get('voice_balance')):
        return finishing_audio.mix_audio(root, finishing, total_samples, ffmpeg, execute)
    source, output = root / 'voiceover.wav', root / 'mixed-audio.wav'
    if not finishing['bgm']['enabled']:
        shutil.copyfile(source, output)
        with wave.open(str(output), 'rb') as stream:
            if (stream.getnframes(), stream.getframerate(), stream.getnchannels(), stream.getsampwidth()) != (total_samples, RATE, 1, 2):
                raise service.DomainError('试听口播与母版采样不一致', 409)
        return output
    bgm = finishing['bgm']
    name = finishing.get('bgm_file', '')
    if not re.fullmatch(r'bgm-source\.[a-z0-9]+', name):
        raise service.DomainError('冻结配乐文件名无效', 409)
    music = root / name
    if service.file_hash(music) != finishing.get('bgm_sha256'):
        raise service.DomainError('冻结配乐内容变化', 409)
    span = bgm['end'] - bgm['start']
    delay = round(bgm['start'] * RATE)
    chain = (f'[0:a]aresample={RATE},aformat=channel_layouts=mono,loudnorm=I=-16:TP=-1.5:LRA=11,'
             f'aresample={RATE},apad,atrim=end_sample={total_samples},asetpts=N/SR/TB,asplit=2[voice][key];'
             f'[1:a]atrim=start={bgm["source_start"]:.7f}:duration={span:.7f},asetpts=PTS-STARTPTS,'
             f'aresample={RATE},aformat=channel_layouts=mono,loudnorm=I=-23:TP=-3:LRA=9,aresample={RATE},'
             f'volume={bgm["gain_db"]}dB,afade=t=in:st=0:d={bgm["fade_in"]},'
             f'afade=t=out:st={max(0, span-bgm["fade_out"]):.7f}:d={bgm["fade_out"]},'
             f'adelay={delay}S:all=1,apad,atrim=end_sample={total_samples}[music];')
    if bgm['ducking']:
        chain += '[music][key]sidechaincompress=threshold=0.025:ratio=8:attack=20:release=280[bed];'
    else:
        chain += '[key]anullsink;[music]anull[bed];'
    chain += (f'[voice][bed]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.891:level=0:latency=1,'
              f'aresample={RATE},apad,atrim=end_sample={total_samples},asetpts=N/SR/TB[out]')
    args = [str(ffmpeg), '-hide_banner', '-loglevel', 'error', '-nostdin', '-y', '-i', str(source), '-i', str(music),
            '-filter_complex', chain, '-map', '[out]', '-c:a', 'pcm_s16le', '-ar', str(RATE), '-ac', '1', str(output)]
    (execute or _execute)(args)
    with wave.open(str(output), 'rb') as stream:
        if (stream.getnframes(), stream.getframerate(), stream.getnchannels(), stream.getsampwidth()) != (total_samples, RATE, 1, 2):
            raise service.DomainError('混音时长与母版采样不一致', 409)
    return output


def _audio_source(identifier, product_id, master):
    if master.get('master_structure', {}).get('picture_groups') or master.get('master_structure', {}).get('insertions'):
        return master_structure.artifact(identifier, product_id, master['master_audio']['signature'], 'master-preview.wav')
    _, root, _, signature = audio_timeline.load(identifier, product_id)
    if signature != master['audio_signature']:
        raise service.DomainError('口播版本变化，请刷新后重试', 409)
    return root / 'voiceover.wav'


def preview(identifier, product_id, payload):
    if not isinstance(payload, dict) or set(payload) - {'revision', 'signature'}:
        raise service.DomainError('试听请求字段无效', 422)
    if type(payload.get('revision')) is not int or not isinstance(payload.get('signature'), str):
        raise service.DomainError('试听需要已保存的版本与配置签名', 422)
    with _PREVIEW_LOCK:
        with production.LOCK:
            master, _, _, _ = _master(identifier, product_id)
            value = get(identifier, product_id, include_music=False, master=master)
            _ready(value)
            if (payload.get('revision'), payload.get('signature')) != (value['revision'], value['signature']):
                raise service.DomainError('配置已变化，请保存后重新试听', 409)
            preview_id = value['signature'][:32]
            root = production.folder(identifier) / 'finishing-previews' / preview_id
            state_path = root / 'status.json'
            if state_path.exists():
                state = json.loads(state_path.read_text(encoding='utf-8'))
                if state.get('sha256') and (root / 'mixed-audio.wav').is_file() and service.file_hash(root / 'mixed-audio.wav') == state['sha256']:
                    return state
            root.mkdir(parents=True, exist_ok=True)
            source = _audio_source(identifier, product_id, master)
            expected = service.file_hash(source)
            shutil.copyfile(source, root / 'voiceover.wav')
            if service.file_hash(root / 'voiceover.wav') != expected:
                raise service.DomainError('冻结试听口播时内容变化，请重试', 409)
            frozen, _ = freeze(root, value, value['slots'])
        output = mix_audio(root, frozen, value['current_binding']['total_samples'], _ffmpeg())
        with production.LOCK:
            if get(identifier, product_id, include_music=False)['signature'] != value['signature']:
                raise service.DomainError('生成试听期间配置变化，请按最新保存设置重新试听', 409)
            state = {'preview_id': preview_id, 'signature': value['signature'], 'duration': value['duration'],
                     'sha256': service.file_hash(output), 'url': f'/api/browser/production/{quote(identifier)}/finishing/preview/{preview_id}/audio?product_id={quote(product_id)}',
                     'message': '本地混音试听；字幕与贴图不包含在此音轨中'}
            service.atomic_json(state_path, state)
            return state


def preview_artifact(identifier, product_id, preview_id):
    production.read(identifier, product_id)
    if not re.fullmatch(r'[a-f0-9]{32}', preview_id):
        raise service.DomainError('试听编号无效', 422)
    root = production.folder(identifier) / 'finishing-previews' / preview_id
    try:
        state = json.loads((root / 'status.json').read_text(encoding='utf-8'))
        source = root / 'mixed-audio.wav'
        if service.file_hash(source) != state['sha256']:
            raise ValueError('hash')
        return source
    except (OSError, KeyError, ValueError) as error:
        raise service.DomainError('试听文件不存在或已变化，请重新生成', 404) from error
