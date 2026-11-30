import copy
from workbench import material_usage_assist as assist

EYE = ['使用前眼周问题','产品包装展示','取出眼膜与眼膜特写','精华质地展示','贴敷调整与按摩','佩戴眼膜展示','撕下眼膜过程','使用后效果展示','人物口播','其他']

def test_category_suggestion_is_a_draft_not_a_visual_observation():
    result = assist.category_fields('产品包装展示', EYE)
    assert result == {'purpose':'product_display','object':'眼膜包装','action':'展示包装','status':'needs_review','evidence':''}
    assert assist.category_fields('使用前眼周问题', EYE)['purpose'] == 'skin_before'
    assert assist.category_fields('贴敷调整与按摩', EYE)['action'] == ''
    assert assist.category_fields('其他', EYE) is None
    assert assist.category_fields('产品包装展示', ['浴室污渍','产品包装']) is None

def test_mixed_requirements_never_claim_a_whole_slot_purpose():
    for text in ['展示产品包装，可配合眼周效果展示','突出眼下内沟纹，并引出产品使用后的功效主张，可配合产品展示',
                 '呈现眼周暗沉状态；随后出现邀请试用的交流场景','先展示产品包装，然后贴敷眼膜',
                 '眼周松弛，可对照普通眼膜使用场景','使用前后眼周对比']:
        assert assist.slot_fields(text, EYE) is None, text
    value = assist.slot_fields('展示眼下内沟纹和逐渐加深的纹路特写，营造用户对纹路难改善的困扰。', EYE)
    assert value['category'] == '使用前眼周问题'
    assert value['fields']['status'] == 'needs_review'

def test_enrichment_only_shortlists_current_approved_same_category_assets():
    view={'slots':[{'id':'S001','observation':None},{'id':'S002','observation':None}],
          'assets':[{'id':'a','category':'产品包装展示','status':'approved','quality':'ok','available':True,'observation':None},
                    {'id':'b','category':'产品包装展示','status':'pending','quality':'ok','available':True,'observation':None},
                    {'id':'c','category':'产品包装展示','status':'approved','quality':'ok','available':False,'observation':None},
                    {'id':'d','category':'使用前眼周问题','status':'approved','quality':'ok','available':True,'observation':None}]}
    plan={'slots':[{'id':'S001','category':'产品包装展示','asset_ids':[]},{'id':'S002','category':'产品包装展示','asset_ids':[]}]}
    rows=[{'material_description':'展示产品包装与标签'},{'material_description':'展示人物走进房间'}]
    original=copy.deepcopy(view)
    assist.enrich(view, plan, rows, EYE)
    assert view['slots'][0]['review_candidates'] == ['a']
    assert view['slots'][1]['review_candidates'] == []
    assert view['slots'][1]['usage_suggestion'] is None
    assert view['assistance']['matched_slots'] == ['S001']
    assert view['assets'][1]['usage_suggestion'] is None
    assert all(x['observation'] is None for x in view['assets']+view['slots'])
    assert original['slots'][0]['observation'] is None

def test_existing_category_disagreement_is_not_silently_reassigned():
    view={'slots':[{'id':'S001','observation':None}], 'assets':[]}
    assist.enrich(view, {'slots':[{'id':'S001','category':'使用前眼周问题','asset_ids':[]}]},
                  [{'material_description':'展示产品包装'}], EYE)
    assert view['slots'][0]['usage_suggestion'] is None
    assert '分类' in view['slots'][0]['assistance_note']

def test_existing_observations_and_unmapped_actions_remain_intact():
    observation={'purpose':'skin_application','object':'custom','action':'custom','status':'observed','evidence':'用户记录'}
    view={'slots':[{'id':'S001','observation':copy.deepcopy(observation)}], 'assets':[]}
    assist.enrich(view, {'slots':[{'id':'S001','category':'','asset_ids':[]}]},
                  [{'material_description':'贴敷眼膜并调整位置'}], EYE)
    assert view['slots'][0]['observation'] == observation
    assert view['slots'][0]['usage_suggestion']['fields']['action'] == ''

