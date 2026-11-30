"""A workflow run measures machine work without counting human review gaps."""
import importlib.util
import os
from pathlib import Path
import sys

import pytest

ROOT = Path(os.environ.get('WORKFLOW_TIMING_ROOT', Path(__file__).resolve().parents[1]))
MODULE = ROOT / 'workbench/workflow_timing.py'

if r'G:\素材库工作台' not in sys.path:
    sys.path.insert(0, r'G:\素材库工作台')
import workbench
if str(ROOT / 'workbench') not in workbench.__path__:
    workbench.__path__.insert(0, str(ROOT / 'workbench'))

spec = importlib.util.spec_from_file_location('workbench.workflow_timing_test', MODULE)
t = importlib.util.module_from_spec(spec)
spec.loader.exec_module(t)

INTAKE = 'a' * 32
PRODUCT = 'recProduct'


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(t, '_root', lambda: tmp_path / 'framework-intake')
    return tmp_path


def record(stage, operation, queued, running, finished, status='completed'):
    t.begin(INTAKE, PRODUCT, stage, operation_id=operation, at=queued)
    t.running(INTAKE, PRODUCT, operation, at=running)
    t.finish(INTAKE, PRODUCT, operation, status=status, at=finished)


def test_summary_counts_queue_and_compute_but_excludes_human_gaps(isolated):
    record('source', 'source-1', 10, 12, 20)
    record('copy', 'copy-1', 100, 102, 110)
    record('copy', 'copy-2', 1000, 1003, 1010)

    result = t.summary(INTAKE, PRODUCT)

    assert result['run_id'] == INTAKE
    assert result['stages']['source']['elapsed_seconds'] == pytest.approx(10)
    assert result['stages']['copy']['elapsed_seconds'] == pytest.approx(20)
    assert result['stages']['copy']['queue_seconds'] == pytest.approx(5)
    assert result['stages']['copy']['compute_seconds'] == pytest.approx(15)
    assert result['machine_elapsed_seconds'] == pytest.approx(30)
    assert result['human_wait_excluded'] is True


def test_failed_attempt_is_retained_and_counted_before_success(isolated):
    record('voice', 'voice-1', 20, 21, 25, status='failed')
    record('voice', 'voice-2', 30, 32, 40)

    stage = t.summary(INTAKE, PRODUCT)['stages']['voice']

    assert stage['status'] == 'complete'
    assert stage['attempts'] == 2
    assert stage['failed_attempts'] == 1
    assert stage['elapsed_seconds'] == pytest.approx(15)


def test_events_are_ordered_and_identity_bound(isolated):
    t.begin(INTAKE, PRODUCT, 'project', operation_id='export-1', at=1)
    with pytest.raises(t.service.DomainError, match='顺序'):
        t.finish(INTAKE, PRODUCT, 'export-1', at=2)
    with pytest.raises(t.service.DomainError, match='产品'):
        t.read(INTAKE, 'otherProduct')

