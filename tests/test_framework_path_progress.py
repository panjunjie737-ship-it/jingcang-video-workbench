"""Current production progress is visible without inventing delivery evidence."""
import importlib.util
import os
from pathlib import Path
import sys

import pytest

ROOT = Path(os.environ.get('FRAMEWORK_PATH_ROOT', Path(__file__).resolve().parents[1]))
MODULE = ROOT / 'workbench/framework_path.py'

if r'G:\素材库工作台' not in sys.path:
    sys.path.insert(0, r'G:\素材库工作台')
import workbench
if str(ROOT / 'workbench') not in workbench.__path__:
    workbench.__path__.insert(0, str(ROOT / 'workbench'))
from workbench import master_alignment, native_framework_export

spec = importlib.util.spec_from_file_location('workbench.framework_path_progress_test', MODULE)
f = importlib.util.module_from_spec(spec)
spec.loader.exec_module(f)

PID = 'f9f8ff02-c94a-4712-8bd1-6e58047c4142'
PRODUCT = 'rec2893Bk7mIah'
INTAKE = '3f31f523b57a40fa8bae9fdca3fe4fdd'


def state():
    return {
        'id': PID, 'product_id': PRODUCT, 'name': '眼膜贴口播文案',
        'stage': 'audio_ready', 'completed_segments': 40,
        'document': {
            'source_note': '提取任务 ' + INTAKE,
            'segments': [
                {'script_zh': f'中文{i}', 'script_th': f'ไทย{i}', 'start': i, 'end': i + 1,
                 'edit_notes': '说话人：主播；'} for i in range(40)
            ],
        },
    }


@pytest.fixture
def current(monkeypatch):
    calls = []
    monkeypatch.setattr(f, 'master_alignment', master_alignment, raising=False)
    monkeypatch.setattr(f, 'native_framework_export', native_framework_export, raising=False)

    def read(identifier, product_id):
        calls.append(('owner', identifier, product_id))
        if product_id != PRODUCT:
            raise f.service.DomainError('任务不属于该产品', 409)
        return state()

    monkeypatch.setattr(f.production, 'read', read)
    monkeypatch.setattr(f, '_entry', lambda *args: (calls.append(('registry',)) or (None, None)))
    monkeypatch.setattr(f.master_workspace, 'reference', lambda value: {
        'url': '/source', 'available': True, 'duration': 192.13, 'intake_id': INTAKE,
    })
    monkeypatch.setattr(f.framework_intake, 'read', lambda *args: {
        'status': 'ready', 'duration': 192.13,
        'copy': {'stage': 'classified', 'classification': {'basis': 'current'}},
        'history': [
            {'stage': 'transcribing', 'at': 100.0},
            {'stage': 'ready', 'at': 220.120622},
        ],
    })
    monkeypatch.setattr(f.master_alignment, 'status', lambda *args: {
        'plan': {'slots': [{'id': f'S{i:03d}', 'review_status': 'confirmed'} for i in range(1, 41)]},
        'applied': {'operation_id': 'op', 'summary': {'after_duration': 206.4}},
        'confirmed_adjustments': [{'slot_id': f'S{i:03d}'} for i in range(1, 41)],
    })
    monkeypatch.setattr(f.native_framework_export, 'get', lambda *args: {
        'status': 'ready', 'export_id': 'abc', 'app_open_verified': False,
        'readiness': {'can_export': True, 'blocking_reasons': []},
    })
    return calls


def test_unregistered_current_production_reports_real_progress_without_fake_timing(current):
    value = f.get(PID, PRODUCT)
    progress = value['progress']
    assert value['available'] is False
    assert value['status'] == 'current_progress'
    assert value['issues'][0]['code'] == 'current_progress'
    assert progress['measured_full_run'] is False
    assert progress['stages']['source']['status'] == 'complete'
    assert progress['stages']['source']['elapsed_seconds'] == pytest.approx(120.120622)
    assert progress['stages']['source']['timing_basis'] == 'recorded_stage_history_cache_unknown'
    assert progress['stages']['voice']['status'] == 'complete'
    assert progress['stages']['voice']['completed'] == 40
    assert progress['stages']['alignment']['status'] == 'complete'
    assert progress['stages']['alignment']['confirmed'] == 40
    assert progress['stages']['project']['status'] == 'acceptance_pending'
    assert progress['stages']['project']['app_open_verified'] is False
    assert progress['stages']['project']['elapsed_seconds'] is None
    assert 'CapCut' in progress['stages']['project']['message']
    assert current[0][0] == 'owner' and current[1][0] == 'registry'


def test_ownership_is_checked_before_progress_dependencies(monkeypatch):
    monkeypatch.setattr(f.production, 'read', lambda *args: (_ for _ in ()).throw(f.service.DomainError('任务不属于该产品', 409)))
    monkeypatch.setattr(f, '_entry', lambda *args: pytest.fail('ownership must precede registry'))
    monkeypatch.setattr(f.framework_intake, 'read', lambda *args: pytest.fail('must not inspect intake'))
    with pytest.raises(f.service.DomainError, match='不属于'):
        f.get(PID, 'foreign')


def test_blocked_export_is_reported_as_blocked_not_complete(current, monkeypatch):
    monkeypatch.setattr(f.native_framework_export, 'get', lambda *args: {
        'status': 'blocked', 'app_open_verified': False,
        'readiness': {'can_export': False, 'blocking_reasons': ['口播参数已变化']},
    })
    project = f.get(PID, PRODUCT)['progress']['stages']['project']
    assert project['status'] == 'blocked'
    assert project['blocking_reasons'] == ['口播参数已变化']
    assert project['elapsed_seconds'] is None


def test_common_run_ledger_reports_machine_elapsed_without_waiting_for_capcut(current, monkeypatch):
    monkeypatch.setattr(f, 'workflow_timing', type('Timing', (), {'summary': staticmethod(lambda *args: {
        'run_id': INTAKE, 'machine_elapsed_seconds': 287.5, 'queue_seconds': 12.5,
        'compute_seconds': 275.0, 'human_wait_excluded': True,
        'stages': {
            'source': {'status': 'complete', 'elapsed_seconds': 70.0, 'queue_seconds': 2.0, 'compute_seconds': 68.0},
            'copy': {'status': 'complete', 'elapsed_seconds': 80.0, 'queue_seconds': 5.0, 'compute_seconds': 75.0},
            'voice': {'status': 'complete', 'elapsed_seconds': 90.0, 'queue_seconds': 5.0, 'compute_seconds': 85.0},
            'process': {'status': 'complete', 'elapsed_seconds': 20.0, 'queue_seconds': 0.5, 'compute_seconds': 19.5},
            'alignment': {'status': 'complete', 'elapsed_seconds': 15.0, 'queue_seconds': 0.0, 'compute_seconds': 15.0},
            'project': {'status': 'complete', 'elapsed_seconds': 12.5, 'queue_seconds': 0.0, 'compute_seconds': 12.5},
        },
    })}), raising=False)

    progress = f.get(PID, PRODUCT)['progress']

    assert progress['measured_full_run'] is True
    assert progress['machine_elapsed_seconds'] == pytest.approx(287.5)
    assert progress['target_seconds'] == 300
    assert progress['target_met'] is True
    assert progress['stages']['source']['elapsed_seconds'] == pytest.approx(150.0)
    assert progress['stages']['project']['elapsed_seconds'] == pytest.approx(12.5)
    assert progress['stages']['project']['status'] == 'acceptance_pending'
