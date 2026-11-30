"""Policy, structure API and historical exports share a persisted story group."""
import copy
import json

import pytest

from test_workbench import context
from test_master_workspace import setup_master, body_for
import test_voiced_api
from workbench import master_structure, master_workspace, material_plan
from workbench import production, product_browser, service


def continuous_master(context, monkeypatch):
    setup = setup_master(context, monkeypatch)
    identifier, product, options, signature, audio, root = setup
    state = production.read(identifier, product)
    ranges = [(0, 2.6), (2.6, 4.2), (4.8, 8.2),
              (20.4, 21.4), (21.4, 22.4), (22.4, 23.4)]
    for row, (start, end) in zip(state['document']['segments'], ranges):
        row.update(start=start, end=end)
    production.write(state)
    monkeypatch.setattr(master_workspace, 'video_duration', lambda source: 30.0)
    # Source editor in the batch fixture must reflect its test-only reference
    # metadata, before generating the historical batch used below.
    monkeypatch.setattr(material_plan, 'context', lambda i, p: (
        production.read(i, p), product_browser.association(p)))
    plan_path = material_plan.path(identifier)
    plan = json.loads(plan_path.read_text(encoding='utf-8'))
    plan['framework_digest'] = material_plan.fingerprint(state['document'])
    service.atomic_json(plan_path, plan)
    return setup


def group_request(base, revision=0):
    return {'revision': revision, 'document_digest': base['document_digest'],
            'audio_signature': base['audio_signature'],
            'reference': master_structure._reference(base['reference']),
            'insertions': [], 'picture_groups': [{
                'id': 'G001', 'slot_ids': ['S001', 'S002', 'S003'],
                'reference_start': 0, 'reference_end': 20.4, 'mode': 'locked',
                'reason': '完整保留开头剧情'}]}


def test_saved_group_rejects_nonlocked_member_policy_without_partial_writes(context, monkeypatch):
    identifier, product, _, _, _, root = continuous_master(context, monkeypatch)
    client = context[0]
    url = '/api/browser/production/' + identifier + '/master'
    query = {'product_id': product}
    base = client.get(url, params=query).json()
    response = client.put(url + '/structure', params=query, json=group_request(base))
    assert response.status_code == 200, response.text
    policy = body_for(base)
    saved = client.put(url, params=query, json=policy)
    assert saved.status_code == 200, saved.text
    policy['revision'] = saved.json()['policy']['revision']
    protected = [root / 'state.json', master_workspace.path(identifier),
                 master_structure.path(identifier), root / 'voiceover.wav',
                 material_plan.path(identifier)]
    before = {path: path.read_bytes() for path in protected}
    for slot_id in ('S001', 'S002', 'S003'):
        for mode in ('replaceable', 'review'):
            changed = copy.deepcopy(policy)
            next(s for s in changed['slots'] if s['id'] == slot_id)['mode'] = mode
            with pytest.raises(service.DomainError, match='连续剧情组') as error:
                master_workspace.save(identifier, product, changed, context[2])
            assert error.value.status == 409
            rejected = client.put(url, params=query, json=changed)
            assert rejected.status_code == 409 and '连续剧情组' in rejected.text
            assert {path: path.read_bytes() for path in protected} == before
    # The group guard is scoped: an unrelated segment may still be changed.
    policy['slots'][3]['mode'] = 'replaceable'
    changed = client.put(url, params=query, json=policy)
    assert changed.status_code == 200, changed.text
    result = changed.json()
    assert [s['mode'] for s in result['slots'][:3]] == ['locked'] * 3
    assert result['slots'][3]['mode'] == 'replaceable'
    assert result['policy']['revision'] == 2


def test_structure_api_omission_retains_group_and_explicit_empty_removes_it(context, monkeypatch):
    identifier, product, _, _, _, _ = continuous_master(context, monkeypatch)
    client = context[0]
    url = '/api/browser/production/' + identifier + '/master'
    query = {'product_id': product}
    base = client.get(url, params=query).json()
    initial = group_request(base)
    first = client.put(url + '/structure', params=query, json=initial)
    assert first.status_code == 200, first.text
    first_value = first.json()['master_structure']
    assert first_value['revision'] == 1 and first_value['picture_groups'][0]['id'] == 'G001'
    with pytest.raises(service.DomainError, match='剧情组'):
        master_workspace.ensure_batch_generation_allowed(identifier, product)
    old_caller = copy.deepcopy(initial)
    old_caller.update(revision=1)
    del old_caller['picture_groups']
    second = client.put(url + '/structure', params=query, json=old_caller)
    assert second.status_code == 200, second.text
    second_value = second.json()['master_structure']
    assert second_value['revision'] == 2
    assert second_value['picture_groups'] == first_value['picture_groups']
    assert second_value['signature'] == first_value['signature']
    cleared = client.put(url + '/structure', params=query,
                         json=old_caller | {'revision': 2, 'picture_groups': []})
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()['master_structure']['picture_groups'] == []
    assert cleared.json()['master_structure']['revision'] == 3
    assert cleared.json()['master_duration'] == base['audio']['duration']
    assert master_structure.read(identifier, product)['picture_groups'] == []
    master_workspace.ensure_batch_generation_allowed(identifier, product)
    # Explicit removal really releases the per-slot group restriction.
    result = client.put(url, params=query, json=body_for(base, mode='review'))
    assert result.status_code == 200, result.text


def test_saved_group_blocks_generation_not_history_status_or_range_download(context, monkeypatch):
    identifier, product, options, signature, audio, _ = continuous_master(context, monkeypatch)
    monkeypatch.setattr(test_voiced_api, 'arranged', lambda *args, **kwargs:
                        (identifier, product, options, signature, audio))
    (_, _, _, _, batch_url, query, batch), _, contents = test_voiced_api.completed_outputs(context, monkeypatch)
    client = context[0]
    url = '/api/browser/production/' + identifier + '/master'
    base = client.get(url, params=query).json()
    saved = client.put(url + '/structure', params=query, json=group_request(base))
    assert saved.status_code == 200, saved.text
    blocked = client.post(batch_url, params=query, json=options)
    assert blocked.status_code == 409 and '剧情组' in blocked.text
    for stale in (False, True):
        if stale:
            signature['signature'] = 'f' * 64
        loaded = client.get(batch_url + '/' + batch['id'], params=query)
        assert loaded.status_code == 200 and loaded.json()['stale'] is stale
        listed = client.get(batch_url, params=query)
        assert listed.status_code == 200 and listed.json()['items'][0]['id'] == batch['id']
        status = client.get(batch_url + '/' + batch['id'] + '/render', params=query)
        assert status.status_code == 200 and status.json()['status'] == 'ready'
        assert status.json()['stale'] is stale
        for path in ('/files/', '/render/files/'):
            downloaded = client.get(batch_url + '/' + batch['id'] + path + 'V001-voiced.mp4',
                                    params=query, headers={'Range': 'bytes=0-3'})
            assert downloaded.status_code == 206 and downloaded.content == b'0123'
        packaged = client.get(batch_url + '/' + batch['id'] + '/files/voiced-videos.zip', params=query)
        assert packaged.status_code == 200 and packaged.content == contents['voiced-videos.zip']
    assert client.get(batch_url + '/' + batch['id'] + '/files/V001-voiced.mp4',
                      params={'product_id': 'foreign'}).status_code == 409
