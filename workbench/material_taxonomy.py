"""Product-scoped routing hints; these never establish visual evidence."""
import re

BATH_CATEGORIES = ('人物口播','浴室污渍','喷涂清洁剂','擦洗动作','清洁后效果','产品包装','其他画面')
EYE_MARKERS = {'使用前眼周问题','取出眼膜与眼膜特写','贴敷调整与按摩','佩戴眼膜展示','撕下眼膜过程'}
BATH_MARKERS = {'浴室污渍','喷涂清洁剂','擦洗动作','清洁后效果'}

def profile_id(names):
    names=set(names or [])
    eye=bool(names & EYE_MARKERS);bath=bool(names & BATH_MARKERS)
    return 'eye_mask' if eye and not bath else 'bathroom' if bath and not eye else 'generic'

def category_suggestion(row, names):
    """Return one configured purpose, or blank for unknown/multiple purposes."""
    names=set(names or []);text=str(row.get('material_description') or '').strip()
    if not text:return ''
    kind=profile_id(names)
    rules={}
    if kind=='eye_mask':
        if '对比' in text and any(word in text for word in ('刚开始','使用前','前后')):
            return ''
        rules={
            '使用前眼周问题':('黑眼圈','眼袋','眼周问题','眼周细纹','眼周皱纹','眼周松弛','眼周暗沉','眼下内沟纹'),
            '产品包装展示':('包装','瓶身','产品罐','产品盒','特写产品'),
            '取出眼膜与眼膜特写':('取出眼膜','取眼膜','拿出眼膜','眼膜特写','眼膜片特写'),
            '精华质地展示':('精华质地','精华液质地','料体','精华滴落'),
            '贴敷调整与按摩':('贴敷','敷上眼膜','贴上眼膜','敷眼膜','调整眼膜','眼周按摩','按摩眼周'),
            '佩戴眼膜展示':('佩戴眼膜','戴着眼膜','贴着眼膜'),
            '撕下眼膜过程':('撕下眼膜','揭下眼膜','摘下眼膜','取下眼膜'),
            '使用后效果展示':('使用后效果','使用后眼周','使用后的眼周','敷后效果')}
    elif kind=='bathroom':
        rules={
            '产品包装':('包装','瓶身','特写产品'),
            '喷涂清洁剂':('喷洒','喷涂','喷出'),
            '擦洗动作':('擦拭','刷洗','冲洗'),
            '清洁后效果':('清洁后','干净','光亮'),
            '浴室污渍':('污渍','黄垢','水垢','发霉')}
    # Explicit speaking directions may be shared across products, but merely
    # showing a person is not evidence that the shot serves spoken dialogue.
    rules['人物口播']=('人物口播','对着镜头讲解','对镜讲解','人物讲解','人物对白','人物对话')
    matches={name for name in names if name in text}
    matches.update(name for name,words in rules.items() if name in names and any(word in text for word in words))
    if kind=='eye_mask' and '取出眼膜与眼膜特写' in names and re.search(r'(?:取出|取用|拿出)[^。；！？]{0,10}眼膜',text):
        matches.add('取出眼膜与眼膜特写')
    return next(iter(matches)) if len(matches)==1 else ''
