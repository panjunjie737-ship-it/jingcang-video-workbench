import copy
import json
from pathlib import Path

import pytest

from workbench import master_reference_variant as v, master_picture as picture, master_render as render
from workbench import master_render_plan, service
from test_master_picture import env, body, ID, PRODUCT, MATERIAL
from test_master_render_plan import grouped_master


@pytest.fixture
def variant_env(env, monkeypatch):
    # Keep atomic JSON's UUID suffix below Windows MAX_PATH inside pytest dirs.
    short_root = env['data'] / 'p'
    env['root'].rename(short_root)
    env['root'] = short_root
    monkeypatch.setattr(v.production, 'folder', lambda identifier: short_root if identifier == ID else env['data'] / identifier)
    clean = env['data'] / 'objects' / 'clean.mp4'
    clean.parent.mkdir()
    clean.write_bytes(b'text-removed same-frame video')
    key = service.file_hash(clean)
    old_rows = picture.db.rows
    owned = {'value': True}
    def rows(sql, params):
        if 'JOIN product_sources' in sql:
            return [{'id': key, 'path': str(clean)}] if params == (key, MATERIAL) and owned['value'] else []
        return old_rows(sql, params)
    monkeypatch.setattr(v.db, 'rows', rows)
    monkeypatch.setattr(v.master_workspace, 'reference', lambda state: copy.deepcopy(env['base']['reference']))
    probe = {'width': 540, 'height': 960, 'duration': 97.756009,
             'pts': [str(i / 30) for i in range(2932)]}
    monkeypatch.setattr(v, '_probe', lambda source: copy.deepcopy(probe))
    record = v.register(ID, PRODUCT, {'source_id': key, 'original_sha256': env['base']['reference']['sha256']}, 'ai:codex')
    selection = {'group_id': 'G001', 'variant_id': key, 'variant_sha256': key,
                 'original_sha256': env['base']['reference']['sha256'], 'source_start': 0, 'source_end': 20.4}
    return dict(env, clean=clean, key=key, record=record, selection=selection, owned=owned, probe=probe)


def save(e, revision=0, include=True):
    value = body(e, revision=revision)
    if include:
        value['group_media'] = [e['selection']]
    return picture.save(ID, PRODUCT, value, 'ai:codex')


def test_registration_reuses_owned_source_no_media_copy_or_approval(variant_env):
    e = variant_env
    assert e['record']['frame_count'] == 2932
    assert e['record']['mapping'] == 'identity-pts-v1' and not e['record']['reviewed']
    assert list((e['root'] / 'reference-variants').glob('*')) == [v._path(ID, e['key'])]
    assert v.resolve(ID, PRODUCT, e['key'])[0] == e['clean']
    assert not list((e['root'] / 'reference-variants').glob('*.mp4'))


def test_group_choice_preserves_original_audio_structure_and_existing_slots(variant_env):
    e = variant_env
    before = {p.name: p.read_bytes() for p in e['root'].iterdir() if p.is_file()}
    saved = save(e)
    assert saved['assigned_slots'] == ['S018']
    group, = saved['group_media']
    assert group['applied'] and group['pending_review'] and not group['reviewed']
    assert group['url'].startswith('/api/browser/production/' + ID + '/master/reference-variants/')
    enriched = picture.enrich(ID, PRODUCT, e['base'])
    for field in ('reference', 'master_audio', 'audio', 'master_structure', 'policy'):
        assert enriched[field] == e['base'][field]
    assert next(s for s in enriched['slots'] if s['id']=='S001')['picture_plan']['status']=='locked'
    assert all((e['root']/name).read_bytes()==value for name,value in before.items())
    # An older caller updating ordinary clips must not silently erase the choice.
    saved2 = save(e, 1, include=False)
    assert saved2['group_media'] == saved['group_media']
    with pytest.raises(service.DomainError, match='其他页面'):
        save(e, 1)
    value = body(e, revision=2); value['group_media'] = []
    assert picture.save(ID, PRODUCT, value, 'ai:codex')['group_media'] == []


@pytest.mark.parametrize('change', ['deleted','bytes','registration','foreign','original'])
def test_tampering_missing_foreign_and_original_fail_closed(variant_env, change):
    e = variant_env
    save(e)
    if change == 'deleted': e['clean'].unlink()
    elif change == 'bytes': e['clean'].write_bytes(b'changed')
    elif change == 'foreign': e['owned']['value'] = False
    elif change == 'original': (e['original']/'source.video').write_bytes(b'changed original')
    else:
        value = json.loads(v._path(ID,e['key']).read_text(encoding='utf8'))
        value['pts_sha256'] = 'f'*64
        service.atomic_json(v._path(ID,e['key']),value)
    current = picture.get(ID, PRODUCT)
    assert current['stale'] and current['group_media'][0]['stale']
    assert current['group_media'][0]['url'] is None
    with pytest.raises(service.DomainError): v.resolve(ID,PRODUCT,e['key'],verify_original=True)


def test_cross_product_path_traversal_and_unowned_sources_rejected(variant_env, monkeypatch):
    e = variant_env
    with pytest.raises(service.DomainError): v.resolve(ID,'other',e['key'])
    with pytest.raises(service.DomainError): v.resolve(ID,PRODUCT,'../outside')
    with pytest.raises(service.DomainError): v.register(ID,PRODUCT,{'source_id':'f'*64,'original_sha256':e['selection']['original_sha256']},'ai')
    outside=e['data'].parent/'outside.mp4';outside.write_bytes(e['clean'].read_bytes())
    monkeypatch.setattr(v.db,'rows',lambda *args:[{'id':e['key'],'path':str(outside)}])
    with pytest.raises(service.DomainError,match='路径'):v.resolve(ID,PRODUCT,e['key'])


@pytest.mark.parametrize('change',['count','pts','size'])
def test_registration_rejects_nonidentity_probe(variant_env,monkeypatch,change):
    e=variant_env
    def probe(path):
        value=copy.deepcopy(e['probe'])
        if path==e['clean']:
            if change=='count':value['pts'].pop()
            elif change=='pts':value['pts'][607]='20.234'
            else:value['width']=1080
        return value
    monkeypatch.setattr(v,'_probe',probe)
    before=v._path(ID,e['key']).read_bytes()
    with pytest.raises(service.DomainError,match='不一致'):
        v.register(ID,PRODUCT,{'source_id':e['key'],'original_sha256':e['selection']['original_sha256']},'ai')
    assert v._path(ID,e['key']).read_bytes()==before


def test_structure_change_stales_group_and_never_changes_locked_slot_rules(variant_env):
    e=variant_env;save(e)
    e['base']['master_audio']['signature']='f'*64
    e['base']['master_structure']['signature']='f'*64
    assert picture.get(ID,PRODUCT)['stale']
    e['base']['master_audio']['signature']='e'*64
    e['base']['master_structure']['signature']='e'*64
    e['base']['master_structure']['picture_groups'][0]['reference_end']=20.3
    assert picture.get(ID,PRODUCT)['stale']
    with pytest.raises(service.DomainError,match='剧情组'):save(e,1)


def compiler_variant(e):
    value=grouped_master()
    value.update(production_id=ID, product_id=PRODUCT)
    value['reference'].update(sha256=e['selection']['original_sha256'],intake_id='b'*32)
    row=copy.deepcopy(e['selection']);row['source_end']=20.2333125
    row.update(applied=True,stale=False,available=True,mapping='identity-pts-v1',
               mapping_signature=e['record']['mapping_signature'])
    value['picture_plan']['group_media']=[row]
    return value


def test_compiler_607_frames_and_renderer_choose_only_group_variant(variant_env,monkeypatch):
    e=variant_env;value=compiler_variant(e);original=copy.deepcopy(value)
    plan=master_render_plan.compile(value)
    assert plan['can_render_review'] and plan['segments'][0]['end_frame']==607
    assert plan['segments'][0]['source_end']==20.2333125
    assert plan['segments'][0]['variant_id']==e['key']
    assert 'variant_id' not in plan['segments'][1]
    assert value==original
    monkeypatch.setattr(render.framework_intake,'read',lambda *args:{})
    clips,_=render.prepare(value,plan)
    assert {c['path'] for c in clips.values()}=={str(e['clean']),str(e['original']/'source.video')}
    selected=[c for c in clips.values() if c['path']==str(e['clean'])]
    assert len(selected)==1 and selected[0]['frames']==607 and selected[0]['end']==20.2333125
    before=copy.deepcopy(plan)
    plan['segments'][0]['mapping_signature']='f'*64
    with pytest.raises(service.DomainError,match='映射'):render.prepare(value,plan)
    assert before['slots']==plan['slots']


@pytest.mark.parametrize('field,value',[('variant_sha256','f'*64),('source_end',20.4),('applied',False),('stale',True),('group_id','G002')])
def test_compiler_rejects_changed_binding(variant_env,field,value):
    master=compiler_variant(variant_env)
    master['picture_plan']['group_media'][0][field]=value
    assert not master_render_plan.compile(master)['can_render_review']


def test_http_registration_save_range_original_reference_and_permissions(variant_env,monkeypatch):
    from fastapi.testclient import TestClient
    from workbench import settings as settings_module
    e=variant_env
    config={'data':e['data'],'allowed_hosts':['127.0.0.1','localhost'],'local_no_auth':False}
    monkeypatch.setattr(settings_module,'settings',lambda:config)
    from workbench import api
    monkeypatch.setattr(api,'settings',lambda:config)
    api.app.dependency_overrides[api.current_user]=lambda:{'id':'ai:test','role':'admin'}
    client=TestClient(api.app,base_url='http://127.0.0.1')
    base=f'/api/browser/production/{ID}/master'
    params={'product_id':PRODUCT};headers={'X-Workbench':'1'}
    payload={'source_id':e['key'],'original_sha256':e['selection']['original_sha256']}
    try:
        assert client.post(base+'/reference-variants',params=params,json=payload).status_code==403
        response=client.post(base+'/reference-variants',params=params,json=payload,headers=headers)
        assert response.status_code==200,response.text
        for extra in [{'path':'C:/outside.mp4'},{'url':'https://external/video.mp4'}]:
            assert client.post(base+'/reference-variants',params=params,json=payload|extra,headers=headers).status_code==422
        request=body(e)|{'group_media':[e['selection']]}
        response=client.put(base+'/pictures',params=params,json=request,headers=headers)
        assert response.status_code==200,response.text
        url=response.json()['group_media'][0]['url']
        current=client.get(base,params=params).json()
        assert current['reference']==e['base']['reference']
        assert current['master_audio']==e['base']['master_audio']
        clip=client.get(url,headers={'Range':'bytes=0-5'})
        assert clip.status_code==206 and clip.content==e['clean'].read_bytes()[:6]
        assert client.get(url.replace(PRODUCT,'other')).status_code==409
        assert client.put(base+'/pictures',params=params,json=body(e,revision=1),headers=headers).json()['group_media']
        api.app.dependency_overrides[api.current_user]=lambda:{'id':'reviewer','role':'reviewer'}
        assert client.post(base+'/reference-variants',params=params,json=payload,headers=headers).status_code==403
        assert client.get(url).status_code==200
        api.app.dependency_overrides[api.current_user]=lambda:{'id':'viewer','role':'viewer'}
        assert client.get(url).status_code==403
    finally:
        client.close();api.app.dependency_overrides.clear()


def test_render_signature_tracks_variant_content_not_picture_note_revision(variant_env,monkeypatch):
    e=variant_env;value=compiler_variant(e)
    monkeypatch.setattr(render.master_workspace,'get',lambda *args:value)
    monkeypatch.setattr(render.master_structure,'enrich',lambda i,p,m:m)
    monkeypatch.setattr(render.master_picture,'enrich',lambda i,p,m:m)
    original=copy.deepcopy(value)
    signature=render.context(ID,PRODUCT)[3]
    value['picture_plan'].update(signature='e'*64,revision=8)
    assert render.context(ID,PRODUCT)[3]==signature
    value['picture_plan']['group_media'][0].update(variant_id='f'*64,variant_sha256='f'*64)
    assert render.context(ID,PRODUCT)[3]!=signature
    assert value['master_audio']==original['master_audio']
