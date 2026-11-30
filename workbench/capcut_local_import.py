"""Install a verified export into the local CapCut custom draft root.

Only new drafts are built. CapCut edits and the application's global index are
never overwritten. Installation does not imply human or in-app acceptance.
"""
import hashlib
import json
import os
import re
from pathlib import Path

from . import framework_intake, native_framework_export as export, production, service

CONFIG_FILE = Path(os.environ.get('LOCALAPPDATA', '')) / 'CapCut/User Data/Config/globalSetting'


def _root():
    try:
        text = CONFIG_FILE.read_text(encoding='utf-8-sig')
        matches = re.findall(r'^currentCustomDraftPath=(.*)$', text, re.M)
        export._require(len(matches) == 1, 'CapCut 未设置唯一的本机草稿目录。')
        raw = matches[0].strip().replace('\\\\', '\\')
        path = Path(raw)
        export._require(path.is_absolute() and not raw.startswith(('\\\\', '//')),
                        'CapCut 草稿目录必须是本机绝对路径。')
        export._require(path.is_dir() and path.resolve() == path.absolute(),
                        'CapCut 草稿目录不存在或使用了目录链接，请核对本机设置。')
        return path.resolve()
    except (OSError, UnicodeError) as error:
        raise service.DomainError('无法读取 CapCut 本机草稿目录，请核对已安装的 CapCut 设置。', 409) from error


def _locations(identifier, signature, root, name):
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '-', name).strip(' .')[:35] or '框架'
    target = root / ('镜仓-' + safe + '-' + signature[:8])
    key = hashlib.sha256((signature + '\n' + str(root).casefold()).encode('utf-8')).hexdigest()
    receipt = production.folder(identifier) / 'local-capcut-imports' / (key + '.json')
    return target, receipt


def _existing(receipt, target, identifier, signature):
    if not receipt.exists():
        export._require(not target.exists(), '目标草稿目录已存在，已停止导入以保护其中的编辑。')
        return None
    try:
        value = json.loads(receipt.read_text(encoding='utf-8'))
        export._require(value['production_id'] == identifier and value['render_signature'] == signature
                        and value['draft_path'] == str(target), '本机导入记录不匹配，请核对已有草稿。')
        meta = json.loads((target / 'draft_meta_info.json').read_text(encoding='utf-8'))
        # CapCut assigns a new ID when it discovers a copied draft. Bind to our
        # immutable export provenance, not the metadata CapCut owns and edits.
        provenance = json.loads((target / 'native_manifest.json').read_text(encoding='utf-8'))
        export._require(provenance['draft_id'] == value['draft_id']
                        and Path(provenance['delivery_path']).resolve() == target
                        and (target / 'draft_content.json').is_file() and bool(meta['draft_id']),
                        '已有草稿的身份或文件已变化；保留现场，不覆盖或重新生成。')
        return value | {'status': 'imported', 'already_imported': True,
                        'draft_name': meta.get('draft_name') or value['draft_name'],
                        'capcut_draft_id': meta['draft_id']}
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise service.DomainError('已导入的草稿被移动或文件不完整；请在 CapCut 中核对，镜仓不会覆盖重建。', 409) from error


def status(identifier, product_id):
    production.read(identifier, product_id)
    with export.LOCK, production.LOCK:
        try:
            root = _root()
            current = export.get(identifier, product_id)
            if current['status'] != 'ready':
                return {'status': 'blocked', 'target_root': str(root), 'message': '先生成当前版本的 CapCut 工程包。'}
            signature = current['render_signature']
            plan = json.loads((Path(current['draft_path']) / 'plan.json').read_text(encoding='utf-8'))
            target, receipt = _locations(identifier, signature, root, plan['name'])
            value = _existing(receipt, target, identifier, signature)
            return value or {'status': 'available', 'target_root': str(root), 'render_signature': signature,
                             'app_open_verified': False}
        except (service.DomainError, OSError, ValueError, KeyError, TypeError) as error:
            return {'status': 'blocked', 'message': str(error), 'app_open_verified': False}


def install(identifier, product_id, expected_signature, expected_target, actor='local'):
    with export.LOCK, production.LOCK:
        production.read(identifier, product_id)
        root = _root()
        export._require(str(root) == expected_target, 'CapCut 草稿目录已变化，请刷新后重新确认显示的目标目录。')
        context = export._context(identifier, product_id)
        export._require(context['signature'] == expected_signature, '母版已变化，请先生成当前版本的工程包。')
        directory = export.folder(identifier, expected_signature[:32])
        export._require(export._state(directory)['status'] == 'ready', '工程包未就绪或文件已变化，请重新核验工程包。')
        plan = json.loads((directory / 'draft/plan.json').read_text(encoding='utf-8'))
        target, receipt = _locations(identifier, expected_signature, root, plan['name'])
        existing = _existing(receipt, target, identifier, expected_signature)
        if existing:
            return existing
        # Build copies media with hashes and rebinds all mirrored timeline paths.
        # It stages privately, validates and refuses any existing destination.
        plan['name'] = target.name
        try:
            report = context['adapter'].build(plan, target, framework_intake.FFMPEG.with_name('ffprobe.exe'),
                                               base_dir=directory / 'draft')
            meta = json.loads((target / 'draft_meta_info.json').read_text(encoding='utf-8'))
            result = {'status': 'imported', 'production_id': identifier, 'render_signature': expected_signature,
                      'target_root': str(root), 'draft_path': str(target), 'draft_name': plan['name'],
                      'draft_id': meta['draft_id'], 'validation': report, 'actor': actor,
                      'app_open_verified': False, 'already_imported': False}
            service.atomic_json(receipt, result)
            return result
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise service.DomainError('本机导入未完成；已有草稿保持不变：' + str(error), 409) from error
