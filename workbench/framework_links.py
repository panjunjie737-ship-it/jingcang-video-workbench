"""Explicit product associations and immutable, version-pinned references only."""
import hashlib
import json

from pydantic import Field, field_validator

from . import db, frameworks, service

SOURCE = 'product-framework'


class ProductMappingInput(frameworks.Contract):
    source_product_id: frameworks.Identifier
    material_product_id: frameworks.Identifier
    expected_material_revision: int = Field(ge=1)
    mapping_confirmed: bool
    evidence: str = Field(min_length=1, max_length=1000)

    @field_validator('evidence')
    @classmethod
    def meaningful_evidence(cls, value):
        if not value.strip():
            raise ValueError('请填写产品归属确认依据')
        return value.strip()


def save_product_mapping(body, actor):
    """Associate the product once; never select or change a framework version."""
    from . import product_browser
    if not body.mapping_confirmed:
        raise service.DomainError('请明确确认产品与素材库归属', 422)
    source = product_browser.detail(body.source_product_id)
    if source['is_demo'] or source['stale']:
        raise service.DomainError('演示或过期产品不能建立正式关联，请先刷新产品资料', 409)
    with db.transaction() as connection:
        product = connection.execute('SELECT revision FROM products WHERE id=?', (body.material_product_id,)).fetchone()
        if not product:
            raise service.DomainError('素材产品不存在', 404)
        if product['revision'] != body.expected_material_revision:
            raise service.DomainError('素材产品规则版本已变化，请刷新后关联', 409)
        mapping = connection.execute('SELECT * FROM framework_mappings WHERE source_system=? AND source_product_id=?',
                                     (SOURCE, body.source_product_id)).fetchone()
        if mapping:
            if mapping['material_product_id'] != body.material_product_id or mapping['mapping_status'] != 'confirmed':
                raise service.DomainError('此产品已有不同关联，不能覆盖，请先核对归属', 409)
        else:
            connection.execute('INSERT INTO framework_mappings VALUES(?,?,?,?,?,?,?,?)',
                               (SOURCE, body.source_product_id, body.material_product_id, 'confirmed', actor, db.now(), body.evidence, 0))
            db.audit(connection, actor, 'confirm_framework_mapping', body.source_product_id,
                     {'source_system': SOURCE, 'material_product_id': body.material_product_id, 'evidence': body.evidence})
    return mapping_for(body.source_product_id)


class SaveInput(frameworks.PreviewInput):
    request_id: frameworks.Identifier
    expected_selection_version: int = Field(ge=0)
    expected_material_revision: int = Field(ge=1)
    evidence: str = Field(min_length=1, max_length=1000)

    @field_validator('evidence')
    @classmethod
    def meaningful_evidence(cls, value):
        if not value.strip():
            raise ValueError('请填写确认依据')
        return value.strip()


def _decode(row, full=True):
    result = dict(row)
    result.pop('request_hash', None)
    if full:
        result['framework'] = json.loads(result.pop('snapshot'))
        result['framework']['stale'] = frameworks.is_stale(frameworks.Framework.model_validate(result['framework']))
    else:
        result.pop('snapshot', None)
    result['blockers_at_save'] = json.loads(result.pop('blockers'))
    result.update(persisted=True, can_start_processing=False, source_state='not_checked', status='saved_reference')
    return result


def get_link(identifier):
    rows = db.rows('SELECT * FROM framework_links WHERE id=?', (identifier,))
    if not rows:
        raise service.DomainError('版本引用不存在', 404)
    result = _decode(rows[0])
    mapping = db.rows('SELECT * FROM framework_mappings WHERE source_system=? AND source_product_id=?',
                      (SOURCE, result['source_product_id']))[0]
    result['mapping'] = mapping
    result['is_selected'] = result['selection_version'] == mapping['selection_version']
    result['material_changed'] = service.product(result['material_product_id'])['revision'] != result['material_revision']
    return result


def list_links(material_product_id, offset=0, limit=20):
    service.product(material_product_id)
    total = db.rows('SELECT count(*) AS n FROM framework_links WHERE material_product_id=?', (material_product_id,))[0]['n']
    rows = db.rows('''SELECT l.*,m.selection_version AS current_selection_version
        FROM framework_links l JOIN framework_mappings m
        ON l.source_system=m.source_system AND l.source_product_id=m.source_product_id
        WHERE l.material_product_id=? ORDER BY l.confirmed_at DESC,l.rowid DESC LIMIT ? OFFSET ?''',
                   (material_product_id, limit, offset))
    items = []
    for row in rows:
        item = _decode(row, full=False)
        item['is_selected'] = item['selection_version'] == item.pop('current_selection_version')
        items.append(item)
    return {'items': items, 'total': total, 'offset': offset, 'limit': limit}


def mapping_for(source_product_id):
    rows = db.rows('SELECT * FROM framework_mappings WHERE source_system=? AND source_product_id=?', (SOURCE, source_product_id))
    return {'mapping': rows[0] if rows else None}


def _replay(row, fingerprint):
    if row['request_hash'] != fingerprint:
        raise service.DomainError('重复请求标识对应不同内容，请重新核对', 409)
    return get_link(row['id'])


def save(body, actor):
    if not body.mapping_confirmed:
        raise service.DomainError('必须明确确认源产品与镜仓产品的关联', 422)
    fingerprint = hashlib.sha256(json.dumps(body.model_dump(), sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    prior = db.rows('SELECT * FROM framework_links WHERE id=?', (body.request_id,))
    if prior:
        return _replay(prior[0], fingerprint)
    product = service.product(body.material_product_id)
    if product['revision'] != body.expected_material_revision:
        raise service.DomainError('镜仓产品版本已变化，请重新核对', 409)
    result = frameworks.preview(body)
    if result['framework']['is_demo'] or result['framework']['stale']:
        raise service.DomainError('演示或过期来源不能保存为正式关联；请先在框架模块核对来源', 409)
    with db.transaction() as connection:
        prior = connection.execute('SELECT * FROM framework_links WHERE id=?', (body.request_id,)).fetchone()
        if prior:
            if prior['request_hash'] != fingerprint:
                raise service.DomainError('重复请求标识对应不同内容', 409)
        else:
            product = connection.execute('SELECT revision FROM products WHERE id=?', (body.material_product_id,)).fetchone()
            if not product or product['revision'] != body.expected_material_revision:
                raise service.DomainError('镜仓产品版本已变化，请重新核对', 409)
            mapping = connection.execute('SELECT * FROM framework_mappings WHERE source_system=? AND source_product_id=?',
                                         (SOURCE, body.source_product_id)).fetchone()
            if mapping and mapping['material_product_id'] != body.material_product_id:
                raise service.DomainError('该源产品已经关联其他镜仓产品，不能覆盖', 409)
            version = mapping['selection_version'] if mapping else 0
            if version != body.expected_selection_version:
                raise service.DomainError('已保存的选择发生变化，请重新读取后核对', 409)
            stamp = db.now()
            if not mapping:
                connection.execute('INSERT INTO framework_mappings VALUES(?,?,?,?,?,?,?,?)',
                                   (SOURCE, body.source_product_id, body.material_product_id, 'confirmed', actor, stamp, body.evidence, 0))
                db.audit(connection, actor, 'confirm_framework_mapping', body.source_product_id,
                         {'source_system': SOURCE, 'material_product_id': body.material_product_id, 'evidence': body.evidence})
            connection.execute('''INSERT INTO framework_links VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                               (body.request_id, fingerprint, SOURCE, body.source_product_id, body.material_product_id,
                                body.expected_material_revision, version+1, body.framework_id, body.expected_revision,
                                json.dumps(result['framework'], ensure_ascii=False), json.dumps(result['blockers']), actor, stamp, body.evidence))
            connection.execute('UPDATE framework_mappings SET selection_version=? WHERE source_system=? AND source_product_id=?',
                               (version+1, SOURCE, body.source_product_id))
            db.audit(connection, actor, 'save_framework_reference', body.request_id,
                     {'source_product_id': body.source_product_id, 'framework_id': body.framework_id,
                      'revision': body.expected_revision, 'selection_version': version+1, 'blockers': result['blockers']})
    return get_link(body.request_id)


def recheck(identifier):
    saved = get_link(identifier)
    result = frameworks.preview(frameworks.PreviewInput(
        material_product_id=saved['material_product_id'], source_product_id=saved['source_product_id'],
        framework_id=saved['framework_id'], expected_revision=saved['framework_revision'], mapping_confirmed=True))
    if saved['material_changed']:
        result['blockers'].append('material_revision_changed')
    if not saved['is_selected']:
        result['blockers'].append('selection_superseded')
    result.update(status='blocked' if result['blockers'] else 'validated_preview', reference_id=identifier,
                  persisted=True, mapping_scope='persisted_mapping', source_state='checked', checked_at=db.now())
    return result
