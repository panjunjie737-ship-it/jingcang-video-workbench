"""Read-only, explicitly registered production-path evidence and bounded artifacts.

This view does not create jobs, regenerate media, read native F-drive drafts or
change production/review state. Historical delivery assets remain inspectable.
"""
from functools import lru_cache
import json
import math
from pathlib import Path
import re
from urllib.parse import quote

from . import (framework_intake, master_alignment, master_workspace,
               native_framework_export, production, service, workflow_timing)

EVIDENCE = {
    'input': 'evidence/verified-input.json',
    'plan': 'evidence/final-native-plan.json',
    'processing': 'processing-report.json',
    'validation': 'delivery-validation.json',
    'preview': 'evidence/original-framework-preview-v2.verification.json',
}
PUBLIC_FILES = {
    'preview': '原片口播框架-核对视频.mp4',
    'project': 'CapCut原生工程-本机备份.zip',
    'subtitles-th': '字幕-th.srt',
    'subtitles-zh': '字幕-zh.srt',
    'alignment': 'alignment-report.md',
}
ROW_ID = re.compile(r'S[0-9]{3}')
DIGEST = re.compile(r'[a-f0-9]{64}')


def _reject_constant(value):
    raise ValueError('nonfinite JSON number')


def _json(path, limit=4_194_304):
    if path.stat().st_size > limit:
        raise ValueError('oversized evidence')
    result = json.loads(path.read_text(encoding='utf-8-sig'), parse_constant=_reject_constant)
    if not isinstance(result, dict):
        raise ValueError('evidence must be an object')
    return result


def _bounded(root, relative):
    root = Path(root).resolve()
    path = (root / relative).resolve()
    if not path.is_relative_to(root):
        raise service.DomainError('制作路径文件超出交付目录', 403)
    return path


@lru_cache(maxsize=512)
def _cached_hash(path, size, mtime_ns, ctime_ns):
    return service.file_hash(Path(path))


def _hash(path):
    stat = path.stat()
    return _cached_hash(str(path.resolve()), stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


def _entry(identifier, product_id):
    registry = Path(service.settings()['data']) / 'framework-path-deliveries.json'
    if not registry.is_file():
        return None, None
    try:
        value = _json(registry, 131_072)
        if value.get('schema') != 1 or not isinstance(value.get('deliveries'), list):
            raise ValueError('registry schema')
        matches = [entry for entry in value['deliveries'] if isinstance(entry, dict) and
                   entry.get('production_id') == identifier and entry.get('product_id') == product_id]
        if not matches:
            return None, None
        if len(matches) != 1:
            raise ValueError('duplicate registration')
        entry = matches[0]
        directory = entry.get('directory', '')
        if not isinstance(directory, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,79}', directory):
            raise ValueError('delivery basename')
        if not re.fullmatch(r'[a-f0-9]{32}', entry.get('source_intake_id', '')):
            raise ValueError('source intake')
        if not isinstance(entry.get('native_save_path'), str):
            raise ValueError('display path')
        hashes = entry.get('evidence_sha256', {})
        if set(hashes) != set(EVIDENCE) or any(not isinstance(v, str) or not DIGEST.fullmatch(v) for v in hashes.values()):
            raise ValueError('evidence hashes')
        artifact_hashes = entry.get('artifact_sha256', {})
        if set(artifact_hashes) != set(PUBLIC_FILES) or any(not isinstance(v, str) or not DIGEST.fullmatch(v) for v in artifact_hashes.values()):
            raise ValueError('artifact hashes')
        parent = Path(service.settings()['data']).resolve().parent / 'deliveries'
        return entry, _bounded(parent, directory)
    except (OSError, KeyError, TypeError, ValueError) as error:
        raise service.DomainError('制作路径登记无效，请核对交付记录', 409) from error


def _number(value, positive=False):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0 or (positive and value == 0):
        raise ValueError('invalid time or count')
    return value


def _rows(items):
    if not isinstance(items, list) or not 1 <= len(items) <= 200:
        raise ValueError('row count')
    result = {}
    for row in items:
        if not isinstance(row, dict) or not ROW_ID.fullmatch(row.get('id', '')) or row['id'] in result:
            raise ValueError('row identity')
        result[row['id']] = row
    return result


def _evidence(entry, root, identifier):
    result = {}
    for key, name in EVIDENCE.items():
        path = _bounded(root, name)
        if _hash(path) != entry['evidence_sha256'][key]:
            raise ValueError('evidence hash mismatch')
        result[key] = _json(path)
    frozen, plan, report = result['input'], result['plan'], result['processing']
    if (result['validation'].get('preview_sha256') != entry['artifact_sha256']['preview'] or
            result['validation'].get('backup_sha256') != entry['artifact_sha256']['project'] or
            result['preview'].get('output_sha256') != entry['artifact_sha256']['preview']):
        raise ValueError('delivery artifact digest')
    if frozen['production_id'] != identifier or plan['provenance']['production_id'] != identifier:
        raise ValueError('evidence belongs to another production')
    if not re.fullmatch(r'[a-f0-9]{32}', frozen.get('audio_bundle', '')):
        raise ValueError('audio bundle')
    if not DIGEST.fullmatch(frozen['source']['sha256']) or not (
            frozen['source']['sha256'] == plan['source']['sha256'] == report['source_sha256']):
        raise ValueError('source digest')
    before, after, processing, video = (_rows(frozen['audio_rows']), _rows(plan['audio_rows']),
                                       _rows(report['audio_rows']), _rows(plan['video_segments']))
    if not (list(before) == list(after) == list(processing) == list(video)):
        raise ValueError('row order')
    for index, (rid, row) in enumerate(before.items(), 1):
        if rid != f'S{index:03d}' or any(not isinstance(row[k], str) for k in ('speaker', 'zh', 'th', 'voice_id')):
            raise ValueError('input row')
        if not DIGEST.fullmatch(row['sha256']) or row['sha256'] != processing[rid]['original_sha256']:
            raise ValueError('original digest')
        if not DIGEST.fullmatch(after[rid]['sha256']) or after[rid]['sha256'] != processing[rid]['output_sha256']:
            raise ValueError('processed digest')
        if row['speaker'] != after[rid]['speaker'] or row['voice_id'] != after[rid]['voice_id']:
            raise ValueError('voice mapping')
        for key in ('samples', 'sample_rate', 'duration_us'):
            _number(row[key], True)
        for key in ('original_samples', 'kept_samples', 'output_samples', 'output_seconds', 'tempo_filter', 'video_speed'):
            _number(processing[rid][key], True)
        _number(processing[rid]['cut_seconds'])
        for key in ('source_start_us', 'source_end_us', 'target_start_us', 'target_end_us'):
            _number(video[rid][key])
        if not (video[rid]['target_start_us'] == after[rid]['target_start_us'] < after[rid]['target_end_us'] <= video[rid]['target_end_us']):
            raise ValueError('audio/video timing')
    for key in ('source_seconds', 'original_voice_seconds', 'processed_voice_seconds', 'timeline_seconds'):
        _number(report[key], True)
    _number(report['removed_pause_seconds'])
    result.update(before=before, after=after, rows_processing=processing, video=video,
                  artifact_sha256=entry['artifact_sha256'])
    return result


def _url(identifier, product_id, artifact):
    return ('/api/browser/production/' + quote(identifier, safe='') + '/path/files/' +
            quote(artifact, safe='') + '?product_id=' + quote(product_id, safe=''))


def _asset(identifier, root, evidence, artifact):
    if artifact in PUBLIC_FILES:
        path = _bounded(root, PUBLIC_FILES[artifact])
        return path, evidence['artifact_sha256'][artifact]
    match = re.fullmatch(r'(original|processed)-(S[0-9]{3})', artifact)
    if not match or match[2] not in evidence['before']:
        raise service.DomainError('制作路径文件不存在', 404)
    kind, rid = match.groups()
    if kind == 'processed':
        return _bounded(root, 'web-media/' + rid + '.wav'), evidence['after'][rid]['sha256']
    bundle = _bounded(production.folder(identifier), 'audio-bundles/' + evidence['input']['audio_bundle'])
    return _bounded(bundle, rid + '.wav'), evidence['before'][rid]['sha256']


def _asset_ok(path, expected):
    try:
        if not path.is_file():
            return False
        return expected is None or (isinstance(expected, str) and DIGEST.fullmatch(expected) and _hash(path) == expected)
    except OSError:
        return False


def _speaker(row):
    return next(iter(production.speaker_map({'segments': [row]})))


def _history_elapsed(value, start_status, end_status):
    """Return a recorded stage interval only when both ordered events exist."""
    events = value.get('history') or value.get('events') or []
    if not isinstance(events, list):
        return None
    start = None
    for event in events:
        if not isinstance(event, dict):
            continue
        status = event.get('status', event.get('stage'))
        created = event.get('created', event.get('time', event.get('at')))
        if type(created) not in (int, float) or not math.isfinite(created):
            continue
        if status == start_status:
            start = float(created)
        elif status == end_status and start is not None and created >= start:
            return float(created) - start
    return None


def _source_intake_id(state, reference):
    value = reference.get('intake_id') if isinstance(reference, dict) else None
    if isinstance(value, str) and re.fullmatch(r'[a-f0-9]{32}', value):
        return value
    match = re.search(r'提取任务\s+([a-f0-9]{32})', state.get('document', {}).get('source_note', ''))
    return match[1] if match else None


def _current_progress(state, product_id, reference):
    """Read current stage facts without changing jobs, cache, review or exports."""
    segment_count = len(state.get('document', {}).get('segments') or [])
    intake_id = _source_intake_id(state, reference)
    source = {'status': 'blocked', 'message': '原片来源尚未就绪', 'elapsed_seconds': None,
              'timing_basis': None, 'route': 'copy'}
    intake = None
    copy_ready = False
    if intake_id:
        try:
            intake = framework_intake.read(intake_id, product_id)
            ready = intake.get('status') == 'ready' or bool(reference.get('available'))
            draft = intake.get('copy') or {}
            copy_ready = draft.get('stage') == 'classified' and isinstance(draft.get('classification'), dict)
            elapsed = _history_elapsed(intake, 'transcribing', 'ready')
            source.update(status='complete' if ready else 'in_progress',
                          message='原片可读取，识别结果已保存' if ready else '原片正在识别',
                          intake_id=intake_id, elapsed_seconds=elapsed,
                          timing_basis='recorded_stage_history_cache_unknown' if elapsed is not None else None)
        except (service.DomainError, OSError, KeyError, TypeError, ValueError):
            source.update(message='原片来源记录暂时无法读取')

    completed = state.get('completed_segments')
    if type(completed) is not int:
        completed = segment_count if state.get('stage') == 'audio_ready' else 0
    completed = max(0, min(segment_count, completed))
    voice_ready = state.get('stage') == 'audio_ready' and segment_count > 0 and completed == segment_count
    voice = {'status': 'complete' if voice_ready else ('in_progress' if completed else 'blocked'),
             'message': (f'{completed}/{segment_count} 段口播已就绪' if segment_count else '尚无口播分段'),
             'completed': completed, 'total': segment_count, 'elapsed_seconds': None,
             'timing_basis': None, 'route': 'voices'}

    process_complete = False
    alignment_complete = False
    try:
        alignment = master_alignment.status(state['id'], product_id)
        plan, applied = alignment.get('plan'), alignment.get('applied')
        confirmed = len(alignment.get('confirmed_adjustments') or [])
        plan_slots = len((plan or {}).get('slots') or [])
        process_complete = bool(applied)
        process = {'status': 'complete' if process_complete else ('in_progress' if plan else 'blocked'),
                   'message': ('气口、口播倍速和画面速度方案已应用' if process_complete else
                               ('对齐方案已生成，等待确认应用' if plan else '尚未生成气口与倍速方案')),
                   'elapsed_seconds': None, 'timing_basis': None, 'route': 'master'}
        alignment_complete = bool(applied) and segment_count > 0 and confirmed == segment_count
        alignment_stage = {'status': 'complete' if alignment_complete else ('in_progress' if plan else 'blocked'),
                           'message': (f'{confirmed}/{segment_count} 段已确认并应用' if segment_count else '尚无可对齐分段'),
                           'confirmed': confirmed, 'total': segment_count, 'planned': plan_slots,
                           'elapsed_seconds': None, 'timing_basis': None, 'route': 'master'}
    except (service.DomainError, OSError, KeyError, TypeError, ValueError):
        process = {'status': 'blocked', 'message': '气口与倍速状态暂时无法读取',
                   'elapsed_seconds': None, 'timing_basis': None, 'route': 'master'}
        alignment_stage = {'status': 'blocked', 'message': '音画对齐状态暂时无法读取',
                           'confirmed': 0, 'total': segment_count, 'planned': 0,
                           'elapsed_seconds': None, 'timing_basis': None, 'route': 'master'}

    export_ready = False
    try:
        export = native_framework_export.get(state['id'], product_id)
        export_ready = export.get('status') == 'ready'
        app_open = export.get('app_open_verified') is True
        blockers = list((export.get('readiness') or {}).get('blocking_reasons') or [])
        if export_ready and app_open:
            project_status, project_message = 'complete', '工程已生成，并已记录 CapCut 打开验收'
        elif export_ready:
            project_status, project_message = 'acceptance_pending', '工程已生成，等待 CapCut 实机验收'
        else:
            project_status = 'blocked' if blockers or export.get('status') == 'blocked' else 'in_progress'
            project_message = blockers[0] if blockers else '原生工程尚未生成'
        project = {'status': project_status, 'message': project_message,
                   'export_id': export.get('export_id'), 'app_open_verified': app_open,
                   'blocking_reasons': blockers, 'elapsed_seconds': None,
                   'timing_basis': None, 'route': 'master'}
    except (service.DomainError, OSError, KeyError, TypeError, ValueError) as error:
        project = {'status': 'blocked', 'message': '工程状态暂时无法读取',
                   'export_id': None, 'app_open_verified': False,
                   'blocking_reasons': [str(error)], 'elapsed_seconds': None,
                   'timing_basis': None, 'route': 'master'}

    timing = None
    if intake_id:
        try:
            timing = workflow_timing.summary(intake_id, product_id)
        except (service.DomainError, OSError, KeyError, TypeError, ValueError):
            timing = None
    required = ('source', 'copy', 'voice', 'process', 'alignment', 'project')
    actual_complete = bool(intake and intake.get('status') == 'ready' and copy_ready and voice_ready
                           and process_complete and alignment_complete and export_ready)
    measured = bool(timing and actual_complete
                    and all((timing.get('stages', {}).get(key) or {}).get('status') == 'complete'
                            for key in required))
    if timing:
        timing_stages = timing.get('stages') or {}
        source_parts = [timing_stages.get('source') or {}, timing_stages.get('copy') or {}]
        if all(part.get('status') == 'complete' for part in source_parts):
            source['elapsed_seconds'] = sum(part.get('elapsed_seconds', 0) for part in source_parts)
            source['queue_seconds'] = sum(part.get('queue_seconds', 0) for part in source_parts)
            source['compute_seconds'] = sum(part.get('compute_seconds', 0) for part in source_parts)
            source['timing_basis'] = 'workflow_run_ledger'
        for key, target in (('voice', voice), ('process', process),
                            ('alignment', alignment_stage), ('project', project)):
            recorded = timing_stages.get(key) or {}
            if recorded.get('status') == 'complete':
                target.update(elapsed_seconds=recorded.get('elapsed_seconds'),
                              queue_seconds=recorded.get('queue_seconds'),
                              compute_seconds=recorded.get('compute_seconds'),
                              timing_basis='workflow_run_ledger')
    total = timing.get('machine_elapsed_seconds') if measured else None
    message = (f'同一运行编号的机器耗时为 {total:.2f} 秒，人工复核停留未计入；'
               + ('达到 5 分钟目标。' if total <= 300 else '未达到 5 分钟目标。')) if measured else (
               '本次各环节未使用同一个运行编号完成连续机器计时，不能据此认定 5 分钟目标达标。')
    return {'measured_full_run': measured, 'run_id': timing.get('run_id') if timing else None,
            'machine_elapsed_seconds': total, 'queue_seconds': timing.get('queue_seconds') if measured else None,
            'compute_seconds': timing.get('compute_seconds') if measured else None,
            'human_wait_excluded': True, 'target_seconds': 300,
            'target_met': total <= 300 if measured else None,
            'measurement_message': message,
            'stages': {'source': source, 'voice': voice, 'process': process,
                       'alignment': alignment_stage, 'project': project}}


def _empty(state, include_reference=True):
    rows = [{'id': f'S{index:03d}', 'speaker': _speaker(row), 'zh': row.get('script_zh', ''),
             'th': row.get('script_th', ''), 'original_seconds': None, 'processed_seconds': None,
             'removed_pause_seconds': None, 'tempo': None, 'source_start': row.get('start'),
             'source_end': row.get('end'), 'target_start': None, 'target_end': None, 'video_speed': None,
             'original_audio_url': None, 'processed_audio_url': None}
            for index, row in enumerate(state['document']['segments'], 1)]
    return {'available': False, 'current': False, 'stale': False, 'status': 'not_started', 'issues': [],
            'name': state.get('name', ''), 'production_id': state['id'], 'product_id': state['product_id'],
            'source': master_workspace.reference(state) if include_reference else {'url': None, 'available': False, 'duration': None},
            'summary': {'segment_count': len(rows)}, 'rows': rows,
            'artifacts': {'preview_url': None, 'project_url': None, 'save_path': None, 'project_name': None},
            'checks': {'static_export': False, 'preview_decode': False, 'app_open': False,
                       'save_reopen': False, 'final_acceptance': False, 'acceptance_status': 'pending'}}


def get(identifier, product_id):
    state = production.read(identifier, product_id)  # Check ownership before registry/files.
    entry, root = _entry(identifier, product_id)
    # Registered evidence already supplies verified duration. Avoid probing the
    # same video merely to construct a fallback that is immediately replaced.
    result = _empty(state, include_reference=entry is None)
    if entry is None:
        result.update(status='current_progress', progress=_current_progress(state, product_id, result['source']))
        result['issues'] = [{'code': 'current_progress', 'message': '下方读取的是当前任务真实状态；详细媒体交付证据尚未登记。'}]
        return result
    try:
        evidence = _evidence(entry, root, identifier)
    except (OSError, KeyError, TypeError, ValueError) as error:
        result.update(status='incomplete', issues=[{'code': 'evidence_unavailable',
                      'message': '这条记录的交付证据缺失或变化，暂不能确认制作路径。'}])
        return result
    frozen, plan, report = evidence['input'], evidence['plan'], evidence['processing']
    issues = []
    checks = {'app_open': False, 'save_reopen': False, 'final_acceptance': False, 'acceptance_status': 'pending',
              'static_export': evidence['validation'].get('native_validation', {}).get('status') == 'static_checks_passed',
              'preview_decode': evidence['preview'].get('full_decode_passed') is True}

    def issue(code, message):
        if not any(x['code'] == code for x in issues):
            issues.append({'code': code, 'message': message})

    document = state['document']['segments']
    copy_matches = len(document) == len(evidence['before'])
    voice_matches = True
    for index, row in enumerate(evidence['before'].values()):
        if index >= len(document):
            copy_matches = voice_matches = False
            break
        current_row = document[index]
        copy_matches = copy_matches and current_row.get('script_zh') == row['zh'] and current_row.get('script_th') == row['th']
        try:
            reference_start = round(float(current_row['start']) * 1_000_000)
            reference_end = min(frozen['source']['duration_us'], round(float(current_row['end']) * 1_000_000))
            copy_matches = copy_matches and reference_start == row['reference_start_us'] and reference_end == row['reference_end_us']
        except (KeyError, TypeError, ValueError, OverflowError):
            copy_matches = False
        voice_matches = voice_matches and _speaker(current_row) == row['speaker'] and state['voices'].get(row['speaker']) == row['voice_id']
    checks['copy_matches'] = bool(copy_matches)
    checks['voices_match'] = bool(voice_matches)
    checks['audio_version_matches'] = state.get('audio_bundle') == frozen['audio_bundle'] and state.get('stage') == 'audio_ready'
    if not checks['copy_matches']:
        issue('copy_changed', '当前文案或原片分段已变化；下方为交付时的历史版本。')
    if not checks['voices_match']:
        issue('voices_changed', '当前角色或音色安排已变化；下方音频属于交付时的安排。')
    if not checks['audio_version_matches']:
        issue('audio_version_changed', '当前口播版本与交付版本不同，或尚未就绪。')
    match = re.search(r'提取任务\s+([a-f0-9]{32})', state['document'].get('source_note', ''))
    source_matches = bool(match and match[1] == entry['source_intake_id'])
    source_available = False
    try:
        framework_intake.read(entry['source_intake_id'], product_id)
        source_file = _bounded(framework_intake.folder(entry['source_intake_id']), 'source.video')
        source_available = _asset_ok(source_file, frozen['source']['sha256'])
    except service.DomainError:
        source_available = False
    checks['source_matches'] = source_matches and source_available
    if not checks['source_matches']:
        issue('source_changed', '原视频归属、文件或版本与这次交付不一致，不能作为当前结果。')
    source = {'url': '/api/browser/intake/' + entry['source_intake_id'] + '/media?product_id=' + quote(product_id, safe='')
              if source_available else None, 'available': source_available, 'duration': frozen['source']['duration_us'] / 1_000_000,
              'intake_id': entry['source_intake_id'], 'is_current': checks['source_matches']}
    rows, media_complete, original_matches = [], True, True
    for rid, before in evidence['before'].items():
        after, process, video = evidence['after'][rid], evidence['rows_processing'][rid], evidence['video'][rid]
        links = {}
        for kind in ('original', 'processed'):
            artifact = kind + '-' + rid
            path, expected = _asset(identifier, root, evidence, artifact)
            valid = _asset_ok(path, expected)
            links[kind + '_audio_url'] = _url(identifier, product_id, artifact) if valid else None
            if not valid:
                media_complete = False
                if kind == 'original':
                    original_matches = False
                issue(kind + '_audio_unavailable', '部分' + ('原始' if kind == 'original' else '处理后') + '分段音频缺失或发生变化。')
        rows.append({'id': rid, 'speaker': before['speaker'], 'zh': before['zh'], 'th': before['th'],
                     'original_seconds': before['samples'] / before['sample_rate'], 'processed_seconds': process['output_seconds'],
                     'removed_pause_seconds': process['cut_seconds'], 'tempo': process['tempo_filter'],
                     'source_start': video['source_start_us'] / 1_000_000, 'source_end': video['source_end_us'] / 1_000_000,
                     'target_start': video['target_start_us'] / 1_000_000, 'target_end': video['target_end_us'] / 1_000_000,
                     'audio_target_end': after['target_end_us'] / 1_000_000, 'video_speed': process['video_speed'], **links})
    checks['original_audio_matches'] = original_matches
    artifacts = {'save_path': entry['native_save_path'], 'save_path_checked': False,
                 'project_name': plan.get('name') or state.get('name', '')}
    for key in PUBLIC_FILES:
        path, expected = _asset(identifier, root, evidence, key)
        valid = _asset_ok(path, expected)
        artifacts[key.replace('-', '_') + '_url'] = _url(identifier, product_id, key) if valid else None
        if not valid:
            media_complete = False
            issue('delivery_asset_unavailable', '部分交付文件缺失或变化，相关播放或下载入口暂不可用。')
    checks['media_complete'] = media_complete
    stale = not all(checks[k] for k in ('copy_matches', 'voices_match', 'audio_version_matches', 'source_matches', 'original_audio_matches'))
    current = not stale and media_complete
    issue('application_acceptance_pending', '原生工程的应用内打开、保存重开及最终验收尚未完成。')
    result.update(available=True, current=current, stale=stale,
                  status='historical' if stale else ('current' if media_complete else 'incomplete'), issues=issues,
                  source=source, rows=rows, artifacts=artifacts, checks=checks,
                  summary={key: report[key] for key in ('source_seconds', 'original_voice_seconds',
                          'processed_voice_seconds', 'timeline_seconds', 'removed_pause_seconds')} |
                          {'segment_count': len(rows), 'slowed_count': sum(row['video_speed'] < 1 - 1e-6 for row in rows),
                           'source_frames_excluded': report.get('source_frames_excluded')})
    return result


def file(identifier, product_id, artifact):
    production.read(identifier, product_id)
    if not isinstance(artifact, str) or not re.fullmatch(r'[A-Za-z0-9-]{1,40}', artifact):
        raise service.DomainError('制作路径文件不存在', 404)
    entry, root = _entry(identifier, product_id)
    if entry is None:
        raise service.DomainError('这条制作记录尚无交付文件', 404)
    try:
        evidence = _evidence(entry, root, identifier)
    except (OSError, KeyError, TypeError, ValueError) as error:
        raise service.DomainError('制作路径证据缺失或变化，不能读取交付文件', 409) from error
    path, expected = _asset(identifier, root, evidence, artifact)
    if not path.is_file():
        raise service.DomainError('交付文件缺失', 404)
    if not _asset_ok(path, expected):
        raise service.DomainError('交付文件发生变化，请重新核对', 409)
    return path
