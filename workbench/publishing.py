import json
import shutil
import sqlite3
import time
import uuid
from pathlib import Path

from . import db
from .jobs import event, require_running
from .service import DomainError, atomic_json, data_path, file_hash, json_text, product
from .settings import ROOT, settings


def publish(job):
    require_running(job['id'])
    candidates = db.rows('''SELECT a.*,s.name AS source_name FROM assets a JOIN sources s ON s.id=a.source_id
        WHERE a.product_id=? AND a.status=? AND a.quality=? ORDER BY a.id''',(job['product_id'],'approved','ok'))
    if not candidates:
        raise DomainError('没有审核通过且质量合格的镜头')
    current = product(job['product_id'])
    build_id = uuid.uuid4().hex
    destination = settings()['data']/'exports'/current['id']/build_id
    temporary = destination.with_name(build_id+'.building')
    temporary.mkdir(parents=True)
    snapshots = []
    for index, asset in enumerate(candidates):
        require_running(job['id'])
        origin = data_path(asset['path'])
        if not origin.is_file() or file_hash(origin) != asset['sha256']:
            raise DomainError('发布校验失败：视频缺失或变化，旧版本不变')
        if shutil.disk_usage(temporary).free < origin.stat().st_size+512*1024**2:
            raise DomainError('导出磁盘空间不足')
        relative = Path(asset['category'])/(asset['id']+'.mp4')
        copied = temporary/relative
        copied.parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(origin,copied)
        if file_hash(copied) != asset['sha256']:
            raise DomainError('导出副本校验失败')
        snapshot = {key:asset[key] for key in ['id','product_id','source_id','source_name','start','end','duration','actual_duration','category','sha256','revision']}
        snapshot.update(roles=json.loads(asset['roles']),tags=json.loads(asset['tags']),file=relative.as_posix(),review_status='human_approved',build_id=build_id)
        snapshots.append(snapshot)
        event(job['id'],'export','验证并导出：'+asset['category'],index+1,len(candidates))
    atomic_json(temporary/'manifest.json',{'schema_version':1,'build_id':build_id,'product':current['name'],
        'product_id':current['id'],'created':db.now(),'assets':snapshots})
    manifest_hash = file_hash(temporary/'manifest.json')
    require_running(job['id'])
    with db.transaction() as connection:
        if connection.execute('SELECT cancel_requested FROM jobs WHERE id=?',(job['id'],)).fetchone()[0]:
            raise DomainError('发布已取消；旧版本保持不变',409)
        latest = connection.execute('SELECT revision FROM products WHERE id=?',(current['id'],)).fetchone()
        if latest['revision'] != current['revision']:
            raise DomainError('发布期间产品规则变化，请重试',409)
        for asset in candidates:
            fresh = connection.execute('SELECT revision,status,quality FROM assets WHERE id=?',(asset['id'],)).fetchone()
            if fresh['revision'] != asset['revision'] or fresh['status'] != 'approved' or fresh['quality'] != 'ok':
                raise DomainError('发布期间审核变化，请重试',409)
        temporary.replace(destination)
        connection.execute('UPDATE builds SET status=? WHERE product_id=? AND status=?',('superseded',current['id'],'active'))
        connection.execute('INSERT INTO builds VALUES(?,?,?,?,?,?,?)',
            (build_id,current['id'],'active',str(destination),manifest_hash,db.now(),json.loads(job['payload'])['actor']))
        connection.executemany('INSERT INTO build_assets VALUES(?,?,?)',[(build_id,asset['id'],json_text(asset)) for asset in snapshots])
        connection.execute('UPDATE products SET active_build=? WHERE id=?',(build_id,current['id']))
        connection.execute('UPDATE jobs SET status=?,finished=? WHERE id=?',('completed',db.now(),job['id']))
        db.audit(connection,json.loads(job['payload'])['actor'],'publish',build_id,{'count':len(snapshots)})
    event(job['id'],'published','已发布 '+str(len(snapshots))+' 个镜头：'+str(destination),len(snapshots),len(snapshots))


def published_assets(product_id, build_id=None):
    current = product(product_id)
    if build_id and build_id != current['active_build']:
        raise DomainError('stale_cursor：发布版本已变化，请从首页重新查询',409)
    if not current['active_build']:
        return None,[]
    result = db.rows('''SELECT ba.snapshot,a.revision,a.status,a.quality FROM build_assets ba
        JOIN assets a ON a.id=ba.asset_id WHERE ba.build_id=? ORDER BY ba.asset_id''',(current['active_build'],))
    snapshots = []
    for record in result:
        snapshot = json.loads(record['snapshot'])
        if record['status'] == 'approved' and record['quality'] == 'ok' and record['revision'] == snapshot['revision']:
            snapshots.append(snapshot)
    return current['active_build'],snapshots


def backup():
    config = settings()
    destination = Path(config['backup_destination']) if config['backup_destination'] else config['data']/'backups'
    destination.mkdir(parents=True,exist_ok=True)
    target = destination/('metadata-'+time.strftime('%Y%m%d-%H%M%S')+'-'+uuid.uuid4().hex[:6]+'.sqlite3')
    source = db.connect()
    copied = sqlite3.connect(target)
    try:
        source.backup(copied)
        if copied.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise DomainError('备份完整性检查失败')
    finally:
        source.close()
        copied.close()
    shutil.copy2(ROOT/'settings.json',target.with_suffix('.settings.json'))
    return {'path':str(target),'independent_destination_configured':bool(config['backup_destination'])}
