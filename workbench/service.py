import hashlib
import json
import math
import shutil
import sqlite3
import time
import uuid
from pathlib import Path

from . import db
from .settings import ROOT, settings

VIDEO_EXTENSIONS = {'.mp4', '.mov', '.mkv', '.avi', '.webm', '.m4v'}


class DomainError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def json_text(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def file_hash(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Keep the temporary filename independent of the (sometimes 64-char cache)
    # target name. Appending a UUID to the full target can exceed Windows'
    # legacy MAX_PATH even when the final JSON path itself is valid.
    temporary = path.with_name('.tmp-' + uuid.uuid4().hex)
    temporary.write_text(json_text(value), encoding='utf-8')
    # Windows may briefly deny replacement while a reader has the file open.
    for attempt in range(20):
        try:
            temporary.replace(path)
            return
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(.05)


def safe_path(value, roots):
    path = Path(value).resolve()
    if not any(path.is_relative_to(Path(root).resolve()) for root in roots):
        raise DomainError('路径不在允许的素材目录范围内', 403)
    return path


def data_path(value):
    return safe_path(value, [settings()['data']])


def scan_directory(value, recursive=False):
    path = safe_path(value, settings()['source_roots'])
    if not path.is_dir():
        raise DomainError('目录不存在；请输入服务器上的完整路径')
    files = []
    for item in (path.rglob('*') if recursive else path.iterdir()):
        if any(part.startswith(('.', '_')) for part in item.relative_to(path).parts):
            continue
        if item.is_file() and item.suffix.lower() in VIDEO_EXTENSIONS:
            safe_path(item, settings()['source_roots'])
            if item.resolve().is_relative_to(settings()['data']):
                continue
            stat = item.stat()
            files.append({'path': str(item.resolve()), 'name': item.name, 'bytes': stat.st_size, 'mtime_ns': stat.st_mtime_ns})
            if len(files) > settings()['max_sources_per_job']:
                raise DomainError('单批次超过1000条，请缩小范围')
    return sorted(files, key=lambda entry: entry['path'])


def product(product_id):
    result = db.rows('SELECT * FROM products WHERE id=?', (product_id,))
    if not result:
        raise DomainError('产品不存在', 404)
    result[0]['config'] = json.loads(result[0]['config'])
    return result[0]


def clean_labels(value):
    if not isinstance(value, list) or len(value) > 30 or any(not isinstance(label, str) or len(label) > 80 for label in value):
        raise DomainError('角色/标签最多30项，每项不超过80字')
    return list(dict.fromkeys(label.strip() for label in value if label.strip()))


def validate_config(config):
    categories = config.get('categories', [])
    if not 2 <= len(categories) <= 50:
        raise DomainError('请设置2–50个分类')
    names = []
    for category in categories:
        name = str(category.get('name', '')).strip()
        invalid = set('<>:/|?*') | {chr(34), chr(92)}
        if not name or len(name) > 60 or any(char in invalid or ord(char) < 32 for char in name) or name.endswith(('.', ' ')):
            raise DomainError('分类名称为空或含文件夹不支持的字符')
        reserved = {'CON','PRN','AUX','NUL'} | {f'COM{i}' for i in range(10)} | {f'LPT{i}' for i in range(10)}
        if name.upper().split('.')[0] in reserved:
            raise DomainError('分类名是Windows保留名称')
        prompts = category.get('prompts', [])
        if not isinstance(prompts, list) or not prompts or any(not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 1000 for prompt in prompts):
            raise DomainError('每类至少需要一个有效的英文视觉描述')
        category['name'] = name
        category['roles'] = clean_labels(category.get('roles', []))
        names.append(name.casefold())
    if len(set(names)) != len(names):
        raise DomainError('分类名称重复')
    detector = config.get('detector', {})
    try:
        minimum, maximum, target = [float(detector[field]) for field in ['minimum_seconds','maximum_seconds','target_seconds']]
        threshold = float(detector.get('threshold', 31))
    except (KeyError, ValueError, TypeError):
        raise DomainError('时长设置不完整')
    if not all(math.isfinite(value) for value in [minimum,maximum,target,threshold]) or not 0.5 <= minimum <= target <= maximum <= 20 or not 1 <= threshold <= 100:
        raise DomainError('需0.5≤最短≤目标≤最长≤20秒，检测阈值1–100')
    detector.update(minimum_seconds=minimum, maximum_seconds=maximum, target_seconds=target, speech_maximum_seconds=maximum, threshold=threshold)
    config['classification'] = {'model':'ViT-B-32','pretrained':'laion2b_s34b_b79k','batch_size':64,'frames_per_clip':3,'prototype_weight':0,'minimum_confidence':.32,'minimum_margin':.03}
    config['encoding'] = {'video_codec':'libx264','preset':'veryfast','crf':20,'audio_codec':'aac'}
    return config


def template():
    return validate_config(json.loads((settings()['engine'] / 'configs' / 'eye_mask.json').read_text(encoding='utf-8-sig')))


def create_product(name, config, actor):
    name = name.strip()
    if not name or len(name) > 80:
        raise DomainError('产品名需1–80字')
    config = validate_config(config)
    config['product'] = name
    product_id = uuid.uuid4().hex
    try:
        with db.transaction() as connection:
            connection.execute('INSERT INTO products(id,name,config,created) VALUES(?,?,?,?)', (product_id,name,json_text(config),db.now()))
            db.audit(connection,actor,'create_product',product_id,{'name':name})
    except sqlite3.IntegrityError:
        raise DomainError('产品名称已存在',409)
    return product_id
