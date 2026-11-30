"""Freeze and render the current complete master through the existing worker.

An internal review export is never an approval or a batch-generation bypass.
"""
import copy
import re
import shutil
import threading
import uuid
import wave

from . import (audio_timeline, batch_plans, batch_render, db, framework_intake,
               master_picture, master_render_plan, master_structure,
               master_workspace, master_reference_variant, production, service, voiced_render, finishing, master_alignment)

METHOD = 'ffmpeg-master-review-720x1280-30-aac-th-v2'
KINDS = ('batch-renders', 'voiced-renders', 'master-renders')
ARTIFACTS = {'master-video.zip', 'manifest.json', 'zh.srt', 'th.srt',
             'voiceover.wav', 'production-project.json'}
LOCK = batch_render.LOCK


def folder(identifier, render_id):
    if not re.fullmatch(r'[a-f0-9]{32}', render_id):
        raise service.DomainError('母版导出编号无效', 422)
    return production.folder(identifier) / 'master-renders' / render_id


def context(identifier, product_id):
    master = master_picture.enrich(identifier, product_id, master_alignment.enrich(
        identifier, product_id, master_structure.enrich(
            identifier, product_id, master_workspace.get(identifier, product_id))))
    plan = master_render_plan.compile(master)
    if master.get('audio_edit_reviews'):
        plan['can_render_review'] = False
        plan['blocking_reasons'].append('口播时长已调整，相关分段需重新核对音画后导出')
    finish = None
    try:
        finish = finishing.render_config(identifier, product_id, master)
    except service.DomainError as error:
        if error.status not in (409, 422):
            raise
        # A status read must show all preflight problems, including audio/picture
        # review gates, instead of becoming an unreadable HTTP error as soon as
        # finishing is stale. The blocked plan receives a different signature;
        # start() still rejects it before freezing files or launching a worker.
        plan['can_render_review'] = False
        plan['blocking_reasons'].append(str(error))
        plan['finishing_error'] = str(error)
    binding = {k: master.get(k) for k in
               ('production_id', 'product_id', 'document_digest', 'audio_signature')}
    binding.update(master_signature=master.get('master_audio', {}).get('signature'),
                   picture_signature=master.get('picture_plan', {}).get('signature'),
                   reference=master_workspace.reference_binding(master['reference']),
                   policy=master.get('policy', {}))
    # Saving the same selection/notes again is not a new render. Keep revisions
    # in the frozen audit binding, but hash only content and effective rules.
    semantic_binding = {k: v for k, v in binding.items() if k not in ('policy', 'picture_signature')}
    semantic_binding['policy'] = sorted(
        [{'id': s['id'], 'mode': s['mode']} for s in master.get('policy', {}).get('slots', [])],
        key=lambda s: s['id'])
    if finish:
        # The content hash invalidates both exports and resume identities, while
        # no saved finishing record keeps old exports/signatures compatible.
        binding['finishing_signature'] = finish['signature']
        semantic_binding['finishing_signature'] = finish['signature']
    signature = batch_plans.digest([METHOD, semantic_binding, plan])
    if finish:
        plan['finishing'] = finish
    return master, plan, binding, signature


def _state(root):
    state = batch_render.load(root / 'status.json', {
        'status': 'not_started', 'done': 0, 'total': 1, 'outputs': [],
        'message': '尚未导出当前完整母版'})
    if state['status'] == 'ready':
        hashes = state.get('artifact_hashes', {})
        expected = ARTIFACTS | {o['name'] for o in state.get('outputs', [])}
        try:
            valid = expected <= hashes.keys() and all(
                re.fullmatch(r'[A-Za-z0-9_.-]+', n) and service.file_hash(root / n) == hashes[n]
                for n in expected)
        except OSError:
            valid = False
        if not valid:
            state = state | {'status': 'failed', 'message': '母版导出文件缺失或变化，可重试恢复。'}
    return state


def get(identifier, product_id):
    _, plan, binding, signature = context(identifier, product_id)
    render_id = signature[:32]
    return _state(folder(identifier, render_id)) | {
        'kind': 'master_review', 'final_video': False, 'render_id': render_id,
        'render_signature': signature, 'binding': binding, 'readiness': plan,
        'explanation': '完整时轴内部检查片；画面覆盖就绪不等于品牌、字幕、语义或听感已审核通过。'}


def prepare(master, plan):
    """Resolve only server-owned source paths; never trust client/media URLs."""
    if not plan['can_render_review']:
        raise service.DomainError('母版尚不能完整导出：' + '；'.join(plan['blocking_reasons']), 409)
    material_id = master.get('picture_plan', {}).get('bindings', {}).get('material_product_id')
    clips, timeline, verified = {}, [], {}
    for row in plan['segments']:
        if row['kind'] == 'reference':
            ref = master['reference']
            framework_intake.read(ref['intake_id'], master['product_id'])
            source = framework_intake.folder(ref['intake_id']) / 'source.video'
            identity, expected, duration = 'reference:' + ref['intake_id'], ref['sha256'], ref['duration']
            if row.get('variant_id'):
                if row.get('group_id') != 'G001' or row.get('original_sha256') != ref['sha256']:
                    raise service.DomainError('净版仅允许用于已绑定的G001剧情组', 409)
                source, variant = master_reference_variant.resolve(master['production_id'], master['product_id'],
                                                                   row['variant_id'], verify_original=True)
                if (row.get('variant_sha256') != variant['variant_sha256'] or
                        row.get('mapping_signature') != variant['mapping_signature']):
                    raise service.DomainError('净版画面内容或映射证据已变化', 409)
                identity, expected = 'reference-variant:' + row['variant_id'], variant['variant_sha256']
                duration = min(duration, variant['variant_duration'])
        else:
            found = db.rows('SELECT * FROM assets WHERE id=?', (row['asset_id'],))
            if not found or found[0]['product_id'] != material_id:
                raise service.DomainError('母版镜头不属于当前产品', 409)
            asset = found[0]
            if asset['status'] not in {'approved', 'pending'} or asset['quality'] != 'ok':
                raise service.DomainError('母版镜头已被拒绝或质量异常', 409)
            source = service.data_path(asset['path'])
            identity, expected, duration = asset['id'], asset['sha256'], asset['actual_duration']
            if row.get('asset_sha256') != expected:
                raise service.DomainError('母版选用镜头内容已变化', 409)
        if identity not in verified:
            if service.file_hash(source) != expected:
                raise service.DomainError('母版源文件内容已变化', 409)
            verified[identity] = expected
        start, end = row['source_start'], row['source_end']
        frames = row['end_frame'] - row['start_frame']
        if not 0 <= start < end <= duration + 1e-7 or frames < 1:
            raise service.DomainError('母版选用区间越界或不足一帧', 409)
        rate = row.get('playback_rate', 1)
        if (type(rate) not in (int, float) or not .8 <= rate <= 1 or
                (row['kind'] != 'reference' and rate != 1)):
            raise service.DomainError('母版画面倍率无效：原片最低0.8倍，其他素材保持原速', 409)
        key = batch_plans.digest([METHOD, expected, start, end, frames, rate])
        clips[key] = {'key': key, 'asset_id': identity, 'sha256': expected,
                      'path': str(source), 'start': start, 'end': end, 'frames': frames,
                      'playback_rate': rate}
        timeline.append(row | {'clip_key': key, 'frames': frames,
                              'timeline_start_frame': row['start_frame'],
                              'timeline_end_frame': row['end_frame']})
    return clips, [{'id': 'M001', 'frames': plan['frames'],
                    'duration': plan['frames'] / 30, 'timeline': timeline}]


def _audio_sources(identifier, product_id, master):
    audio = master['master_audio']
    structure = master.get('master_structure', {})
    if structure.get('picture_groups') or structure.get('insertions'):
        return {name: master_structure.artifact(identifier, product_id, audio['signature'], source)
                for name, source in [('voiceover.wav', 'master-preview.wav'),
                                     ('zh.srt', 'master-zh.srt'), ('th.srt', 'master-th.srt')]}
    _, root, _, signature = audio_timeline.load(identifier, product_id)
    if signature != master['audio_signature']:
        raise service.DomainError('原口播版本已变化', 409)
    return {name: root / name for name in ('voiceover.wav', 'zh.srt', 'th.srt')}


def start(identifier, product_id, expected_signature):
    with production.LOCK, LOCK:
        master, plan, binding, signature = context(identifier, product_id)
        if signature != expected_signature:
            raise service.DomainError('母版已变化，请刷新后再导出', 409)
        if not plan['can_render_review']:
            raise service.DomainError('母版尚不能完整导出：' + '；'.join(plan['blocking_reasons']), 409)
        root = folder(identifier, signature[:32])
        prior = _state(root)
        if prior['status'] in {'ready', 'running', 'cancelling'}:
            return get(identifier, product_id)
        for kind in KINDS:
            for path in production.root().glob('*/' + kind + '/*/status.json'):
                if batch_render.load(path, {}).get('status') in {'running', 'cancelling'}:
                    raise service.DomainError('已有批次正在导出，请完成或停止后再开始', 409)
        clips, variants = prepare(master, plan)
        sources = _audio_sources(identifier, product_id, master)
        expected = {name: service.file_hash(path) for name, path in sources.items()}
        font = voiced_render.thai_font()
        root.mkdir(parents=True, exist_ok=True)
        for name, path in sources.items():
            shutil.copyfile(path, root / name)
            if service.file_hash(root / name) != expected[name]:
                raise service.DomainError('冻结母版音轨或字幕时文件变化', 409)
        frozen_finishing = None
        if plan.get('finishing'):
            frozen_finishing, hashes = finishing.freeze(root, plan['finishing'], plan['slots'])
            expected.update(hashes)
        with wave.open(str(root / 'voiceover.wav'), 'rb') as stream:
            if (stream.getnchannels(), stream.getsampwidth(), stream.getframerate(), stream.getnframes()) != (1, 2, 32000, plan['total_samples']):
                raise service.DomainError('母版音轨采样与完整时轴不一致', 409)
        frozen = copy.deepcopy(master)
        frozen['audio'].pop('waveform', None)
        frozen['master_audio'].pop('waveform', None)
        project = {'kind': 'master_review', 'final_video': False, 'binding': binding,
                   'render_signature': signature, 'plan': plan, 'master': frozen}
        if frozen_finishing:
            project['finishing'] = frozen_finishing
        # Preserve per-speaker source segments in the downloadable project too.
        _, voice_root, voice_project, voice_signature = audio_timeline.load(identifier, product_id)
        if voice_signature != master['audio_signature']:
            raise service.DomainError('分段口播版本已变化', 409)
        project['voice_sources'] = []
        for slot in voice_project['slots']:
            name = slot['voice']
            target = service.safe_path(root / 'voices' / name, [root / 'voices'])
            source = service.safe_path(voice_root / name, [voice_root])
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            if service.file_hash(target) != slot['voice_sha256']:
                raise service.DomainError('分段口播已变化', 409)
            expected[target.relative_to(root).as_posix()] = slot['voice_sha256']
            project['voice_sources'].append(copy.deepcopy(slot) | {'voice': target.relative_to(root).as_posix()})
        service.atomic_json(root / 'production-project.json', project)
        expected['production-project.json'] = service.file_hash(root / 'production-project.json')
        shutil.copyfile(font['path'], root / 'ThaiFont.ttf')
        if service.file_hash(root / 'ThaiFont.ttf') != font['sha256']:
            raise service.DomainError('泰文字体发生变化', 409)
        if context(identifier, product_id)[3] != signature:
            raise service.DomainError('准备期间母版变化，请刷新后重试', 409)
        run_id = uuid.uuid4().hex
        request = {'run_id': run_id, 'kind': 'master_review', 'method': METHOD,
                   'production_id': identifier, 'product_id': product_id, 'batch_id': signature[:32],
                   'clips': clips, 'variants': variants, 'created': db.now(),
                   'ffmpeg': str(service.settings()['engine'] / 'tools/ffmpeg/bin/ffmpeg.exe'),
                   'cache': str(service.settings()['data'] / 'render-cache'),
                   'audio_signature': master['master_audio']['signature'], 'audio_hashes': expected,
                   'total_samples': plan['total_samples'], 'sample_rate': 32000, 'slots': plan['slots'],
                   'font': {'name': font['name'], 'sha256': font['sha256']},
                   'pending_assets': len(plan['pending_assets']), 'warnings': plan['warnings'],
                   'render_signature': signature, 'binding': binding,
                   'resume_outputs': prior.get('outputs', []) if prior.get('render_signature') == signature else []}
        if frozen_finishing:
            request['finishing'] = frozen_finishing
        service.atomic_json(root / 'request.json', request)
        service.atomic_json(root / 'status.json', {'status': 'running', 'run_id': run_id,
            'render_signature': signature, 'message': '正在导出完整母版内部检查片',
            'done': 0, 'total': 1, 'clips_done': 0, 'clips_total': len(clips), 'outputs': []})
        threading.Thread(target=batch_render.run, args=(root, run_id), daemon=True).start()
        return get(identifier, product_id)


def _owned(identifier, product_id, render_id):
    production.read(identifier, product_id)
    root = folder(identifier, render_id)
    request = batch_render.load(root / 'request.json', {})
    # Playback Range requests must not hash an unrelated ZIP/full project.
    # get() checks the whole package; artifact() checks only the requested file.
    state = batch_render.load(root / 'status.json', {})
    if (request.get('kind') != 'master_review' or request.get('production_id') != identifier or
            request.get('product_id') != product_id or request.get('batch_id') != render_id or
            not state.get('run_id') or state['run_id'] != request.get('run_id')):
        raise service.DomainError('母版导出不存在或不属于当前产品', 404)
    return root, state, request


def cancel(identifier, product_id, render_id):
    with production.LOCK, LOCK:
        root, state, _ = _owned(identifier, product_id, render_id)
        if state['status'] == 'running':
            service.atomic_json(root / 'cancel.json', {'run_id': state['run_id']})
            latest = batch_render.load(root / 'status.json')
            if latest.get('status') == 'running' and latest.get('run_id') == state['run_id']:
                service.atomic_json(root / 'status.json', latest | {'status': 'cancelling', 'message': '正在停止母版导出，已完成缓存保留'})
        return _state(root)


def artifact(identifier, product_id, render_id, name):
    if not re.fullmatch(r'[A-Za-z0-9_.-]+', name):
        raise service.DomainError('导出文件不存在', 404)
    root, state, _ = _owned(identifier, product_id, render_id)
    allowed = {o['name']: o['sha256'] for o in state.get('outputs', [])}
    if state['status'] == 'ready':
        allowed.update({n: h for n, h in state.get('artifact_hashes', {}).items() if n in ARTIFACTS})
    try:
        if name not in allowed or service.file_hash(root / name) != allowed[name]:
            raise OSError('changed')
    except OSError as error:
        raise service.DomainError('母版导出文件未完成、缺失或变化', 404) from error
    return root / name


def recover():
    for path in production.root().glob('*/master-renders/*/status.json'):
        state = batch_render.load(path, {})
        if state.get('status') in {'running', 'cancelling'}:
            service.atomic_json(path, state | {'status': 'failed', 'message': '服务重启中断母版导出，可重试；已完成缓存保留。'})
