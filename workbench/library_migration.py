"""Explicit one-time migration; no background Feishu synchronization or fallback."""
import base64,copy,hashlib,json
from . import db,service,native_library as library

def import_bundle(bundle):
    from .product_browser import Product
    from .frameworks import Framework
    from .framework_editor import Document
    if bundle.get('schema')!=1:raise service.DomainError('迁移包版本无效')
    if bundle['snapshot'].get('is_demo') or any(f['projection'].get('is_demo') for f in bundle['frameworks']):raise service.DomainError('演示来源不能迁为正式数据')
    digest=library.fingerprint(bundle)
    if library.enabled():
        if db.rows("SELECT value FROM library_meta WHERE key='import_hash'")[0]['value']==digest:
            service.atomic_json(service.settings()['data']/'library-authority.json',{'authority':'workbench','import_hash':digest})
            return {'already_imported':True}
        raise service.DomainError('工作台已接管数据，不允许重复导入覆盖',409)
    products=[Product.model_validate(p).model_dump() for p in bundle['products']]
    ids={p['product_id'] for p in products};raw=bundle['snapshot']['tables']
    if len(ids)!=len(products) or ids!={r['recordId'] for r in raw['products']['records']}:raise service.DomainError('产品迁移数量或身份不一致')
    images={}
    for entry in bundle['images']:
        data=base64.b64decode(entry['data'],validate=True)
        if entry['product_id'] in images or entry['product_id'] not in ids or len(data)>3*1024*1024 or entry['mime'] not in {'image/png','image/jpeg'} or hashlib.sha256(data).hexdigest()!=entry['sha256']:raise service.DomainError('产品图片校验失败')
        images[entry['product_id']]=(data,entry['mime'],entry['sha256'])
    if {p['product_id'] for p in products if p['has_image']}!=set(images):raise service.DomainError('产品图片不完整')
    entries=[];seen=set()
    for item in bundle['frameworks']:
        p=Framework.model_validate(item['projection']).model_dump();d=copy.deepcopy(item['document'])
        if p['framework_id'] in seen or not set(p['product_ids']).issubset(ids) or d['framework_id']!=p['framework_id']:raise service.DomainError('框架身份或产品关联无效')
        seen.add(p['framework_id'])
        requirements={r['requirement_id']:r for r in p['requirements']}
        if len(d['segments'])!=len(requirements):raise service.DomainError('分段数量不一致')
        for s in d['segments']:
            r=requirements.get(s['key'])
            if not r or any(r[k]!=v for k,v in s.items() if k not in {'key','start','end'}) or s['start']!=r['reference']['start'] or s['end']!=r['reference']['end']:raise service.DomainError('分段内容回读不一致')
        # Legacy documents may have unchecked timing; preserve their contents verbatim at import.
        p.update(source_kind='workbench',stale=False);d['storage']='workbench';entries.append((p,d))
    if seen!={r['recordId'] for r in raw['frameworks']['records']}:raise service.DomainError('框架迁移不完整')
    stamp=db.now()
    with db.transaction() as connection:
        if connection.execute("SELECT value FROM library_meta WHERE key='authority'").fetchone():raise service.DomainError('已有迁移正在完成，请重新读取',409)
        archive={'snapshot':bundle['snapshot'],'save_history':bundle['jobs']}
        connection.execute('INSERT INTO library_archive VALUES(?,?,?,?)',('feishu-before-cutover',library.encode(archive),library.fingerprint(archive),stamp))
        for index,p in enumerate(products):
            image=images.get(p['product_id'],(None,None,None));connection.execute('INSERT INTO library_products VALUES(?,?,?,?,?,?)',(p['product_id'],index,library.encode(p),*image))
        for p,d in entries:
            connection.execute('INSERT INTO library_frameworks VALUES(?,?,?,?)',(p['framework_id'],library.encode(p),library.encode(d),stamp))
            connection.execute('INSERT INTO library_versions VALUES(?,?,?,?,?,?)',(p['framework_id'],p['revision'],library.encode(p),library.encode(d),'migration',stamp))
        for old in bundle['jobs']:
            if old['status'] in {'queued','saving'}:raise service.DomainError('源端仍有在途保存，迁移已撤销')
            body=Document.model_validate(old['document']).model_dump();job={k:old.get(k) for k in ('request_id','status','message','error','result','updated_at')};job.update(storage='workbench',can_revise=not old.get('started',False))
            connection.execute('INSERT INTO library_saves VALUES(?,?,?,?,?)',(old['request_id'],library.fingerprint(body),old['actor'],body['product_id'],library.encode(job)))
        connection.executemany('INSERT INTO library_meta VALUES(?,?)',[('authority','workbench'),('updated',stamp),('import_hash',digest)])
        db.audit(connection,'migration','import_framework_library','workbench',{'products':len(products),'frameworks':len(entries),'images':len(images),'source_hash':digest})
    service.atomic_json(service.settings()['data']/'library-authority.json',{'authority':'workbench','import_hash':digest})
    return {'products':len(products),'frameworks':len(entries),'segments':sum(len(p['requirements']) for p,d in entries),'images':len(images),'archive_tables':len(raw),'import_hash':digest}
