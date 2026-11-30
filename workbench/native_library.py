"""Authoritative workbench catalog; transactional saves and immutable framework revisions."""
import copy,hashlib,json,re,uuid
from . import db,service

SCHEMA='''
CREATE TABLE IF NOT EXISTS library_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS library_products(id TEXT PRIMARY KEY,position INTEGER NOT NULL,content TEXT NOT NULL,image BLOB,mime TEXT,image_sha TEXT);
CREATE TABLE IF NOT EXISTS library_frameworks(id TEXT PRIMARY KEY,projection TEXT NOT NULL,document TEXT NOT NULL,updated TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS library_versions(framework_id TEXT NOT NULL,revision TEXT NOT NULL,projection TEXT NOT NULL,document TEXT NOT NULL,actor TEXT NOT NULL,created TEXT NOT NULL,PRIMARY KEY(framework_id,revision));
CREATE TABLE IF NOT EXISTS library_saves(id TEXT PRIMARY KEY,digest TEXT NOT NULL,actor TEXT NOT NULL,product_id TEXT NOT NULL,job TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS library_archive(id TEXT PRIMARY KEY,content TEXT NOT NULL,sha256 TEXT NOT NULL,created TEXT NOT NULL);
'''
def encode(value):return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'))
def fingerprint(value):return hashlib.sha256(encode(value).encode()).hexdigest()
def enabled():
    required=(service.settings()['data']/'library-authority.json').is_file()
    active=False
    if (service.settings()['data']/'catalog.sqlite3').is_file() and db.rows("SELECT name FROM sqlite_master WHERE type='table' AND name='library_meta'"):
        active=bool(db.rows("SELECT value FROM library_meta WHERE key='authority' AND value='workbench'"))
    if required and not active:raise service.DomainError('工作台目录数据未就绪，请恢复备份；不会退回飞书旧数据',503)
    return active
def metadata():
    stamp=db.rows("SELECT value FROM library_meta WHERE key='updated'")[0]['value']
    return dict(protocol_version=1,source_system='product-framework',source_kind='workbench',source_updated_at=stamp,stale=False,is_demo=False)
def require_product(identifier,connection=None):
    if connection:
        exists=connection.execute('SELECT id FROM library_products WHERE id=?',(identifier,)).fetchone()
    else:exists=db.rows('SELECT id FROM library_products WHERE id=?',(identifier,))
    if not exists:raise service.DomainError('产品不存在',404)
def projections():return [json.loads(r['projection']) for r in db.rows('SELECT projection FROM library_frameworks ORDER BY id')]
def products(offset=0,limit=100,identifier=None):
    found=db.rows('SELECT * FROM library_products '+('WHERE id=?' if identifier else 'ORDER BY position'),(identifier,) if identifier else ())
    if identifier and not found:raise service.DomainError('产品不存在',404)
    frames=projections();items=[]
    for row in found:
        item=json.loads(row['content']);matches=[f for f in frames if item['product_id'] in f['product_ids']]
        item.update(framework_count=len(matches),approved_framework_count=sum(f['review_status']=='approved' for f in matches));items.append(item)
    return {**metadata(),**({'product':items[0]} if identifier else {'items':items[offset:offset+limit],'total':len(items),'offset':offset,'limit':limit})}
def catalog(product_id,offset=0,limit=20):
    require_product(product_id);found=[f for f in projections() if product_id in f['product_ids']]
    return {**metadata(),'product_id':product_id,'total':len(found),'offset':offset,'limit':limit,'items':[{k:f[k] for k in ('framework_id','name','revision','review_status')}|{'requirement_count':len(f['requirements'])} for f in found[offset:offset+limit]]}
def framework(identifier,revision=None):
    found=db.rows('SELECT projection FROM library_frameworks WHERE id=?',(identifier,))
    if not found:raise service.DomainError('框架不存在',404)
    value=json.loads(found[0]['projection'])
    if revision and value['revision']!=revision:raise service.DomainError('框架版本已变化，请重新核对',409)
    return {**value,**metadata()}
def editor(product_id,identifier):
    value=framework(identifier)
    if product_id not in value['product_ids']:raise service.DomainError('框架不属于该产品',409)
    document=json.loads(db.rows('SELECT document FROM library_frameworks WHERE id=?',(identifier,))[0]['document'])
    document.update(product_id=product_id,storage='workbench');return document
def image(identifier):
    found=db.rows('SELECT image,mime FROM library_products WHERE id=?',(identifier,))
    if not found or not found[0]['image']:raise service.DomainError('产品图片不存在',404)
    return found[0]['image'],found[0]['mime']
def history(product_id,identifier):
    current=framework(identifier)
    if product_id not in current['product_ids']:raise service.DomainError('框架不属于该产品',409)
    return {'items':[{'revision':r['revision'],'created':r['created'],'actor':r['actor'],'is_current':r['revision']==current['revision'],'document':json.loads(r['document'])} for r in db.rows('SELECT * FROM library_versions WHERE framework_id=? ORDER BY rowid DESC',(identifier,))]}
def status(request_id,product_id):
    found=db.rows('SELECT job,product_id FROM library_saves WHERE id=?',(request_id,))
    if not found or found[0]['product_id']!=product_id:raise service.DomainError('保存记录不存在',404)
    return json.loads(found[0]['job'])
def exchange(path,params=None,body=None,actor=None):
    if body is not None:return save(body,actor)
    if path.startswith('/jobs/'):return status(path.removeprefix('/jobs/'),params['product_id'])
    return editor(params['product_id'],params['framework_id'])
def contract(path,params):
    prefix='/api/integration/v1/'
    if path==prefix+'products':return products(int(params.get('offset',0)),int(params.get('limit',100)))
    if path.startswith(prefix+'products/'):return products(identifier=path.removeprefix(prefix+'products/'))
    if path==prefix+'frameworks':return catalog(params['product_id'],int(params.get('offset',0)),int(params.get('limit',20)))
    if path.startswith(prefix+'frameworks/'):return framework(path.removeprefix(prefix+'frameworks/'),params.get('revision'))
    raise service.DomainError('工作台目录接口不存在',404)

def save(body,actor):
    from .framework_editor import Document
    from .frameworks import Framework
    body=Document.model_validate(body).model_dump();digest=fingerprint(body);stamp=db.now()
    with db.transaction() as connection:
        require_product(body['product_id'],connection)
        prior=connection.execute('SELECT * FROM library_saves WHERE id=?',(body['request_id'],)).fetchone()
        if prior:
            if prior['digest']!=digest or prior['actor']!=actor:raise service.DomainError('相同保存编号的内容或操作人发生变化',409)
            oldjob=json.loads(prior['job'])
            if oldjob['status']=='saved':return oldjob
            # Imported source failures are kept as history and cannot silently create duplicates.
            raise service.DomainError('这次旧保存曾失败，请返回编辑页使用新的保存编号',409)
        previous=None
        if body['framework_id']:
            row=connection.execute('SELECT * FROM library_frameworks WHERE id=?',(body['framework_id'],)).fetchone()
            if not row:raise service.DomainError('框架不存在',404)
            previous=json.loads(row['projection']);original=json.loads(row['document'])
            if body['product_id'] not in previous['product_ids']:raise service.DomainError('框架不属于该产品',409)
            if not original['editable']:raise service.DomainError('已审核或已使用的框架请另存为新框架',409)
            if original['expected_revision']!=body['expected_revision']:raise service.DomainError('框架已被修改，请重新读取后核对',409)
            owned={s['key'] for s in original['segments']}
            if any(not s['key'].startswith('new_') and s['key'] not in owned for s in body['segments']):raise service.DomainError('分镜不属于当前框架',409)
        elif any(not s['key'].startswith('new_') for s in body['segments']):raise service.DomainError('新增框架必须使用新分镜',422)
        identifier=body['framework_id'] or 'fw_'+uuid.uuid4().hex
        segments=copy.deepcopy(body['segments']);requirements=[]
        for s in segments:
            if s['key'].startswith('new_'):s['key']='seg_'+uuid.uuid4().hex
            requirements.append({k:v for k,v in s.items() if k not in {'key','start','end'}}|{
                'requirement_id':s['key'],'reference':{'source_id':None,'start':s['start'],'end':s['end'],'duration':None,'status':'missing' if s['start'] is None else 'unverified'},
                'must_include':[],'must_exclude':[],'completeness':None,'minimum_seconds':None,'target_seconds':None,'maximum_seconds':None,'confirmed':False})
        content={'framework_id':identifier,'name':body['name'].strip(),'declared_version':body['declared_version'] or 'v1','is_current':True,
                 'product_ids':previous['product_ids'] if previous else [body['product_id']],'source_ids':previous['source_ids'] if previous else [],'review_status':'pending','requirements':requirements}
        revision=fingerprint({'content':content,'source_url':body['source_url'],'source_note':body['source_note']})
        projection={**metadata(),'source_updated_at':stamp,**content,'revision':revision};Framework.model_validate(projection)
        document={k:v for k,v in body.items() if k!='request_id'}|{'framework_id':identifier,'expected_revision':revision,'name':content['name'],'declared_version':content['declared_version'],'segments':segments,'editable':True,'storage':'workbench','review_status':'pending'}
        connection.execute('INSERT INTO library_frameworks VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET projection=excluded.projection,document=excluded.document,updated=excluded.updated',(identifier,encode(projection),encode(document),stamp))
        connection.execute('INSERT OR IGNORE INTO library_versions VALUES(?,?,?,?,?,?)',(identifier,revision,encode(projection),encode(document),actor,stamp))
        job={'request_id':body['request_id'],'status':'saved','message':'已保存到工作台，产品框架库已更新','error':None,'result':{'framework_id':identifier,'revision':revision,'product_id':body['product_id']},'storage':'workbench','updated_at':stamp,'can_revise':False}
        connection.execute('INSERT INTO library_saves VALUES(?,?,?,?,?)',(body['request_id'],digest,actor,body['product_id'],encode(job)))
        connection.execute("UPDATE library_meta SET value=? WHERE key='updated'",(stamp,))
        db.audit(connection,actor,'save_local_framework',identifier,{'request_id':body['request_id'],'revision':revision,'segments':len(segments)})
    return job
