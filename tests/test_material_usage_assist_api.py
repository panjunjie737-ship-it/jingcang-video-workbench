import copy
import pytest
from test_workbench import context
from test_picture_usage_integration import usage_env
from test_material_usage import get, protected, body, put, observation
from test_material_usage_assist import EYE
from workbench import db, material_plan, material_usage

@pytest.fixture
def assisted(usage_env, monkeypatch):
    env=usage_env
    original=material_plan.context
    original_state, original_material=original(env['identifier'],env['product'])
    original_plan=material_plan.read(original_state,original_material)
    def current(identifier, product):
        state, material=original(identifier, product)
        state=copy.deepcopy(state);material=copy.deepcopy(material)
        material['categories']=EYE
        state['document']['segments'][0]['material_description']='展示产品包装与标签'
        state['document']['segments'][1]['material_description']='包装展示后，随后人物开始贴敷眼膜'
        return state, material
    monkeypatch.setattr(material_plan,'context',current)
    def plan(state, material):
        value=copy.deepcopy(original_plan)
        for slot in value['slots']: slot['category']='产品包装展示'
        return value
    monkeypatch.setattr(material_plan,'read',plan)
    with db.transaction() as c:
        c.execute('UPDATE assets SET category=?',('产品包装展示',))
    return env

def test_live_get_builds_help_without_saving_classification_or_observation(assisted):
    env=assisted;before=protected(env)
    view=get(env)
    assert view['assistance']['matched_slots']==['S001']
    assert view['slots'][0]['review_candidates']==[env['assets']['packshot']['id']]
    assert view['slots'][0]['usage_suggestion']['fields']['evidence']==''
    assert view['slots'][1]['usage_suggestion'] is None
    assert view['coverage']['observed_slots']==0 and view['coverage']['observed_assets']==0
    assert not material_usage.slot_path(env['identifier']).exists()
    assert not material_usage.asset_path(env['context'][3]).exists()
    assert before==protected(env)
    assert all(not s['asset_ids'] for s in material_plan.propose(env['identifier'],env['product'])['slots'])

def test_rejected_pending_changed_bytes_or_bad_quality_never_recommended(assisted):
    env=assisted;a=env['assets']['packshot']
    for status,quality in [('rejected','ok'),('pending','ok'),('approved','too_short')]:
        with db.transaction() as c: c.execute('UPDATE assets SET status=?,quality=? WHERE id=?',(status,quality,a['id']))
        v=get(env);assert v['assistance']['matched_slots']==[]
    with db.transaction() as c: c.execute('UPDATE assets SET status=?,quality=? WHERE id=?',('approved','ok',a['id']))
    from workbench import service
    service.data_path(a['path']).write_bytes(b'tampered')
    v=get(env);assert v['assistance']['matched_slots']==[]
    assert next(x for x in v['assets'] if x['id']==a['id'])['available'] is False

def test_existing_saved_observation_is_not_rewritten_by_category_help(assisted):
    env=assisted
    response=put(env,body(get(env),'asset',env['assets']['packshot']['id'],observation()))
    assert response.status_code==200,response.text
    before=material_usage.asset_path(env['context'][3]).read_bytes()
    row=next(x for x in get(env)['assets'] if x['id']==env['assets']['packshot']['id'])
    assert row['observation']==observation()
    assert row['usage_suggestion']['fields']['purpose']=='product_display'
    assert material_usage.asset_path(env['context'][3]).read_bytes()==before
