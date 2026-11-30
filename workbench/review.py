import json

from . import db
from .service import DomainError, clean_labels, json_text


def review(items, category, roles, tags, status, actor):
    if status not in {'approved','pending','rejected'} or not 1 <= len(items) <= 200:
        raise DomainError('审核状态无效或一次超过200条')
    if len({item['id'] for item in items}) != len(items):
        raise DomainError('列表包含重复镜头')
    roles = clean_labels(roles) if roles is not None else None
    tags = clean_labels(tags) if tags is not None else None
    with db.transaction() as connection:
        for item in items:
            row = connection.execute('SELECT * FROM assets WHERE id=?',(item['id'],)).fetchone()
            if not row:
                raise DomainError('镜头不存在',404)
            if row['revision'] != item['revision']:
                raise DomainError('镜头已被其他人修改，请刷新',409)
            if status == 'approved' and row['quality'] != 'ok':
                raise DomainError('异常镜头不能通过，请拒绝或重新分镜')
            chosen = category or row['category']
            config = json.loads(connection.execute('SELECT config FROM products WHERE id=?',(row['product_id'],)).fetchone()[0])
            if chosen not in {entry['name'] for entry in config['categories']}:
                raise DomainError('分类不属于该产品')
            defaults = next(entry['roles'] for entry in config['categories'] if entry['name']==chosen)
            new_roles = json_text(roles) if roles is not None else (json_text(defaults) if chosen!=row['category'] else row['roles'])
            new_tags = json_text(tags) if tags is not None else row['tags']
            after = {'category':chosen,'roles':json.loads(new_roles),'tags':json.loads(new_tags),'status':status,'revision':row['revision']+1}
            connection.execute('UPDATE assets SET category=?,roles=?,tags=?,status=?,revision=revision+1 WHERE id=?',
                               (chosen,new_roles,new_tags,status,row['id']))
            connection.execute('INSERT INTO review_events(asset_id,actor,before_json,after_json,created) VALUES(?,?,?,?,?)',
                               (row['id'],actor,json_text(dict(row)),json_text(after),db.now()))
        db.audit(connection,actor,'review','',{'assets':[item['id'] for item in items],'status':status})
