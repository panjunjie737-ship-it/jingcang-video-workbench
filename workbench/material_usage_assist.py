"""Read-only drafting help; never creates observations or selects footage."""
from .material_taxonomy import category_suggestion, profile_id

EYE_FIELDS = {
    '产品包装展示': ('product_display', '眼膜包装', '展示包装'),
    '使用前眼周问题': ('skin_before', '眼周', '展示使用前状态'),
    '取出眼膜与眼膜特写': ('skin_application', '眼膜', ''),
    '精华质地展示': ('product_texture', '精华', '展示质地'),
    '贴敷调整与按摩': ('skin_application', '眼周', ''),
    '佩戴眼膜展示': ('skin_application', '眼膜', '佩戴展示'),
    '撕下眼膜过程': ('skin_application', '眼膜', '撕下眼膜'),
    '使用后效果展示': ('skin_result', '眼周', '展示使用后状态'),
}
BATH_FIELDS = {
    '产品包装': ('product_display', '清洁剂包装', '展示包装'),
    '浴室污渍': ('dirty_environment', '', ''),
    '喷涂清洁剂': ('cleaning_action', '', '喷涂清洁剂'),
    '擦洗动作': ('cleaning_action', '', ''),
    '清洁后效果': ('cleaning_result', '', '展示清洁后状态'),
}
# These directions can require different pictures within one dialogue slot.
# They deliberately remain a manual/visual review task, even if a keyword
# classifier happened to return just one category.
MIXED = ('随后', '然后', '先后', '可配合', '配合产品', '生活场景', '交流场景',
         '使用前后', '前后对比', '对照', '或眼膜', '与眼膜实物', '并引出')

def category_fields(category, names):
    if category not in names:
        return None
    mapping = {'eye_mask': EYE_FIELDS, 'bathroom': BATH_FIELDS}.get(profile_id(names), {})
    values = mapping.get(category)
    if not values:
        return None
    return dict(zip(('purpose', 'object', 'action'), values), status='needs_review', evidence='')

def slot_fields(description, names):
    text = str(description or '').strip()
    if not text or any(word in text for word in MIXED):
        return None
    category = category_suggestion({'material_description': text}, names)
    fields = category_fields(category, names)
    if not fields:
        return None
    if category == '使用前眼周问题' and any(word in text for word in ('使用后', '敷后', '效果展示')):
        return None
    return {'category': category, 'source': 'framework_requirement', 'fields': fields}

def enrich(view, plan, rows, names):
    assets = view.get('assets', [])
    for asset in assets:
        eligible = asset.get('status') == 'approved' and asset.get('quality') == 'ok' and asset.get('available')
        fields = category_fields(asset['category'], names) if eligible else None
        asset['usage_suggestion'] = {'fields': fields, 'category': asset['category'], 'source': 'approved_category'} if fields else None
    indexed = {slot['id']: slot for slot in plan['slots']}
    matched = []
    for slot, row in zip(view['slots'], rows):
        suggested = slot_fields(row.get('material_description'), names)
        old = indexed[slot['id']].get('category')
        conflict = bool(suggested and old and suggested['category'] != old)
        slot['usage_suggestion'] = None if conflict else suggested
        slot['assistance_note'] = ('已保存分类与文字建议不同，请先核对分镜分类。' if conflict else
            '按分镜画面要求预填；请查看原片，确认整段对象与动作。' if suggested else
            '本段要求可能包含剧情、多个画面或用途不明确，保留原片并按实际画面核对。')
        category = (slot['usage_suggestion'] or {}).get('category')
        # This list is solely a navigation aid. It is not material-plan.asset_ids
        # and cannot authorize replacement, review, publication or export.
        slot['review_candidates'] = [a['id'] for a in assets if category and a['category'] == category
                                     and a['usage_suggestion']] if view.get('writable', True) else []
        if slot['review_candidates']:
            matched.append(slot['id'])
    view['assistance'] = {'matched_slots': matched,
        'note': '复用已审核分类和分镜要求，先核对有同类素材的片段；这不是用途已通过或时长已对齐。包装还需核对品牌与具体产品，混合画面保留原片。'}
    return view
