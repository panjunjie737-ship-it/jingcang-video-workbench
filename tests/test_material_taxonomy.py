"""Requirements are routing hints, never inferred visual observations."""
import pytest

EYE = ['使用前眼周问题','产品包装展示','取出眼膜与眼膜特写','精华质地展示',
       '贴敷调整与按摩','佩戴眼膜展示','撕下眼膜过程','使用后效果展示','人物口播','其他']
BATH = ['人物口播','浴室污渍','喷涂清洁剂','擦洗动作','清洁后效果','产品包装','其他画面']

@pytest.mark.parametrize('description,expected', [
    ('展示产品包装和瓶身标签','产品包装展示'),
    ('眼袋、黑眼圈明显的眼周特写','使用前眼周问题'),
    ('从罐中取出眼膜','取出眼膜与眼膜特写'),
    ('展示精华质地','精华质地展示'),
    ('贴敷眼膜并调整位置','贴敷调整与按摩'),
    ('人物佩戴眼膜展示','佩戴眼膜展示'),
    ('撕下眼膜过程','撕下眼膜过程'),
    ('展示使用后效果','使用后效果展示'),
    ('女乘客对着镜头讲解产品','人物口播'),
    ('人物走进房间',''),
    ('女乘客拿着纸巾',''),
    ('展示包装，再贴敷眼膜',''),
    ('包装特写，然后展示黑眼圈',''),
    ('洗脸后直接取出、敷上眼膜',''),
    ('呈现眼周松弛下垂的状态与敷眼膜过程',''),
    ('先呈现刚开始、坚持使用后、持续使用后的眼周状态对比',''),
    ('洗手池黄垢',''),
    ('',''),
])
def test_eye_uses_allowed_purposes_and_does_not_force_person(description, expected):
    from workbench.material_taxonomy import category_suggestion
    assert category_suggestion({'material_description':description,'script_zh':'其他对白'},EYE) == expected

def test_bath_explicit_mapping_and_generic_category_boundary():
    from workbench.material_taxonomy import category_suggestion
    assert category_suggestion({'material_description':'擦拭洗手池'},BATH)=='擦洗动作'
    assert category_suggestion({'material_description':'包装特写'},BATH)=='产品包装'
    assert category_suggestion({'material_description':'包装特写'},['细节','人物口播'])==''
    assert category_suggestion({'material_description':'细节展示'},['细节展示','其他'])=='细节展示'
    assert category_suggestion({'script_zh':'产品包装展示'},EYE)==''
    assert category_suggestion({'material_description':'未知要求'},BATH)==''
