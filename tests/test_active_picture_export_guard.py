"""The single-source exporter must not silently omit saved picture choices."""
import copy

import pytest

from workbench import master_alignment as alignment, native_framework_export, service


def master_base():
    return {'stale': False, 'audio': {'ready': True}, 'reference': {'available': True},
            'master_structure': {'stale': False, 'insertions': [], 'picture_groups': []}}


def picture_view(*, saved=False, assigned=None, slots=None, stale=False, groups=None):
    return {'saved': saved, 'stale': stale, 'assigned_slots': assigned or [],
            'slots': slots or [], 'group_media': groups or []}


@pytest.fixture
def pictures(monkeypatch):
    base = master_base()
    view = picture_view()
    monkeypatch.setattr(alignment.production, 'read',
                        lambda *_: {'id': 'production', 'product_id': 'product'})
    monkeypatch.setattr(alignment.master_workspace, 'get', lambda *_: copy.deepcopy(base))
    monkeypatch.setattr(alignment.master_structure, 'enrich', lambda _i, _p, value: value)
    monkeypatch.setattr(alignment.master_picture, 'get', lambda *_: copy.deepcopy(view))
    return base, view


@pytest.mark.parametrize('view', [
    picture_view(saved=True, assigned=['S001'], slots=[{
        'id': 'S001', 'status': 'assigned', 'applied': True, 'stale': False,
        'segments': [{'kind': 'asset', 'start_sample': 0, 'end_sample': 32000}]}]),
    picture_view(saved=True, assigned=['S001'], slots=[{
        'id': 'S001', 'status': 'assigned', 'applied': True, 'stale': False,
        'segments': [{'kind': 'reference', 'source_start': 7, 'source_end': 8,
                      'start_sample': 0, 'end_sample': 32000}]}]),
    picture_view(saved=True, assigned=['S001'], stale=True, slots=[{
        'id': 'S001', 'status': 'stale', 'applied': False, 'stale': True, 'segments': []}]),
], ids=['adopted-asset', 'manual-reference-range', 'stale-saved-choice'])
def test_original_alignment_and_export_reject_saved_picture_choices(pictures, view, monkeypatch):
    _, current = pictures
    current.update(view)
    original = copy.deepcopy(current)
    # Export must fail at the actual shared guard, before reading audio, probing
    # media, or creating a draft; do not stub _base as the old exporter fixture did.
    def forbidden(*_):
        pytest.fail('A single-source export reached audio processing despite a saved picture plan')
    monkeypatch.setattr(native_framework_export.audio_timeline, 'load', forbidden)
    with pytest.raises(service.DomainError) as caught:
        alignment._base('production', 'product')
    assert caught.value.status == 409
    status = native_framework_export.get('production', 'product')
    assert status['status'] == 'blocked'
    assert status['readiness']['can_export'] is False
    assert current == original


@pytest.mark.parametrize('view', [
    picture_view(),
    picture_view(slots=[{'id': 'S001', 'status': 'unassigned', 'applied': False,
                        'stale': False, 'segments': []}]),
    picture_view(saved=True, slots=[{'id': 'S001', 'status': 'locked', 'applied': False,
                                    'stale': False, 'segments': []}]),
    picture_view(saved=True, stale=True, slots=[{'id': 'S001', 'status': 'unassigned',
                                              'applied': False, 'stale': False, 'segments': []}]),
], ids=['no-plan', 'original-only', 'explicitly-empty-plan', 'obsolete-empty-plan'])
def test_original_picture_without_saved_selection_still_reaches_alignment(pictures, view):
    base, current = pictures
    current.update(view)
    original = copy.deepcopy(current)
    assert alignment._base('production', 'product') == base
    assert current == original


def test_rendered_segments_without_assignment_summary_cannot_bypass_guard(pictures):
    _, current = pictures
    current.update(picture_view(saved=True, slots=[{
        'id': 'S001', 'status': 'assigned', 'applied': True, 'stale': False,
        'segments': [{'kind': 'asset', 'start_sample': 0, 'end_sample': 32000}]}]))
    with pytest.raises(service.DomainError) as caught:
        alignment._base('production', 'product')
    assert caught.value.status == 409


def test_saved_group_media_cannot_be_silently_replaced_by_original_source(pictures):
    _, current = pictures
    current.update(picture_view(saved=True, groups=[{'group_id': 'G001', 'applied': True}]))
    with pytest.raises(service.DomainError) as caught:
        alignment._base('production', 'product')
    assert caught.value.status == 409
