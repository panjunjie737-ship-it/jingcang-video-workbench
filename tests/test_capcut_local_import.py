import importlib
import importlib.util
import json
from pathlib import Path

import pytest
from test_native_framework_export import case, module, wav, start
from workbench import service


@pytest.fixture
def local(case, monkeypatch, tmp_path):
    assert importlib.util.find_spec('workbench.capcut_local_import'), 'local import not implemented'
    mod = importlib.import_module('workbench.capcut_local_import')
    root = tmp_path / 'CapCut Drafts'; root.mkdir()
    config = tmp_path / 'globalSetting'
    config.write_text('[General]\ncurrentCustomDraftPath=' + str(root).replace('\\', '\\\\'), encoding='utf-8')
    monkeypatch.setattr(mod, 'CONFIG_FILE', config)
    exported = start(case)
    return mod, root, exported


def install(local):
    mod, root, exported = local
    return mod.install('p', 'product', exported['render_signature'], str(root), 'tester')


def test_import_rebinds_media_and_preserves_original(local):
    mod, root, exported = local
    old = root / 'existing'; old.mkdir(); (old / 'user.txt').write_text('keep')
    original = Path(exported['draft_path']) / 'draft_content.json'
    before = original.read_bytes()
    result = install(local)
    draft = Path(result['draft_path'])
    assert draft.parent == root and result['status'] == 'imported'
    assert result['app_open_verified'] is False
    content = json.loads((draft / 'draft_content.json').read_text(encoding='utf-8'))
    for material in content['materials']['videos'] + content['materials']['audios']:
        assert Path(material['path']).parent == draft / 'media'
        assert Path(material['path']).is_file()
    assert original.read_bytes() == before
    assert (old / 'user.txt').read_text() == 'keep'
    assert mod.status('p', 'product')['draft_path'] == str(draft)


def test_repeat_does_not_overwrite_capcut_edits(local):
    first = install(local)
    content = Path(first['draft_path']) / 'draft_content.json'
    content.write_text('{"user_edit":true}', encoding='utf-8')
    second = install(local)
    assert first['draft_path'] == second['draft_path']
    assert content.read_text(encoding='utf-8') == '{"user_edit":true}'
    assert len(list(local[1].iterdir())) == 1


def test_capcut_can_assign_its_own_id_without_breaking_repeat_import(local):
    first = install(local)
    meta_path = Path(first['draft_path']) / 'draft_meta_info.json'
    meta = json.loads(meta_path.read_text(encoding='utf-8'))
    meta['draft_id'] = 'CAPCUT-ASSIGNED-ID'
    meta['draft_name'] = 'Renamed by editor'
    meta_path.write_text(json.dumps(meta),encoding='utf-8')
    before = meta_path.read_bytes()
    second = install(local)
    assert second['status'] == 'imported'
    assert meta_path.read_bytes() == before


def test_stale_master_cannot_import(local, case):
    case.applied['operation_id'] = 'f' * 32
    with pytest.raises(service.DomainError): install(local)
    assert list(local[1].iterdir()) == []


def test_changed_target_requires_refresh(local):
    mod, root, exported = local
    with pytest.raises(service.DomainError):
        mod.install('p', 'product', exported['render_signature'], str(root / 'wrong'), 'tester')
    assert list(root.iterdir()) == []


def test_corrupted_export_not_imported(local):
    (Path(local[2]['draft_path']) / 'draft_content.json').write_text('broken')
    with pytest.raises(service.DomainError): install(local)
    assert list(local[1].iterdir()) == []


def test_deleted_import_is_not_silently_recreated(local):
    result = install(local)
    Path(result['draft_path']).rename(local[1] / 'moved-by-user')
    with pytest.raises(service.DomainError): install(local)
    assert len(list(local[1].iterdir())) == 1


def test_ownership_checked(local):
    with pytest.raises(service.DomainError): local[0].status('p', 'other')


def test_invalid_config_blocks_without_writes(local):
    mod, root, exported = local
    mod.CONFIG_FILE.write_text('[General]\ncurrentCustomDraftPath=relative/path')
    assert mod.status('p', 'product')['status'] == 'blocked'
    with pytest.raises(service.DomainError): install(local)
    assert list(root.iterdir()) == []


def test_existing_target_without_receipt_is_not_overwritten(local):
    result = install(local)
    draft = Path(result['draft_path'])
    from workbench import production
    for path in (production.folder('p') / 'local-capcut-imports').glob('*.json'):
        path.unlink()
    before = (draft / 'draft_content.json').read_bytes()
    with pytest.raises(service.DomainError): install(local)
    assert (draft / 'draft_content.json').read_bytes() == before


def test_local_route_rejects_remote_and_arbitrary_paths(local):
    from fastapi.testclient import TestClient
    from workbench.api import app, reviewer
    app.dependency_overrides[reviewer] = lambda: {'id':'tester'}
    try:
        url = '/api/browser/production/p/master/capcut-local?product_id=product'
        client = TestClient(app, client=('192.0.2.1',123), base_url='http://127.0.0.1')
        assert client.get(url).status_code == 403
        # Avoid application lifespan here: this boundary test must not recover tasks.
        client = TestClient(app, client=('127.0.0.1',123), base_url='http://127.0.0.1',headers={'X-Workbench':'1'})
        response = client.post(url, json={'expected_signature':local[2]['render_signature'],
                                         'expected_target':str(local[1]), 'output':'C:/arbitrary'})
        assert response.status_code == 422
    finally:
        app.dependency_overrides.pop(reviewer,None)
