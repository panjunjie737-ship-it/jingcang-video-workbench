"""Isolated evidence/ownership tests; no real registry, media jobs or gateway calls."""
import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

try:
    from workbench import production, service, framework_intake, master_workspace
except ImportError:
    sys.path.insert(0, r'G:\素材库工作台')
    import workbench
    if r'G:\素材库工作台\workbench' not in workbench.__path__:
        workbench.__path__.append(r'G:\素材库工作台\workbench')
    from workbench import production, service, framework_intake, master_workspace

MODULE = Path(__file__).resolve().parents[1] / 'workbench/framework_path.py'
spec = importlib.util.spec_from_file_location('workbench.framework_path', MODULE)
f = importlib.util.module_from_spec(spec)
spec.loader.exec_module(f)

PID = 'ae2d07a1-02f0-5a19-b650-45125b12a9d5'
OTHER = 'fceb0244-e9be-4d59-8bcb-80b075c024d1'
PRODUCT = 'product'
INTAKE = 'a' * 32
BUNDLE = 'b' * 32


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


@pytest.fixture
def case(tmp_path, monkeypatch):
    data = tmp_path / 'data'; data.mkdir()
    delivery = tmp_path / 'deliveries/test-delivery'; delivery.mkdir(parents=True)
    source = data / 'intake' / INTAKE / 'source.video'; source.parent.mkdir(parents=True)
    source.write_bytes(b'original movie')
    original = data / 'framework-production' / PID / 'audio-bundles' / BUNDLE / 'S001.wav'
    original.parent.mkdir(parents=True); original.write_bytes(b'original PCM fixture')
    processed = delivery / 'web-media/S001.wav'; processed.parent.mkdir(parents=True)
    processed.write_bytes(b'processed PCM fixture')
    doc = {'script_zh': '第一句', 'script_th': 'ทดสอบ', 'start': 0, 'end': 2,
           'edit_notes': '说话人：房东；剧情身份：房东'}
    state = {'id': PID, 'product_id': PRODUCT, 'name': 'registered framework', 'stage': 'audio_ready',
             'audio_bundle': BUNDLE, 'voices': {'房东': 'voice-a'},
             'document': {'source_note': '提取任务 ' + INTAKE, 'segments': [doc]}}
    other = copy.deepcopy(state); other.update(id=OTHER, name='separate framework')
    other['document']['segments'] = [dict(doc, script_zh='另一个第一句'), dict(doc, script_zh='另一个第二句')]
    states = {PID: state, OTHER: other}

    def owner(identifier, product):
        if identifier not in states:
            raise service.DomainError('制作任务不存在', 404)
        if states[identifier]['product_id'] != product:
            raise service.DomainError('任务不属于该产品', 409)
        return copy.deepcopy(states[identifier])

    monkeypatch.setattr(production, 'read', owner)
    monkeypatch.setattr(production, 'folder', lambda identifier: data / 'framework-production' / identifier)
    monkeypatch.setattr(service, 'settings', lambda: {'data': data})
    monkeypatch.setattr(framework_intake, 'folder', lambda identifier: data / 'intake' / identifier)
    monkeypatch.setattr(framework_intake, 'read', lambda identifier, product: {} if (identifier, product) == (INTAKE, PRODUCT) else (_ for _ in ()).throw(service.DomainError('来源不属于该产品', 409)))
    monkeypatch.setattr(master_workspace, 'reference', lambda s: {'url': '/own/' + s['id'], 'available': True, 'duration': 2})
    frozen_row = {'id': 'S001', 'speaker': '房东', 'zh': '第一句', 'th': 'ทดสอบ', 'voice_id': 'voice-a',
                  'path': 'F:/ignored-not-read.wav', 'sha256': digest(original), 'samples': 96000,
                  'sample_rate': 32000, 'duration_us': 3000000, 'reference_start_us': 0, 'reference_end_us': 2000000}
    frozen = {'production_id': PID, 'audio_bundle': BUNDLE, 'source': {'path': 'F:/ignored-source',
              'duration_us': 2000000, 'sha256': digest(source)}, 'audio_rows': [frozen_row]}
    plan = {'name': 'actual native project name', 'provenance': {'production_id': PID}, 'source': frozen['source'], 'audio_rows': [
            {'id': 'S001', 'speaker': '房东', 'voice_id': 'voice-a', 'path': 'C:/Temp/not-read.wav',
             'sha256': digest(processed), 'target_start_us': 0, 'target_end_us': 2400000}],
            'video_segments': [{'id': 'S001', 'source_start_us': 0, 'source_end_us': 2000000,
                                'target_start_us': 0, 'target_end_us': 2400000}]}
    report = {'source_sha256': digest(source), 'source_seconds': 2, 'original_voice_seconds': 3,
              'processed_voice_seconds': 2.4, 'timeline_seconds': 2.4, 'removed_pause_seconds': .12,
              'source_frames_excluded': 0, 'audio_rows': [{'id': 'S001', 'original_sha256': digest(original),
                'output_sha256': digest(processed), 'original_samples': 96000, 'kept_samples': 92160,
                'output_samples': 76800, 'output_seconds': 2.4, 'tempo_filter': 1.2, 'video_speed': 2/2.4,
                'cut_seconds': .12}]}
    for key, name in f.PUBLIC_FILES.items():
        (delivery / name).write_bytes(('fixture ' + key).encode())
    validation = {'native_validation': {'status': 'static_checks_passed'},
                  'preview_sha256': digest(delivery / f.PUBLIC_FILES['preview']),
                  'backup_sha256': digest(delivery / f.PUBLIC_FILES['project']),
                  'actual_app_open_verified': False, 'save_reopen_verified': False}
    evidence = dict(input=frozen, plan=plan, processing=report, validation=validation,
                    preview={'full_decode_passed': True, 'output_sha256': validation['preview_sha256']})
    for key, name in f.EVIDENCE.items(): write(delivery / name, evidence[key])
    entry = {'production_id': PID, 'product_id': PRODUCT, 'directory': 'test-delivery',
             'source_intake_id': INTAKE, 'native_save_path': 'F:/display-only/project',
             'evidence_sha256': {key: digest(delivery / name) for key, name in f.EVIDENCE.items()},
             'artifact_sha256': {key: digest(delivery / name) for key, name in f.PUBLIC_FILES.items()}}
    registry = data / 'framework-path-deliveries.json'
    write(registry, {'schema': 1, 'deliveries': [entry]})
    f._cached_hash.cache_clear()
    return SimpleNamespace(data=data, delivery=delivery, states=states, original=original, processed=processed,
                           source=source, entry=entry, registry=registry, evidence=evidence)


def test_current_delivery_is_process_evidence_not_fake_acceptance(case):
    before = {p: digest(p) for p in case.data.rglob('*') if p.is_file()}
    value = f.get(PID, PRODUCT)
    assert value['available'] and value['current'] and not value['stale']
    assert value['status'] == 'current' and value['summary']['segment_count'] == 1
    assert value['summary']['slowed_count'] == 1
    assert value['artifacts']['project_name'] == 'actual native project name'
    assert value['rows'][0]['original_seconds'] == 3
    assert value['rows'][0]['processed_seconds'] == 2.4
    assert value['rows'][0]['tempo'] == 1.2
    assert value['checks']['static_export'] is True and value['checks']['preview_decode'] is True
    assert all(value['checks'][k] is False for k in ('app_open', 'save_reopen', 'final_acceptance'))
    assert value['checks']['acceptance_status'] == 'pending'
    assert value['source']['url'] == f'/api/browser/intake/{INTAKE}/media?product_id={PRODUCT}'
    assert f.file(PID, PRODUCT, 'original-S001') == case.original
    assert f.file(PID, PRODUCT, 'processed-S001') == case.processed
    assert f.file(PID, PRODUCT, 'project') == case.delivery / f.PUBLIC_FILES['project']
    assert {p: digest(p) for p in case.data.rglob('*') if p.is_file()} == before


def test_unregistered_production_never_borrows_registered_result(case):
    value = f.get(OTHER, PRODUCT)
    assert not value['available'] and not value['current'] and value['status'] == 'current_progress'
    assert value['progress']['measured_full_run'] is False
    assert value['issues'][0]['code'] == 'current_progress'
    assert value['name'] == 'separate framework' and value['summary']['segment_count'] == 2
    assert value['rows'][0]['zh'] == '另一个第一句' and value['rows'][1]['zh'] == '另一个第二句'
    assert value['source']['url'] == '/own/' + OTHER
    assert value['artifacts']['preview_url'] is None and value['artifacts']['save_path'] is None
    with pytest.raises(service.DomainError) as error:
        f.file(OTHER, PRODUCT, 'preview')
    assert error.value.status == 404


def test_ownership_precedes_registry_access(case, monkeypatch):
    monkeypatch.setattr(f, '_entry', lambda *args: pytest.fail('must not reach registry'))
    for call in (lambda: f.get(PID, 'foreign'), lambda: f.file(PID, 'foreign', 'preview')):
        with pytest.raises(service.DomainError, match='不属于'):
            call()


@pytest.mark.parametrize('change,code', [
    (lambda s: s['document']['segments'][0].update(script_th='新文案'), 'copy_changed'),
    (lambda s: s['document']['segments'][0].update(start=.1), 'copy_changed'),
    (lambda s: s['document']['segments'][0].update(edit_notes='说话人：新角色；'), 'voices_changed'),
    (lambda s: s['voices'].update(房东='voice-b'), 'voices_changed'),
    (lambda s: s.update(audio_bundle='c'*32), 'audio_version_changed'),
    (lambda s: s.update(stage='voice_setup'), 'audio_version_changed'),
    (lambda s: s['document'].update(source_note='提取任务 ' + 'd'*32), 'source_changed'),
])
def test_changed_current_inputs_are_historical(case, change, code):
    change(case.states[PID])
    value = f.get(PID, PRODUCT)
    assert value['available'] and value['stale'] and not value['current'] and value['status'] == 'historical'
    assert code in {x['code'] for x in value['issues']}
    assert value['rows'][0]['th'] == 'ทดสอบ'
    assert f.file(PID, PRODUCT, 'processed-S001') == case.processed


def test_changed_original_audio_cannot_masquerade_as_current(case):
    case.original.write_bytes(b'changed original audio')
    value = f.get(PID, PRODUCT)
    assert value['stale'] and not value['current']
    assert value['rows'][0]['original_audio_url'] is None
    with pytest.raises(service.DomainError, match='发生变化'):
        f.file(PID, PRODUCT, 'original-S001')


def test_missing_processed_audio_is_visible_incomplete(case):
    case.processed.unlink()
    value = f.get(PID, PRODUCT)
    assert value['available'] and not value['stale'] and not value['current']
    assert value['status'] == 'incomplete' and value['rows'][0]['processed_audio_url'] is None
    with pytest.raises(service.DomainError) as error:
        f.file(PID, PRODUCT, 'processed-S001')
    assert error.value.status == 404


def test_changed_source_or_public_artifact_is_not_linked(case):
    case.source.write_bytes(b'different video')
    (case.delivery / f.PUBLIC_FILES['preview']).write_bytes(b'changed preview')
    value = f.get(PID, PRODUCT)
    assert value['stale'] and value['source']['url'] is None and value['artifacts']['preview_url'] is None
    with pytest.raises(service.DomainError, match='发生变化'):
        f.file(PID, PRODUCT, 'preview')


@pytest.mark.parametrize('artifact', ['../state.json', 'original-S001/../../secret', 'processed-S999',
                                       'C:\\secret.wav', 'native_manifest.json', 'input', 'source'])
def test_fixed_artifact_allowlist_rejects_path_injection(case, artifact):
    with pytest.raises(service.DomainError) as error:
        f.file(PID, PRODUCT, artifact)
    assert error.value.status == 404


def test_registry_cannot_point_outside_deliveries(case):
    case.entry['directory'] = '../private'
    write(case.registry, {'schema': 1, 'deliveries': [case.entry]})
    for call in (lambda: f.get(PID, PRODUCT), lambda: f.file(PID, PRODUCT, 'preview')):
        with pytest.raises(service.DomainError, match='登记无效'):
            call()
    with pytest.raises(service.DomainError, match='超出交付目录'):
        f._bounded(case.delivery, '../private')


def test_invalid_evidence_is_not_fallback_success(case):
    (case.delivery / f.EVIDENCE['plan']).write_bytes(b'{broken')
    value = f.get(PID, PRODUCT)
    assert not value['available'] and not value['current'] and value['status'] == 'incomplete'
    with pytest.raises(service.DomainError, match='证据缺失或变化'):
        f.file(PID, PRODUCT, 'preview')


def test_missing_registry_does_not_assume_existing_delivery(case):
    case.registry.unlink()
    value = f.get(PID, PRODUCT)
    assert value['status'] == 'current_progress' and value['artifacts']['project_url'] is None
    assert value['progress']['measured_full_run'] is False


def test_unverified_boolean_alone_never_claims_application_acceptance(case):
    case.evidence['validation']['actual_app_open_verified'] = True
    case.evidence['validation']['save_reopen_verified'] = True
    target = case.delivery / f.EVIDENCE['validation']
    write(target, case.evidence['validation'])
    case.entry['evidence_sha256']['validation'] = digest(target)
    write(case.registry, {'schema': 1, 'deliveries': [case.entry]})
    value = f.get(PID, PRODUCT)
    assert all(value['checks'][k] is False for k in ('app_open', 'save_reopen', 'final_acceptance'))


def test_changed_subtitle_is_not_downloadable(case):
    (case.delivery / f.PUBLIC_FILES['subtitles-th']).write_bytes(b'changed subtitle')
    value = f.get(PID, PRODUCT)
    assert not value['current'] and value['artifacts']['subtitles_th_url'] is None
    with pytest.raises(service.DomainError, match='发生变化'):
        f.file(PID, PRODUCT, 'subtitles-th')
