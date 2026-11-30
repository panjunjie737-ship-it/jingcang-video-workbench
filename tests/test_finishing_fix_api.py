"""Authenticated HTTP acceptance of the three scoped finishing fixes.

All production/media fixtures live under pytest's temporary directory. No
gateway, paid service, real project state or genuine narration is accessed.
"""
import base64
import copy

import pytest

from workbench import finishing as f, finishing_packaging as p
from test_workbench import context
from test_finishing import case, body, FF
from test_packaging_manual import product_png


@pytest.fixture
def api_case(context, case):
    if not FF.exists(): pytest.skip('local FFmpeg required')
    client, _, _, _ = context
    return client, case


BASE = '/api/browser/production/p/finishing'
PARAMS = {'product_id': 'product'}


def uploaded(client):
    source = product_png()[0]
    result = client.post(BASE+'/images', params=PARAMS, json={
        'filename': 'product.png', 'content_base64': base64.b64encode(source).decode('ascii')})
    assert result.status_code == 200, result.text
    return result.json(), source


def test_caption_wrap_http_accepts_unsaved_draft_without_writing(api_case):
    client, case = api_case
    value = client.get(BASE, params=PARAMS).json()
    payload = {key: copy.deepcopy(value[key]) for key in ('revision', 'master_signature', 'captions', 'style')}
    payload['style'].update(font_size=32, margin_l=180, margin_r=180)
    text = 'ฉันจะพาเพื่อนร่วมห้องหนุ่มหล่อสองคนมาอยู่ร่วมกับคุณ'
    payload['captions'][0]['text'] = text
    result = client.post(BASE+'/captions/wrap', params=PARAMS, json=payload)
    assert result.status_code == 200, result.text
    wrapped = result.json()['captions'][0]
    assert '\n' in wrapped['text'] and wrapped['text'].replace('\n', '') == text
    assert {key: wrapped[key] for key in ('slot_id', 'start', 'end')} == {
        key: payload['captions'][0][key] for key in ('slot_id', 'start', 'end')}
    assert not (case.root/'finishing.json').exists()
    conflict = client.post(BASE+'/captions/wrap', params=PARAMS, json=payload|{'revision': 99})
    assert conflict.status_code == 409


def test_cutout_http_regenerates_old_image_and_serves_both_versions(api_case):
    client, case = api_case
    asset, source = uploaded(client)
    assert asset['cutout']['status'] == 'ready'
    # Model an existing original uploaded before automatic cutout was introduced.
    folder = p.image_artifact('p','product',asset['id']).parent
    assert folder.is_relative_to(case.root.parent)
    (folder/'cutout.json').unlink(); (folder/'cutout.png').unlink()
    result = client.post(BASE+'/images/'+asset['id']+'/cutout', params=PARAMS)
    assert result.status_code == 200, result.text
    assert result.json()['cutout']['source_sha256'] == asset['sha256']
    original = client.get(BASE+'/images/'+asset['id'], params=PARAMS)
    transparent = client.get(BASE+'/images/'+asset['id'], params=PARAMS|{'variant':'cutout'})
    assert original.status_code == transparent.status_code == 200
    assert original.content == source and transparent.content != source
    assert transparent.headers['content-type'] == 'image/png'
    assert transparent.content == p.image_artifact('p','product',asset['id'],'cutout').read_bytes()
    record = client.get(BASE+'/images',params=PARAMS).json()['items'][0]
    assert record['cutout']['status'] == 'ready' and 'variant=cutout' in record['cutout']['url']


def test_image_variant_and_owner_are_enforced_over_http(api_case):
    client, _ = api_case
    asset, _ = uploaded(client)
    assert client.get(BASE+'/images/'+asset['id'], params=PARAMS|{'variant':'../source'}).status_code == 422
    assert client.post(BASE+'/images/'+asset['id']+'/cutout',params={'product_id':'other'}).status_code == 409
    assert client.get(BASE+'/images/'+asset['id'],params={'product_id':'other','variant':'cutout'}).status_code == 409
    # Existing CSRF protection also applies to the new mutation endpoint.
    assert client.post(BASE+'/images/'+asset['id']+'/cutout',params=PARAMS,
                       headers={'X-Workbench':'0'}).status_code == 403


def test_manual_product_position_http_save_and_collision_rejection(api_case):
    client, case = api_case
    asset, _ = uploaded(client)
    value = client.get(BASE, params=PARAMS).json()
    placements = {'images':{'x':.05,'y':.45,'scale':.75},
                  'top_offer':{'x':.05,'y':.15,'scale':.8},
                  'bottom_offer':{'x':.45,'y':.45,'scale':.8}}
    package = value['packaging'] | {'enabled':True,'image_ids':[asset['id']],
        'image_variants':{asset['id']:'cutout'},'placements':placements,
        'timing':{'anchor':'product_intro','slot_id':'S002','offset':0}}
    saved = client.put(BASE,params=PARAMS,json=body(value,packaging=package))
    assert saved.status_code == 200, saved.text
    current = saved.json()
    assert current['packaging']['placements'] == placements
    assert current['packaging_resolved']['image_rects'][0]['y'] == 576
    assert current['packaging_resolved']['images'][0]['sha256'] == asset['cutout']['sha256']
    persisted = (case.root/'finishing.json').read_bytes()
    update = body(current,packaging=copy.deepcopy(package))
    update['packaging']['placements']['images'].update(x=.35, y=.75)
    rejected = client.put(BASE,params=PARAMS,json=update)
    assert rejected.status_code == 422 and '重叠' in rejected.json()['detail']
    assert (case.root/'finishing.json').read_bytes() == persisted
    reloaded = client.get(BASE,params=PARAMS).json()
    assert reloaded['signature'] == current['signature'] and not reloaded['stale']
