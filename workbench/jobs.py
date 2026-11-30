import hashlib
import json
import shutil
import time
import uuid
from pathlib import Path

from . import db
from .settings import settings
from .service import DomainError, data_path, file_hash, json_text, product, safe_path


def enqueue(product_id, kind, payload, actor, parent=None):
    product(product_id)
    job_id = uuid.uuid4().hex
    with db.transaction() as connection:
        if connection.execute('SELECT 1 FROM jobs WHERE product_id=? AND status IN (?,?)', (product_id,'queued','running')).fetchone():
            raise DomainError('该产品已有排队或进行中的任务',409)
        attempt = 1
        if parent:
            attempt = connection.execute('SELECT attempt FROM jobs WHERE id=?',(parent,)).fetchone()[0]+1
        payload['actor'] = actor
        connection.execute('INSERT INTO jobs(id,product_id,kind,status,payload,created,parent_id,attempt) VALUES(?,?,?,?,?,?,?,?)',
                           (job_id,product_id,kind,'queued',json_text(payload),db.now(),parent,attempt))
        db.audit(connection,actor,'enqueue',job_id,{'kind':kind,'parent':parent})
    return job_id


def event(job_id, stage, message, done=None, total=None):
    with db.transaction() as connection:
        connection.execute('UPDATE jobs SET stage=?,message=?,done=COALESCE(?,done),total=COALESCE(?,total),heartbeat=? WHERE id=?',
                           (stage,message,done,total,db.now(),job_id))
        connection.execute('INSERT INTO job_events(job_id,stage,message,created) VALUES(?,?,?,?)', (job_id,stage,message,db.now()))


def cancelled(job_id):
    result = db.rows('SELECT cancel_requested FROM jobs WHERE id=?',(job_id,))
    return bool(result and result[0]['cancel_requested'])


def require_running(job_id):
    if cancelled(job_id):
        raise DomainError('任务已取消；完成的缓存保留',409)


def managed_source(job, source_id):
    records = db.rows('''SELECT s.* FROM sources s JOIN product_sources p ON p.source_id=s.id
        WHERE p.product_id=? AND s.id=?''',(job['product_id'],source_id))
    if not records:
        raise DomainError('源不属于当前产品：'+source_id,403)
    record = records[0]
    path = data_path(record['path'])
    if not path.is_file() or path.stat().st_size != record['bytes'] or file_hash(path) != source_id:
        raise DomainError('库内源副本缺失或SHA256校验失败：'+source_id)
    return {'id':source_id,'path':str(path),'name':record['name']}


def ingest_source(job, entry, index, inputs):
    if 'source_id' in entry:
        return managed_source(job,entry['source_id'])
    source = safe_path(entry['path'],settings()['source_roots'])
    if not source.exists():
        matches = db.rows('''SELECT s.id FROM sources s JOIN product_sources p ON p.source_id=s.id
            WHERE p.product_id=? AND (s.original_path=? OR EXISTS
            (SELECT 1 FROM source_locations l WHERE l.source_id=s.id AND l.path=?))''',
            (job['product_id'],str(source),str(source)))
        if len(matches) != 1:
            raise DomainError('原路径缺失且无法唯一匹配库内副本：'+source.name)
        return managed_source(job,matches[0]['id'])
    before = source.stat()
    if before.st_size != entry['bytes'] or before.st_mtime_ns != entry['mtime_ns']:
        raise DomainError('提交后原片发生变化，请重新扫描：'+source.name)
    if time.time()-before.st_mtime < 30:
        raise DomainError('原片刚修改，请30秒后重新提交：'+source.name)
    event(job['id'],'import','校验原片：'+source.name,index,len(inputs))
    source_id = file_hash(source)
    after = source.stat()
    if (before.st_size,before.st_mtime_ns) != (after.st_size,after.st_mtime_ns):
        raise DomainError('读取期间原片变化：'+source.name)
    existing = db.rows('SELECT * FROM sources WHERE id=?',(source_id,))
    destination = Path(existing[0]['path']) if existing else settings()['data']/'objects'/source_id[:2]/(source_id+source.suffix.lower())
    if not destination.exists():
        if shutil.disk_usage(settings()['data']).free < before.st_size+512*1024**2:
            raise DomainError('磁盘空间不足')
        destination.parent.mkdir(parents=True,exist_ok=True)
        temporary = destination.with_suffix(destination.suffix+'.partial')
        shutil.copy2(source,temporary)
        if file_hash(temporary) != source_id:
            raise DomainError('原片复制校验失败：'+source.name)
        temporary.replace(destination)
    elif file_hash(destination) != source_id:
        raise DomainError('库内源对象损坏，停止处理：'+source_id)
    with db.transaction() as connection:
        connection.execute('INSERT OR IGNORE INTO sources VALUES(?,?,?,?,?,?)',
                           (source_id,str(destination),str(source),source.name,before.st_size,db.now()))
        connection.execute('INSERT OR IGNORE INTO source_locations VALUES(?,?)',(source_id,str(source)))
        connection.execute('INSERT OR IGNORE INTO product_sources VALUES(?,?)',(job['product_id'],source_id))
    return {'id':source_id,'path':str(destination),'name':source.name}


def ingest(job, failures=None):
    payload = json.loads(job['payload'])
    inputs = [{'source_id':source_id} for source_id in payload['source_ids']] if 'source_ids' in payload else payload.get('files',[])
    result = []
    for index, entry in enumerate(inputs):
        require_running(job['id'])
        try:
            source = ingest_source(job,entry,index,inputs)
            result.append(source)
            event(job['id'],'import','原片已入库/副本SHA256通过：'+source['name'],index+1,len(inputs))
        except Exception as error:
            require_running(job['id'])
            if failures is None:
                raise
            failure = {'id':entry.get('source_id'),'name':entry.get('name',entry.get('path',entry.get('source_id'))),
                       'stage':'import','error':str(error)}
            failures.append(failure)
            event(job['id'],'source_failed','导入隔离：'+str(failure['name'])+'；'+str(error),index+1,len(inputs))
    return list({item['id']:item for item in result}.values())


def register_result(job, result):
    with db.transaction() as connection:
        for source in result:
            for clip in source['clips']:
                path = data_path(clip['path'])
                if not path.is_file() or file_hash(path) != clip['sha256']:
                    raise DomainError('处理结果文件缺失或校验失败')
                identity = [job['product_id'],source['id'],round(clip['start'],6),round(clip['end'],6),clip['render_key']]
                asset_id = hashlib.sha256(json_text(identity).encode()).hexdigest()[:32]
                connection.execute('''INSERT OR IGNORE INTO assets
                    (id,product_id,source_id,job_id,start,end,duration,actual_duration,path,thumbnail,sha256,
                     predicted_category,confidence,category,roles,quality,created)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (asset_id,job['product_id'],source['id'],job['id'],clip['start'],clip['end'],clip['end']-clip['start'],
                     clip['actual_duration'],str(path),clip['thumbnail'],clip['sha256'],clip['predicted_category'],
                     clip['confidence'],clip['predicted_category'],json_text(clip['roles']),clip['quality'],db.now()))
                current = connection.execute('SELECT predicted_category,confidence FROM assets WHERE id=?',(asset_id,)).fetchone()
                if (current['predicted_category'],current['confidence']) != (clip['predicted_category'],clip['confidence']):
                    connection.execute('''UPDATE assets SET predicted_category=?,confidence=?,category=?,roles=?,revision=revision+1
                        WHERE id=? AND status='pending' AND NOT EXISTS(SELECT 1 FROM review_events WHERE asset_id=?)''',
                        (clip['predicted_category'],clip['confidence'],clip['predicted_category'],json_text(clip['roles']),asset_id,asset_id))
        db.audit(connection,json.loads(job['payload'])['actor'],'register_result',job['id'],
                 {'sources':len(result),'clips':sum(len(item['clips']) for item in result),'policy':'all_pending'})
