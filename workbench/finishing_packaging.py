"""Product-owned original images and explicit, reusable presentation defaults.

Preset timing is relative to the current framework's product introduction. It
never copies narration, subtitles, music, or another production's absolute axis.
"""
import copy
import hashlib
import json
import math
import re
import shutil
import time
import threading
import uuid
import struct
import zlib
from pathlib import Path
from urllib.parse import quote

from . import production, service, voice_balance

TEXTS = ['กดสั่งซื้อเลย', 'ส่วนลด 50 บาท', 'ซื้อ 2 ขวด ถูกกว่าเดิม']
MAX_IMAGE_BYTES = 8 * 1024 * 1024
CUTOUT_VERSION = 'isnet-product-matte-v2'
CUTOUT_MODEL_SHA256 = '60920e99c45464f2ba57bee2ad08c919a52bbf852739e96947fbb4358c0d964a'
_CUTOUT_SESSION = None
_CUTOUT_LOCK = threading.RLock()
LAYOUT = {'width': 720, 'height': 1280,
          'top_text_rect': {'x': 36, 'y': 180, 'w': 548, 'h': 130},
          'image_rects': [{'x': 36, 'y': 820, 'w': 130, 'h': 180},
                          {'x': 176, 'y': 820, 'w': 130, 'h': 180}],
          'bottom_text_rect': {'x': 322, 'y': 830, 'w': 262, 'h': 170},
          'caption_bottom': 800}


def _f():
    from . import finishing
    return finishing


def _root(product_id):
    data = service.settings()['data']
    root = data / 'product-finishing'
    return service.safe_path(root / _f().digest(['product', product_id])[:32], [data])


def _id(value):
    return isinstance(value, str) and re.fullmatch('[a-f0-9]{32}', value)


def _finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def _image(product_id, asset_id):
    if not _id(asset_id):
        raise service.DomainError('商品图片编号无效', 422)
    root = _root(product_id)
    folder = service.safe_path(root / 'images' / asset_id, [root])
    try:
        data = json.loads(service.safe_path(folder / 'asset.json', [root]).read_text(encoding='utf-8'))
        if data.get('product_id') != product_id or data.get('id') != asset_id:
            raise ValueError('ownership')
        if data.get('file') not in ('source.png', 'source.jpg'):
            raise ValueError('filename')
        if data.get('record_hash') != _f().digest({k: v for k, v in data.items() if k != 'record_hash'}):
            raise ValueError('record')
        source = service.safe_path(folder / data['file'], [root])
        if service.file_hash(source) != data['sha256']:
            raise ValueError('content')
        return source, data
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise service.DomainError('商品图片不存在、不属于本产品或原图已变化', 409) from error


def _cutout(product_id, asset_id):
    source, original = _image(product_id, asset_id)
    folder = source.parent
    try:
        record = json.loads((folder / 'cutout.json').read_text(encoding='utf-8'))
        if (record.get('source_sha256') != original['sha256'] or record.get('algorithm') != CUTOUT_VERSION or
                record.get('record_hash') != _f().digest({k: v for k, v in record.items() if k != 'record_hash'})):
            raise ValueError('lineage')
        target = service.safe_path(folder / 'cutout.png', [folder])
        if service.file_hash(target) != record['sha256']:
            raise ValueError('content')
        return target, record
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise service.DomainError('透明商品图尚未生成或已变化，请重新去除白底', 409) from error


def _public(identifier, product_id, metadata):
    try:
        _, cutout = _cutout(product_id, metadata['id'])
        derived = {k: cutout[k] for k in ('sha256', 'width', 'height', 'source_sha256', 'algorithm', 'crop')}
        derived.update(status='ready', url=f'/api/browser/production/{quote(identifier)}/finishing/images/{metadata["id"]}?product_id={quote(product_id)}&variant=cutout')
    except service.DomainError:
        derived = {'status': 'not_prepared'}
    return {k: metadata[k] for k in ('id', 'name', 'width', 'height', 'sha256')} | {
        'url': f'/api/browser/production/{quote(identifier)}/finishing/images/{metadata["id"]}?product_id={quote(product_id)}',
        'original': True, 'cutout': derived}


def image_catalog(identifier, product_id):
    production.read(identifier, product_id)
    items, unavailable = [], 0
    root = _root(product_id) / 'images'
    if root.is_dir():
        for folder in sorted(root.iterdir()):
            if not folder.is_dir() or not _id(folder.name):
                continue
            try:
                _, metadata = _image(product_id, folder.name)
                items.append(_public(identifier, product_id, metadata))
            except service.DomainError:
                unavailable += 1
    return {'items': items, 'unavailable': unavailable,
            'warnings': ['保留上传原图；本地模型仅识别透明边界，不重绘商品。请预览后保存采用。']}


def image_artifact(identifier, product_id, asset_id, variant='original'):
    production.read(identifier, product_id)
    if variant == 'cutout':
        return _cutout(product_id, asset_id)[0]
    if variant != 'original':
        raise service.DomainError('商品图片版本无效', 422)
    return _image(product_id, asset_id)[0]


def _png_bytes(width, height, rgba):
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff)
    stride = width * 4
    pixels = b''.join(b'\0' + rgba[start:start + stride] for start in range(0, len(rgba), stride))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 6, 0, 0, 0)) +
            chunk(b'IDAT', zlib.compress(pixels)) + chunk(b'IEND', b''))


def _cutout_session():
    """Load the bundled, hash-pinned local model; never download at runtime."""
    global _CUTOUT_SESSION
    try:
        import onnxruntime as ort
        model = Path(__file__).resolve().parent.parent / 'assets' / 'models' / 'isnet-general-use.onnx'
        if not model.is_file():
            raise service.DomainError('本机抠图模型尚未安装；原图已保留，请安装模型后重试', 409)
        stamp = (str(model), model.stat().st_size, model.stat().st_mtime_ns)
        if _CUTOUT_SESSION and _CUTOUT_SESSION[0] == stamp:
            return _CUTOUT_SESSION[1]
        if service.file_hash(model) != CUTOUT_MODEL_SHA256:
            raise service.DomainError('本机抠图模型校验失败；原图已保留，请恢复模型后重试', 409)
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        # Product uploads are occasional. Return large inference buffers after
        # each call rather than reserving them for the lifetime of the server.
        options.enable_cpu_mem_arena = False
        options.enable_mem_pattern = False
        session = ort.InferenceSession(str(model), sess_options=options, providers=['CPUExecutionProvider'])
        _CUTOUT_SESSION = (stamp, session)
        return session
    except ImportError as error:
        raise service.DomainError('本机抠图依赖尚未安装；原图已保留，请安装抠图组件后重试', 409) from error


def _remove_white(rgba, width, height):
    """Predict only alpha with IS-Net; keep every original RGB pixel.

    Near-white threshold removal cannot distinguish a white spray head from
    its white background. The open-source local segmentation model supplies
    that silhouette. Median cleanup and subpixel feathering affect alpha only.
    Existing transparent PNGs remain byte-for-byte identical at pixel level.
    """
    if len(rgba) != width * height * 4:
        raise service.DomainError('商品图片解码尺寸异常', 422)
    if min(rgba[3::4]) < 255:
        return rgba, width, height, [0, 0, width, height], 0
    if rgba == b'\xff' * len(rgba):
        raise service.DomainError('图片中没有可分离的商品，请上传有商品的白底图或透明 PNG', 422)
    try:
        import numpy as np
        from PIL import Image, ImageFilter
        source = Image.frombytes('RGBA', (width, height), rgba)
        small = source.convert('RGB').resize((1024, 1024), Image.Resampling.LANCZOS)
        pixels = np.asarray(small, dtype=np.float32)
        pixels = pixels / max(float(pixels.max()), 1e-6) - .5
        tensor = np.ascontiguousarray(pixels.transpose(2, 0, 1)[None], dtype=np.float32)
        with _CUTOUT_LOCK:
            session = _cutout_session()
            predicted = session.run(None, {session.get_inputs()[0].name: tensor})[0][0, 0]
        low, high = float(predicted.min()), float(predicted.max())
        if not np.isfinite(predicted).all() or high-low < 1e-6:
            raise service.DomainError('未可靠识别商品边界，原图已保留，请使用透明 PNG', 422)
        mask = Image.fromarray(np.clip((predicted-low)/(high-low)*255, 0, 255).astype(np.uint8))
        mask = mask.resize((width, height), Image.Resampling.LANCZOS)
        # Opaque product interiors prevent white plastic becoming translucent.
        mask = mask.point(lambda alpha: 255 if alpha >= 96 else 0)
        mask = mask.filter(ImageFilter.MedianFilter(3)).filter(ImageFilter.GaussianBlur(.65))
        histogram = mask.histogram()
        removed = histogram[0]
        if removed == 0 or sum(histogram[9:]) < width*height*.005:
            raise service.DomainError('未可靠分离商品和背景，原图已保留，请使用透明 PNG', 422)
        box = mask.getbbox()
        if box is None:
            raise service.DomainError('抠图结果为空，原图已保留', 422)
        source.putalpha(mask)
        crop = [box[0], box[1], box[2]-box[0], box[3]-box[1]]
        return source.crop(box).tobytes(), crop[2], crop[3], crop, removed
    except ImportError as error:
        raise service.DomainError('本机抠图依赖尚未安装；原图已保留，请安装抠图组件后重试', 409) from error
    except service.DomainError:
        raise
    except Exception as error:
        raise service.DomainError('本机抠图未完成，原图已保留，请重试或使用透明 PNG', 422) from error


def image_cutout(identifier, product_id, asset_id):
    production.read(identifier, product_id)
    with production.LOCK:
        source, metadata = _image(product_id, asset_id)
        try:
            _cutout(product_id, asset_id)
            return _public(identifier, product_id, metadata)
        except service.DomainError:
            pass
        raw = _f()._execute([_f()._ffmpeg(), '-v', 'error', '-nostdin', '-i', source,
                            '-frames:v', '1', '-f', 'rawvideo', '-pix_fmt', 'rgba', '-'], timeout=30)
        rgba, width, height, crop, removed = _remove_white(raw, metadata['width'], metadata['height'])
        content = _png_bytes(width, height, rgba)
        if service.file_hash(source) != metadata['sha256']:
            raise service.DomainError('商品原图已变化，请重试', 409)
        folder = source.parent
        temporary = folder / ('cutout-' + uuid.uuid4().hex + '.partial')
        try:
            temporary.write_bytes(content)
            temporary.replace(folder / 'cutout.png')
        finally:
            if temporary.exists(): temporary.unlink()
        record = {'source_sha256': metadata['sha256'], 'sha256': hashlib.sha256(content).hexdigest(),
                  'width': width, 'height': height, 'crop': crop, 'algorithm': CUTOUT_VERSION,
                  'removed_pixels': removed, 'model_sha256': CUTOUT_MODEL_SHA256, 'created': time.time()}
        record['record_hash'] = _f().digest(record)
        service.atomic_json(folder / 'cutout.json', record)
        return _public(identifier, product_id, metadata)


def image_upload(identifier, product_id, filename, content):
    production.read(identifier, product_id)
    if (not isinstance(filename, str) or not 1 <= len(filename) <= 160 or
            any(c in filename for c in '/\\:\x00') or '..' in filename or
            any(ord(c) < 32 for c in filename)):
        raise service.DomainError('图片文件名无效', 422)
    suffix = Path(filename).suffix.lower()
    if suffix not in ('.png', '.jpg', '.jpeg') or not isinstance(content, bytes) or not 0 < len(content) <= MAX_IMAGE_BYTES:
        raise service.DomainError('仅支持不超过 8 MB 的 PNG/JPG 商品原图', 422)
    png = content.startswith(b'\x89PNG\r\n\x1a\n')
    jpeg = content.startswith(b'\xff\xd8\xff')
    if not ((png and suffix == '.png') or (jpeg and suffix in ('.jpg', '.jpeg'))):
        raise service.DomainError('图片内容与 PNG/JPG 格式不匹配', 422)
    # APNG animation is not a static product picture; reject before decoding.
    if png and b'acTL' in content:
        raise service.DomainError('请上传静态 PNG/JPG 商品原图', 422)
    sha = hashlib.sha256(content).hexdigest()
    asset_id = _f().digest(['product-image-v1', product_id, sha])[:32]
    root = _root(product_id)
    with production.LOCK:
        folder = service.safe_path(root / 'images' / asset_id, [root])
        if folder.exists():
            return _uploaded(identifier, product_id, asset_id)
        staging = service.safe_path(root / 'uploads' / uuid.uuid4().hex[:16], [root])
        staging.mkdir(parents=True, exist_ok=False)
        source = staging / ('source.png' if png else 'source.jpg')
        try:
            source.write_bytes(content)
            probe = json.loads(_f()._execute([_f()._ffmpeg().with_name('ffprobe.exe'), '-v', 'error',
                '-select_streams', 'v', '-show_entries', 'stream=codec_name,width,height', '-of', 'json', source], timeout=20))
            streams = probe.get('streams', [])
            if len(streams) != 1:
                raise service.DomainError('商品图片不能包含多个视频流', 422)
            row = streams[0]
            width, height = row.get('width'), row.get('height')
            if (row.get('codec_name') not in ('png', 'mjpeg') or type(width) is not int or type(height) is not int or
                    not 16 <= width <= 4096 or not 16 <= height <= 4096):
                raise service.DomainError('商品图片尺寸须在 16–4096 像素范围内', 422)
            _f()._execute([_f()._ffmpeg(), '-v', 'error', '-xerror', '-nostdin', '-i', source,
                           '-frames:v', '1', '-f', 'null', '-'], timeout=20)
            metadata = {'id': asset_id, 'product_id': product_id, 'name': filename,
                        'file': source.name, 'sha256': sha, 'width': width, 'height': height,
                        'created': time.time()}
            metadata['record_hash'] = _f().digest(metadata)
            service.atomic_json(staging / 'asset.json', metadata)
            folder.parent.mkdir(parents=True, exist_ok=True)
            staging.replace(folder)
            return _uploaded(identifier, product_id, asset_id)
        except service.DomainError:
            raise
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise service.DomainError('商品图片无法完整读取，请重新上传 PNG/JPG 原图', 422) from error
        finally:
            # Only this newly allocated, verified staging directory is removed.
            if staging.exists():
                checked = service.safe_path(staging, [root / 'uploads'])
                shutil.rmtree(checked)


def _uploaded(identifier, product_id, asset_id):
    try:
        return image_cutout(identifier, product_id, asset_id)
    except service.DomainError as error:
        value = _public(identifier, product_id, _image(product_id, asset_id)[1])
        value['cutout'] = {'status': 'needs_review', 'reason': str(error)}
        return value


def resolve_layout(package):
    """The normalized editable groups resolve to the same export rectangles."""
    layout = copy.deepcopy(LAYOUT)
    placements = package.get('placements')
    if placements is None:
        return layout
    if not isinstance(placements, dict) or set(placements) - {'images', 'top_offer', 'bottom_offer'}:
        raise service.DomainError('商品与优惠位置字段无效', 422)
    groups = {'images': {'x': 36, 'y': 820, 'w': 270, 'h': 180},
              'top_offer': LAYOUT['top_text_rect'], 'bottom_offer': LAYOUT['bottom_text_rect']}
    metadata = {}
    for name, values in placements.items():
        if (not isinstance(values, dict) or set(values) != {'x', 'y', 'scale'} or
                any(not _finite(values[key]) for key in ('x', 'y', 'scale')) or
                not 0 <= values['x'] <= 1 or not 0 <= values['y'] <= 1 or not .35 <= values['scale'] <= 2):
            raise service.DomainError('商品与优惠位置须在画面内，缩放须为 35%–200%', 422)
        original, scale = groups[name], values['scale']
        x, y = round(values['x']*720), round(values['y']*1280)
        width, height = round(original['w']*scale), round(original['h']*scale)
        if x+width > 720 or y+height > 1280:
            raise service.DomainError('商品或优惠区域超出画面，请调整位置或缩放', 422)
        metadata[name] = {'x': x, 'y': y, 'w': width, 'h': height, 'scale': scale}
        if name == 'images':
            layout['image_rects'] = [{'x': x+round((r['x']-original['x'])*scale), 'y': y,
                                     'w': round(r['w']*scale), 'h': round(r['h']*scale)} for r in LAYOUT['image_rects']]
        elif name == 'top_offer':
            layout['top_text_rect'] = {'x': x, 'y': y, 'w': width, 'h': height}
            layout.update(top_font_size=round(48*scale, 3), top_line_step=round(64*scale, 3), top_outline=round(3*scale, 3))
        else:
            layout['bottom_text_rect'] = {'x': x, 'y': y, 'w': width, 'h': height}
            layout.update(bottom_font_size=round(40*scale, 3), bottom_outline=round(3*scale, 3))
    layout['placements_meta'] = metadata
    return layout


def validate_caption_overlap(display, layout, package):
    """Check actual rendered glyph bounds, only for opt-in manual layout."""
    if not package.get('enabled') or 'placements' not in package:
        return
    rectangles = [layout['top_text_rect'], layout['bottom_text_rect'], *layout['image_rects'][:len(package['image_ids'])]]
    for cue in display['captions']:
        if cue['end'] <= layout['start'] or cue['start'] >= layout['end']:
            continue
        bounds = cue['bounds']
        for rect in rectangles:
            if (bounds['left'] < rect['x']+rect['w'] and bounds['right'] > rect['x'] and
                    bounds['top'] < rect['y']+rect['h'] and bounds['bottom'] > rect['y']):
                raise service.DomainError(cue.get('slot_id', '') + ' 字幕与商品或优惠区域重叠，请移动位置后保存', 422)


def intro_slot(identifier, product_id, master, slots):
    ids = {s['id'] for s in slots}
    # This production has an explicitly accepted plot/intro boundary. Do not
    # propagate that slot number to another production through a product preset.
    if identifier == 'ae2d07a1-02f0-5a19-b650-45125b12a9d5' and 'S004' in ids:
        return 'S004'
    state = production.read(identifier, product_id)
    for index, row in enumerate(state.get('document', {}).get('segments', []), 1):
        key = f'S{index:03}'
        if key in ids and any(word in str(row.get('role', '')) for word in ('产品介绍', '产品引入')):
            return key
    return ''


def defaults(identifier, product_id, master, slots):
    return {'enabled': False, 'image_ids': [], 'texts': list(TEXTS),
            'timing': {'anchor': 'product_intro', 'slot_id': intro_slot(identifier, product_id, master, slots), 'offset': 0},
            'layout': 'safe_vertical_v1'}


def validate(value, identifier, product_id, master, slots, style, allow_unresolved=False):
    if not isinstance(value, dict) or set(value) - {'enabled', 'image_ids', 'texts', 'timing', 'layout', 'placements', 'image_variants'}:
        raise service.DomainError('商品包装字段无效', 422)
    value = defaults(identifier, product_id, master, slots) | copy.deepcopy(value)
    if type(value['enabled']) is not bool or value['layout'] != 'safe_vertical_v1':
        raise service.DomainError('商品包装开关或布局无效', 422)
    ids = value['image_ids']
    if not isinstance(ids, list) or len(ids) > 2 or len(set(str(x) for x in ids)) != len(ids):
        raise service.DomainError('商品包装最多选两张不同的本产品原图', 422)
    images = [_image(product_id, key)[1] for key in ids]
    variants = value.get('image_variants', {})
    if not isinstance(variants, dict) or set(variants) - set(ids) or any(v not in ('original', 'cutout') for v in variants.values()):
        raise service.DomainError('商品图片版本与已选图片不匹配', 422)
    for index, image in enumerate(images):
        if variants.get(image['id']) == 'cutout':
            _, derived = _cutout(product_id, image['id'])
            images[index] = image | {k: derived[k] for k in ('sha256', 'width', 'height', 'source_sha256')} | {'variant': 'cutout'}
    texts = value['texts']
    if not isinstance(texts, list) or len(texts) != 3:
        raise service.DomainError('优惠文案需保留三项', 422)
    for text in texts:
        if (not isinstance(text, str) or not text.strip() or len(text) > 90 or
                any(ord(c) < 32 for c in text) or any(c in text for c in '{}\\<>')):
            raise service.DomainError('优惠文案须为单行纯文本，不能含控制符或排版代码', 422)
    value['texts'] = [text.strip() for text in texts]
    timing = value['timing']
    if (not isinstance(timing, dict) or set(timing) - {'anchor', 'slot_id', 'offset'} or
            timing.get('anchor') != 'product_intro' or not isinstance(timing.get('slot_id', ''), str) or
            not _finite(timing.get('offset', 0)) or not 0 <= timing.get('offset', 0) <= 120):
        raise service.DomainError('包装起点需以本框架产品介绍段为基准', 422)
    key = timing.get('slot_id') or intro_slot(identifier, product_id, master, slots)
    row = next((s for s in slots if s['id'] == key), None)
    if key and row is None:
        raise service.DomainError('包装介绍段不属于当前框架', 422)
    timing = {'anchor': 'product_intro', 'slot_id': key, 'offset': timing.get('offset', 0)}
    value['timing'] = timing
    duration = master['master_audio']['total_samples'] / 32000
    start = row['start'] + timing['offset'] if row else None
    if value['enabled'] and not allow_unresolved:
        if not images:
            raise service.DomainError('请先选择本产品商品原图', 422)
        if start is None or start >= duration:
            raise service.DomainError('请为当前框架选择产品介绍首段，包装才会从剧情结束后出现', 422)
        if 'placements' not in value and style.get('margin_v', 0) < 480:
            raise service.DomainError('字幕与商品贴图区域重叠；请把字幕底边距调整到至少 480，再保存包装', 422)
    resolved = resolve_layout(value) | {'start': start, 'end': duration, 'slot_id': key,
               'images': [{k: image[k] for k in ('id', 'sha256', 'width', 'height', 'source_sha256', 'variant') if k in image} for image in images]}
    if value['enabled'] and not allow_unresolved:
        from . import packaging_render
        packaging_render.validate_text_layout(value['texts'], resolved, _f()._ffmpeg())
    return value, resolved


def product_default(identifier, product_id):
    production.read(identifier, product_id)
    root = _root(product_id)
    path = service.safe_path(root / 'default.json', [root])
    if not path.exists():
        return {'saved': False, 'revision': 0, 'signature': None}
    try:
        record = json.loads(path.read_text(encoding='utf-8'))
        if (record.get('product_id') != product_id or type(record.get('revision')) is not int or
                record.get('schema') != 1 or record['revision'] < 1 or
                record.get('signature') != _f().digest({k: v for k, v in record.items() if k != 'signature'})):
            raise ValueError('integrity')
        return copy.deepcopy(record) | {'saved': True}
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise service.DomainError('本产品默认模板记录损坏，请恢复历史，不能自动覆盖', 409) from error


def inherit(identifier, product_id, master, slots):
    preset = product_default(identifier, product_id)
    if not preset['saved']:
        return None
    value = copy.deepcopy(preset['packaging'])
    value['timing']['slot_id'] = intro_slot(identifier, product_id, master, slots)
    inherited = {'style': copy.deepcopy(preset['style']), 'packaging': value,
                 'inherited_from': {k: preset[k] for k in ('product_id', 'revision', 'signature')}}
    if 'voice_balance' in preset:
        inherited['voice_balance'] = voice_balance.validate(preset['voice_balance'])
    return inherited


def save_product_default(identifier, product_id, payload):
    if not isinstance(payload, dict) or set(payload) != {'revision', 'finishing_revision', 'signature'}:
        raise service.DomainError('产品默认模板保存字段无效', 422)
    with production.LOCK:
        preset = product_default(identifier, product_id)
        if type(payload['revision']) is not int or payload['revision'] != preset['revision']:
            raise service.DomainError('产品默认模板已更新，请刷新后重试', 409)
        current = _f().get(identifier, product_id, include_music=False)
        if (not current['saved'] or current['stale'] or type(payload['finishing_revision']) is not int or
                payload['finishing_revision'] != current['revision'] or payload['signature'] != current['signature']):
            raise service.DomainError('请先保存并核对当前字幕与包装，再设为产品默认', 409)
        package = copy.deepcopy(current['packaging'])
        package['timing'].pop('slot_id', None)
        record = {'schema': 1, 'product_id': product_id, 'revision': preset['revision'] + 1,
                  'style': copy.deepcopy(current['style']), 'packaging': package,
                  'source_production_id': identifier, 'source_finishing_signature': current['signature'], 'updated': time.time()}
        # Only the approved recipe is reusable. The next production binds its
        # own narration hash and sample ranges when it saves this setting.
        if 'voice_balance' in current:
            record['voice_balance'] = voice_balance.validate(current['voice_balance'])
        record['signature'] = _f().digest(record)
        root = _root(product_id)
        if preset['saved']:
            previous = {k: v for k, v in preset.items() if k != 'saved'}
            history = service.safe_path(root / 'history' / f'{preset["revision"]}-{preset["signature"][:16]}.json', [root])
            if not history.exists():
                service.atomic_json(history, previous)
        service.atomic_json(service.safe_path(root / 'default.json', [root]), record)
        return product_default(identifier, product_id)


def freeze(root, config):
    value = copy.deepcopy(config.get('packaging'))
    if not value or not value.get('enabled'):
        return value, {}
    resolved = copy.deepcopy(config['packaging_resolved'])
    identifier, product_id = config['production_id'], config['product_id']
    production.read(identifier, product_id)
    files, images = {}, []
    for index, image in enumerate(resolved['images']):
        source, metadata = _image(product_id, image['id'])
        if image.get('variant') == 'cutout':
            source, metadata = _cutout(product_id, image['id'])
            if image.get('source_sha256') != metadata['source_sha256']:
                raise service.DomainError('透明商品图来源已变化，请重新保存', 409)
        if metadata['sha256'] != image['sha256']:
            raise service.DomainError('商品原图已变化，请重新保存', 409)
        name = f'packaging-image-{index + 1}' + source.suffix
        target = root / name
        shutil.copyfile(source, target)
        if service.file_hash(target) != metadata['sha256'] or service.file_hash(source) != metadata['sha256']:
            raise service.DomainError('冻结商品原图时内容变化，请重试', 409)
        images.append(image | {'file': name})
        files[name] = metadata['sha256']
    value['resolved'], value['images'] = resolved, images
    return value, files
