"""Export confirmed original-video frameworks as editable local CapCut drafts.

No encoder, TTS call, global draft registration, or production-state mutation.
The legacy native adapter remains a format implementation, never a material source.
"""
import copy
import hashlib
import importlib.util
import io
import json
import math
import re
import shutil
import subprocess
import threading
import time
import uuid
import wave
import zipfile
from pathlib import Path

from . import (audio_timeline, framework_intake, master_alignment, master_workspace, native_picture_export,
               production, service, voiced_render, candidate_adoption, workflow_timing)

VERSION = 'native-framework-alignment-v2-2'
RATE = 32000
TOLERANCE = 1 / RATE + 1e-9
ARTIFACTS = {'framework-project.zip', 'validation.json', 'README.txt'}
ACCEPTANCE_FILE = 'application-acceptance.json'
ACCEPTANCE_ACTIONS = ('opened', 'saved', 'reopened', 'accepted')
ADAPTER_PATH = Path(__file__).resolve().parents[1] / 'deliveries/20261014-original-framework/tools/native_capcut.py'
LOCK = threading.RLock()


def _require(condition, message):
    if not condition:
        raise service.DomainError(message, 409)


def _finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def _digest(value):
    return hashlib.sha256(service.json_text(value).encode('utf-8')).hexdigest()


def _adapter():
    _require(ADAPTER_PATH.is_file(), '原生工程适配器文件缺失。')
    spec = importlib.util.spec_from_file_location('_native_framework_adapter', ADAPTER_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _us(samples):
    return round(samples * 1_000_000 / RATE)


def _audio_spans(rows):
    # Quantize adjacent rows together. Preserve each full WAV duration and
    # strict non-overlap; never repair one boundary by moving it into its peer.
    spans = []
    prior = 0
    for item in rows:
        row = item['row']
        start = max(_us(row['speech_start_sample']), prior)
        duration = _us(row['speech_end_sample']-row['speech_start_sample'])
        spans.append([start, start+duration])
        prior = start+duration
    following = _us(rows[-1]['slot']['end_sample'])
    for span in reversed(spans):
        if span[1] > following:
            shift = span[1]-following
            span[0] -= shift
            span[1] -= shift
        following = span[0]
    for item, (start, end) in zip(rows, spans):
        row = item['row']
        _require(start >= 0 and end > start and
                 abs(start-_us(row['speech_start_sample'])) <= 1_000_000/RATE and
                 abs(end-_us(row['speech_end_sample'])) <= 1_000_000/RATE,
                 f'{row["id"]}：工程时码量化无法在一个采样内保持完整音频，请核对导出时轴。')
    return spans


def _wav_bytes(pcm):
    output = io.BytesIO()
    with wave.open(output, 'wb') as stream:
        stream.setparams((1, 2, RATE, 0, 'NONE', 'not compressed'))
        stream.writeframes(pcm)
    return output.getvalue()


def folder(identifier, export_id):
    if not isinstance(export_id, str) or not re.fullmatch(r'[a-f0-9]{32}', export_id):
        raise service.DomainError('原生工程导出编号无效。', 422)
    return production.folder(identifier) / 'native-framework-exports' / export_id


def _snapshot(identifier, product_id):
    # A replacement draft has a separate strict picture compiler. Automatic
    # alignment still refuses active picture plans; voice review gates remain.
    picture_plan = native_picture_export.prepare(identifier, product_id)
    base = picture_plan['base'] if picture_plan else master_alignment._base(identifier, product_id)
    state, audio_root, project, audio_signature = audio_timeline.load(identifier, product_id)
    value = master_alignment.read(identifier, product_id)
    _require(value is not None, '请先逐段试听确认，并正式应用整条对齐方案后再导出工程。')
    _require(value.get('version') == master_alignment.VERSION, '已应用方案版本不支持此原生工程导出。')
    _require(value.get('production_id') == identifier and value.get('product_id') == product_id, '对齐方案归属不一致。')
    _require(value.get('document_digest') == base.get('document_digest'), '文案已变化，请重新确认并应用对齐方案。')
    _require(value.get('audio_signature') == audio_signature == base.get('audio_signature'), '口播已变化，请重新确认并应用对齐方案。')
    reference = base['reference']
    _require(reference.get('available') and value.get('reference') == master_workspace.reference_binding(reference),
             '原片已变化或不可用，请重新确认并应用对齐方案。')
    _require(not state.get('audio_edit_reviews'), '口播局部修改后尚未完成重新确认。')
    framework_intake.read(reference['intake_id'], product_id)
    source = framework_intake.folder(reference['intake_id']) / 'source.video'
    _require(source.is_file() and service.file_hash(source) == reference['sha256'], '原片内容已变化，请重新核对。')
    adapter = _adapter()
    probe = adapter.probe_video(source, framework_intake.FFMPEG.with_name('ffprobe.exe'))
    _require(abs(probe['duration_us']/1e6-reference['duration']) <= TOLERANCE, '原片时长与已确认方案不一致。')
    rows, slots = value.get('slots', []), project.get('slots', [])
    _require(rows and len(rows) == len(slots) == len(base['slots']), '对齐方案分段数量不完整。')
    _require(project.get('sample_rate') == RATE and type(project.get('total_samples')) is int, '音频采样时轴不完整。')
    source_cursor, target_cursor = 0.0, 0
    prepared = []
    for row, slot, current in zip(rows, slots, base['slots']):
        key = row.get('id', '?')
        _require(key == slot.get('id') == current.get('id'), f'{key}：分段顺序与当前母版不一致。')
        _require(row.get('review_status') == 'confirmed', f'{key}：尚未确认采用。')
        _require(row.get('auditioned') is True, f'{key}：尚未试听。')
        picture, voice = row.get('picture_speed'), row.get('voice_speed')
        _require(_finite(picture) and .8 <= picture <= 1 and _finite(voice) and 1 <= voice <= 1.5,
                 f'{key}：倍速超出原片最低0.8倍、口播最高1.5倍的范围。')
        audition_fields = ('preview_id', 'preview_sha256', 'voice_speed', 'picture_speed',
                           'audio_offset_seconds', 'candidate_ids')
        _require(all(field in row for field in audition_fields),f'{key}：试听参数记录不完整。')
        evidence=None
        if not row.get('audition_binding') and row.get('candidate_adoption_preview'):
            evidence=candidate_adoption.legacy_review_evidence(identifier,product_id,row,
                master_workspace.reference_binding(reference),current.get('zh'),current.get('th'))
        else:
            _require(row.get('audition_binding') == _digest({field: row[field] for field in audition_fields}),
                     f'{key}：参数已不同于已试听确认版本，请重新试听确认。')
        for field, label in (('gap_seconds', '画面缺口'), ('speech_overrun_seconds', '对白末尾尚未对齐')):
            number = row.get(field)
            _require(_finite(number) and 0 <= number <= TOLERANCE, f'{key}：{label}，请先处理。')
        a, b = row.get('source_start'), row.get('source_end')
        _require(_finite(a) and _finite(b) and a >= 0 and b > a and abs(a-source_cursor) <= 1e-7,
                 f'{key}：原片映射存在遗漏、重复或越界。')
        start, end = slot.get('start_sample'), slot.get('end_sample')
        _require(type(start) is int and type(end) is int and start == target_cursor and end > start,
                 f'{key}：母版采样时轴不连续。')
        _require(row.get('start_sample') == start and row.get('end_sample') == end and
                 abs((end-start)/RATE - (b-a)/picture) <= TOLERANCE,
                 f'{key}：原片与口播映射时长不一致。')
        speech_start, speech_end = row.get('speech_start_sample'), row.get('speech_end_sample')
        _require(type(speech_start) is int and type(speech_end) is int and start <= speech_start < speech_end <= end and
                 speech_start == slot.get('speech_start_sample') and speech_end == slot.get('speech_end_sample'),
                 f'{key}：发声时码与已应用音频不一致。')
        for field, expected in (('leading_padding_seconds', (speech_start-start)/RATE),
                                ('trailing_padding_seconds', (end-speech_end)/RATE)):
            _require(_finite(row.get(field)) and abs(row[field]-expected) < 1e-7, f'{key}：发声与静音边界不一致。')
        path = service.safe_path(audio_root / slot['voice'], [audio_root])
        _require(path.is_file() and service.file_hash(path) == slot.get('voice_sha256'), f'{key}：已处理音频内容已变化。')
        with wave.open(str(path), 'rb') as stream:
            _require((stream.getnchannels(), stream.getsampwidth(), stream.getframerate(), stream.getnframes()) ==
                     (1, 2, RATE, end-start), f'{key}：已处理音频格式或时长不一致。')
            pcm = stream.readframes(stream.getnframes())
        first, last = (speech_start-start)*2, (speech_end-start)*2
        _require(len(pcm) == (end-start)*2, f'{key}：已处理音频数据不完整。')
        _require(not any(pcm[:first]) and not any(pcm[last:]), f'{key}：发声区外含非静音，不能自动移除。')
        speech_wav = _wav_bytes(pcm[first:last])
        # The applied bundle is hash-verified above and by audio_timeline.load.
        # Unedited previews may retain RIFF metadata stripped when apply rewrites
        # the padded WAV, so container byte hashes cannot compare these two WAVs.
        _require(speech_end-speech_start == row.get('preview_samples'),
                 f'{key}：已处理音频与确认试听采样数不一致。')
        prepared.append({'row': copy.deepcopy(row), 'slot': copy.deepcopy(slot), 'wav': speech_wav,
                         'review_evidence':evidence})
        source_cursor, target_cursor = b, end
    _require(abs(source_cursor-reference['duration']) <= TOLERANCE and target_cursor == project['total_samples'],
             '原片映射未完整覆盖整条原视频或口播。')
    font = voiced_render.thai_font()
    binding = {'version': VERSION, 'production_id': identifier, 'product_id': product_id,
               'document_digest': base['document_digest'], 'audio_signature': audio_signature,
               'alignment': value, 'reference': master_workspace.reference_binding(reference),
               'adapter_sha256': service.file_hash(ADAPTER_PATH), 'thai_font_sha256': font['sha256']}
    compiled = None
    adapter_path = ADAPTER_PATH
    if picture_plan:
        compiled = native_picture_export.compile(picture_plan, prepared, source, reference, probe)
        from . import native_picture_capcut
        adapter = native_picture_capcut
        adapter_path = Path(adapter.__file__)
        binding.update(picture=picture_plan['binding'], picture_mapping=compiled,
                       picture_export_version=1, adapter_sha256=service.file_hash(adapter_path))
    return {'signature': _digest(binding), 'binding': binding, 'source': source, 'probe': probe,
            'rows': prepared, 'audio_spans': _audio_spans(prepared), 'font': font, 'adapter': adapter,
            'picture': compiled, 'adapter_path': adapter_path,
            'name': str(state.get('document', {}).get('name') or '框架母版')}


def _context(identifier, product_id):
    try:
        return _snapshot(identifier, product_id)
    except (OSError, ValueError, KeyError, TypeError, wave.Error, EOFError, subprocess.SubprocessError) as error:
        raise service.DomainError('原生工程预检未完成：' + str(error), 409) from error


def _state(directory):
    if not directory.exists():
        return {'status': 'not_started'}
    try:
        value = json.loads((directory / 'status.json').read_text(encoding='utf-8'))
        hashes = value['file_hashes']
        _require(value['status'] == 'ready' and ARTIFACTS <= hashes.keys(), '工程文件不完整。')
        for name, expected in hashes.items():
            path = service.safe_path(directory / name, [directory])
            _require(path.is_file() and service.file_hash(path) == expected, '工程文件已变化。')
        return {k: v for k, v in value.items() if k != 'file_hashes'}
    except (OSError, ValueError, KeyError, TypeError, service.DomainError):
        return {'status': 'failed', 'message': '已有工程文件缺失或变化，已保留原目录；请核对后重新导出。'}


def _acceptance_binding(context, directory):
    value = json.loads((directory / 'status.json').read_text(encoding='utf-8'))
    package_hash = value['file_hashes']['framework-project.zip']
    return {'export_id': context['signature'][:32], 'render_signature': context['signature'],
            'package_sha256': package_hash}


def _acceptance_state(context, directory):
    pending = {'status': 'pending', 'events': []}
    if _state(directory).get('status') != 'ready':
        return pending
    binding = _acceptance_binding(context, directory)
    path = directory / ACCEPTANCE_FILE
    if not path.is_file():
        return pending | {'binding': binding}
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
        _require(value.get('schema_version') == 1, '工程验收记录版本无效。')
        _require(value.get('binding') == binding, '工程验收记录已过时，请刷新后重新验收。')
        events = value.get('events')
        _require(isinstance(events, list) and events, '工程验收记录不完整。')
        actions = [event.get('action') for event in events]
        _require(actions == list(ACCEPTANCE_ACTIONS[:len(actions)]), '工程验收记录顺序无效。')
        _require(all(isinstance(event.get('actor'), str) and event['actor'] and
                     isinstance(event.get('at'), (int, float)) and event['at'] > 0 for event in events),
                 '工程验收记录缺少操作证据。')
        _require(value.get('status') == actions[-1], '工程验收记录状态不一致。')
        return {'status': value['status'], 'events': events, 'binding': binding,
                'verified_at': events[-1]['at'] if value['status'] == 'accepted' else None}
    except (OSError, ValueError, KeyError, TypeError, service.DomainError) as error:
        return {'status': 'invalid', 'events': [], 'binding': binding,
                'message': '工程验收记录无效：' + str(error)}


def _response(context, directory):
    acceptance = _acceptance_state(context, directory)
    return _state(directory) | {'kind': 'native_framework', 'render_signature': context['signature'],
        'export_id': context['signature'][:32], 'draft_path': str(directory / 'draft'),
        'app_open_verified': acceptance['status'] == 'accepted', 'application_acceptance': acceptance,
        'readiness': {'can_export': True, 'blocking_reasons': []},
        'picture_review_required': bool(context.get('picture')), 'content_approved': False,
        'explanation': ('包含网页已采用的替换画面；这是待画面验收草稿，不代表用途、动作或品牌已通过审核。' if context.get('picture') else
                        '导出原片、分段口播和可编辑字幕；静态校验通过后仍需在目标 CapCut 版本中打开验收。')}


def get(identifier, product_id):
    production.read(identifier, product_id)  # Preserve ownership/not-found errors.
    with LOCK, production.LOCK:
        try:
            context = _context(identifier, product_id)
            return _response(context, folder(identifier, context['signature'][:32]))
        except (service.DomainError, OSError, ValueError, KeyError, TypeError, wave.Error) as error:
            return {'kind': 'native_framework', 'status': 'blocked', 'render_signature': None,
                    'export_id': None, 'app_open_verified': False,
                    'readiness': {'can_export': False, 'blocking_reasons': [str(error)]}}


def _plan(context, stage):
    audio_rows, video_rows, captions = [], [], {'zh': [], 'th': []}
    (stage / 'prepared').mkdir()
    for index, item in enumerate(context['rows']):
        row, slot = item['row'], item['slot']
        path = stage / 'prepared' / (row['id'] + '.wav')
        path.write_bytes(item['wav'])
        start, end = context['audio_spans'][index]
        video_end = _us(slot['end_sample'])
        source_start = round(row['source_start']*1e6)
        source_end = round(row['source_end']*1e6)
        if index == len(context['rows'])-1:
            source_end = context['probe']['duration_us']
        video_rows.append({'id': row['id'], 'source_start_us': source_start, 'source_end_us': source_end,
            'target_start_us': _us(slot['start_sample']), 'target_end_us': video_end,
            'approved_video_retime': True, 'retime_approval': '已逐段试听并确认采用的对齐方案 ' + context['binding']['alignment']['operation_id']})
        audio_rows.append({'id': row['id'], 'speaker': slot.get('speaker', ''), 'path': str(path),
            'sha256': hashlib.sha256(item['wav']).hexdigest(), 'target_start_us': start, 'target_end_us': end})
        for language in captions:
            text = slot.get(language, '')
            if text.strip():
                captions[language].append({'id': row['id'], 'text': text, 'start_us': start, 'end_us': end})
    plan = {'schema_version': 1, 'name': context['name'], 'fps': 30,
        'canvas': {key: context['probe'][key] for key in ('width', 'height')},
        'original_audio_muted': True, 'source': {'path': str(context['source']), 'sha256': context['binding']['reference']['sha256']},
        'video_segments': video_rows, 'audio_rows': audio_rows, 'captions': captions,
        'fonts': {'th': context['font']}, 'excluded_source_ranges': []}
    if context.get('picture'):
        plan.update(context['picture'],schema_version=2)
        plan['picture_review']={'content_approved':False,'status':'pending','source':'saved_preview'}
    return plan


README = '''镜仓可编辑原生框架工程

本包保留原视频的全部画面，原声默认静音；泰语口播独立分段；中文对照字幕默认隐藏，泰文字幕可编辑。
口播已经完成气口/倍速处理，工程内音频保持 1 倍速，不要再次叠加同一倍率。
画面参数遵守最低0.8倍；原生草稿用微秒时码保存，采样换算仅容许不超过1个音频采样的量化差，不补帧、不重复画面。
本包不包含重新渲染的 MP4，不注册或覆盖 CapCut 现有工程。

验证边界：仅完成工程结构、时码、素材哈希和媒体校验，尚未在目标 CapCut 版本打开验收。
适配目标为 CapCut 9.4；不能据此保证其他版本或剪映直接兼容。
当前机器请使用返回的 draft_path 对应草稿目录，保持目录不变。

若解压或搬到其他目录，草稿绝对媒体路径需重新生成。包内 tools/native_capcut.py 只使用标准 Python：
python tools/native_capcut.py build --plan draft/plan.json --output <新的空草稿目录> --ffprobe <ffprobe程序路径>
不要覆盖旧草稿，不要仅改名后声称素材已重连。命令成功后仍需在 CapCut 中检查并验收。
'''


def start(identifier, product_id, expected_signature, actor='local'):
    with LOCK, production.LOCK:
        context = _context(identifier, product_id)
        _require(expected_signature == context['signature'], '母版已变化，请刷新后再导出。')
        directory = folder(identifier, context['signature'][:32])
        if _state(directory).get('status') == 'ready':
            return _response(context, directory)
        state = production.read(identifier, product_id)
        intake_id = production.reference_intake_id(state)
        operation = None
        if intake_id:
            try:
                operation = workflow_timing.begin(intake_id, product_id, 'project', actor=actor)
                workflow_timing.running(intake_id, product_id, operation)
            except (service.DomainError, OSError):
                operation = None
        try:
            result = _start_impl(identifier, product_id, expected_signature, actor)
        except Exception as error:
            if operation:
                try: workflow_timing.finish(intake_id, product_id, operation, status='failed', detail=str(error))
                except (service.DomainError, OSError): pass
            raise
        if operation:
            try: workflow_timing.finish(intake_id, product_id, operation)
            except (service.DomainError, OSError): pass
        return result


def _start_impl(identifier, product_id, expected_signature, actor='local'):
    with LOCK, production.LOCK:
        context = _context(identifier, product_id)
        _require(expected_signature == context['signature'], '母版已变化，请刷新后再导出。')
        directory = folder(identifier, context['signature'][:32])
        old = _state(directory)
        if old['status'] == 'ready':
            return _response(context, directory)
        _require(not directory.exists(), '已有工程目录已变化；为保护手动编辑，不覆盖该目录。')
        directory.parent.mkdir(parents=True, exist_ok=True)
        stage = directory.parent.parent / ('.nf-' + uuid.uuid4().hex[:12])
        stage.mkdir()
        try:
            plan = _plan(context, stage)
            report = context['adapter'].build(plan, stage / 'draft', framework_intake.FFMPEG.with_name('ffprobe.exe'),
                                              delivery_path=directory / 'draft')
            (stage / 'tools').mkdir()
            shutil.copyfile(context.get('adapter_path', ADAPTER_PATH), stage / 'tools' / 'native_capcut.py')
            readme = README
            if context.get('picture'):
                readme = readme.replace('本包保留原视频的全部画面，原声默认静音；',
                    '本包按网页已采用的画面方案包含原片与替换素材，原声默认静音；')
                readme += '\n替换画面待验收：导出不会自动认定品牌、用途、动作和口型已通过核对。请在 CapCut 中逐段与网页对照。\n'
            (stage / 'README.txt').write_text(readme, encoding='utf-8')
            service.atomic_json(stage / 'validation.json', report | {'binding': context['binding'],
                'export_kind': 'selected_picture_review_draft' if context.get('picture') else 'original_video_and_processed_voice',
                'content_approved':False, 'picture_review_required':bool(context.get('picture')), 'video_rendered': False})
            # Recheck the live binding before making the artifact visible.
            _require(_context(identifier, product_id)['signature'] == context['signature'], '母版在导出期间变化，请刷新后重试。')
            with zipfile.ZipFile(stage / 'framework-project.zip', 'w', zipfile.ZIP_STORED) as archive:
                for path in sorted(stage.rglob('*')):
                    if path.is_file() and path.name != 'framework-project.zip' and 'prepared' not in path.relative_to(stage).parts:
                        archive.write(path, path.relative_to(stage).as_posix())
            hashes = {path.relative_to(stage).as_posix(): service.file_hash(path) for path in stage.rglob('*')
                      if path.is_file() and 'prepared' not in path.relative_to(stage).parts}
            # Only locally created temporary speech copies are removed; copied
            # draft media remain self-contained and hash verified by the adapter.
            shutil.rmtree(stage / 'prepared')
            service.atomic_json(stage / 'status.json', {'status': 'ready', 'file_hashes': hashes,
                'actor': actor, 'validation': report, 'app_open_verified': False})
            _require(not directory.exists(), '导出目录已由其他任务创建，已停止覆盖。')
            stage.rename(directory)
        except (OSError, ValueError, KeyError, TypeError, wave.Error, EOFError, subprocess.SubprocessError) as error:
            raise service.DomainError('原生工程生成未完成，已有文案和口播保持不变：' + str(error), 409) from error
        finally:
            if stage.exists():
                _require(stage.resolve().parent == directory.parent.parent.resolve() and stage.name.startswith('.nf-'),
                         '导出临时目录范围校验失败。')
                shutil.rmtree(stage)
        return _response(context, directory)


def record_application_acceptance(identifier, product_id, export_id, expected_signature, action, actor='local'):
    with LOCK, production.LOCK:
        production.read(identifier, product_id)
        context = _context(identifier, product_id)
        _require(expected_signature == context['signature'], '母版已变化，请刷新后再验收。')
        _require(export_id == context['signature'][:32], '该工程已过时，请刷新后验收当前工程。')
        _require(action in ACCEPTANCE_ACTIONS, '工程验收动作无效。')
        directory = folder(identifier, export_id)
        state = _state(directory)
        _require(state.get('status') == 'ready', state.get('message', '工程文件尚未就绪或已变化。'))
        current = _acceptance_state(context, directory)
        _require(current['status'] != 'invalid', current.get('message', '工程验收记录无效。'))
        current_index = -1 if current['status'] == 'pending' else ACCEPTANCE_ACTIONS.index(current['status'])
        requested_index = ACCEPTANCE_ACTIONS.index(action)
        if requested_index == current_index:
            return _response(context, directory)
        _require(requested_index == current_index + 1,
                 '请按打开、保存、关闭后重开、最终确认的顺序完成工程验收。')
        events = list(current.get('events') or [])
        events.append({'action': action, 'actor': actor, 'at': time.time()})
        service.atomic_json(directory / ACCEPTANCE_FILE, {'schema_version': 1,
            'binding': _acceptance_binding(context, directory), 'status': action, 'events': events})
        return _response(context, directory)


def artifact(identifier, product_id, export_id, name):
    production.read(identifier, product_id)
    if name not in ARTIFACTS:
        raise service.DomainError('原生工程文件不存在。', 404)
    with LOCK, production.LOCK:
        context = _context(identifier, product_id)
        directory = folder(identifier, export_id)
        _require(export_id == context['signature'][:32], '该工程已过时，请重新导出当前母版。')
        _require(_state(directory)['status'] == 'ready', '工程文件尚未就绪或已变化。')
        return directory / name
