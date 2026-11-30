import argparse
import json
import os
import shutil
import time
from pathlib import Path

from fastapi.testclient import TestClient

from workbench import api, db, jobs, service, worker
from workbench.bridge import BRIDGE_VERSION, signature
from workbench.settings import ROOT, settings


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('workspace')
    parser.add_argument('--phase',choices=['single','mixed','warm'],default='single')
    parser.add_argument('--verify-only',action='store_true')
    args = parser.parse_args()
    workspace = Path(args.workspace).resolve()
    if not workspace.is_relative_to(ROOT/'data'/'validation'):
        raise SystemExit('Validation workspace must be inside data/validation')
    reference = json.loads((ROOT/'data/jobs/5d7318bdc2364a86804f1296a5400d20/request.json').read_text(encoding='utf-8'))
    failed = next(source for source in reference['sources'] if source['id'].startswith('88af601f'))
    normal = reference['sources'][0]
    os.environ['MATERIAL_DATA'] = str(workspace/'catalog')
    os.environ['MATERIAL_LOCAL_NO_AUTH'] = '1'
    config = settings()
    db.init()
    rules = service.validate_config(json.loads((workspace/'suggested-rules.json').read_text(encoding='utf-8')))
    products = db.rows('SELECT id FROM products')
    product_id = products[0]['id'] if products else service.create_product('隔离技术验证（产品类别未确认）',rules,'validation')
    for source in [failed,normal]:
        destination = config['data']/'objects'/source['id'][:2]/(source['id']+'.mp4')
        if not destination.exists():
            destination.parent.mkdir(parents=True,exist_ok=True)
            shutil.copy2(source['path'],destination)
        assert service.file_hash(destination) == source['id']
        with db.transaction() as connection:
            connection.execute('INSERT OR IGNORE INTO sources VALUES(?,?,?,?,?,?)',
                (source['id'],str(destination),source['path'],source['name'],destination.stat().st_size,db.now()))
            connection.execute('INSERT OR IGNORE INTO product_sources VALUES(?,?)',(product_id,source['id']))
        key = signature([BRIDGE_VERSION,service.file_hash(config['engine']/'material_engine.py'),source['id'],rules['detector']['threshold']])
        atomic = Path(reference['cache'])/'atomic'/key/'scenes.json'
        if atomic.exists():
            service.atomic_json(config['data']/'cache/atomic'/key/'scenes.json',json.loads(atomic.read_text()))
    identifiers = [failed['id']]
    if args.phase == 'mixed':
        invalid = config['data']/'invalid-video.mp4'
        if not invalid.exists():
            invalid.write_bytes(b'intentionally invalid media for isolation test; not an original video')
        identity = service.file_hash(invalid)
        with db.transaction() as connection:
            connection.execute('INSERT OR IGNORE INTO sources VALUES(?,?,?,?,?,?)',
                (identity,str(invalid),str(invalid),'synthetic-invalid.mp4',invalid.stat().st_size,db.now()))
            connection.execute('INSERT OR IGNORE INTO product_sources VALUES(?,?)',(product_id,identity))
        identifiers = [identity,normal['id'],failed['id']]
    report_path = workspace/(args.phase+'-report.json')
    if args.verify_only:
        previous = json.loads(report_path.read_text(encoding='utf-8'))
        before, job_id, elapsed = previous['assets_before'], previous['job_id'], previous['seconds']
    else:
        before = db.rows('SELECT count(*) AS count FROM assets')[0]['count']
        job_id = jobs.enqueue(product_id,'process',{'source_ids':identifiers,'config':rules},'validation')
        with db.transaction() as connection:
            connection.execute("UPDATE jobs SET status='running',started=? WHERE id=?",(db.now(),job_id))
        job = db.rows('SELECT * FROM jobs WHERE id=?',(job_id,))[0]
        started = time.perf_counter()
        worker.run_job(job)
        elapsed = time.perf_counter()-started
    final = db.rows('SELECT status,done,total,message FROM jobs WHERE id=?',(job_id,))[0]
    expected = 'partial' if args.phase == 'mixed' else 'completed'
    report = {'phase':args.phase,'job_id':job_id,'product_id':product_id,'state':final,'seconds':elapsed,
              'assets_before':before,'quality_counts':db.rows('SELECT quality,count(*) AS count FROM assets GROUP BY quality'),
              'assets_after':db.rows('SELECT count(*) AS count FROM assets')[0]['count'],
              'passed':False,'isolated_only':True,'classification_accuracy_evaluated':False}
    service.atomic_json(report_path,report)
    assert final['status'] == expected,final
    assert db.rows("SELECT count(*) AS count FROM assets WHERE status!='pending'")[0]['count'] == 0
    assert not db.rows('SELECT * FROM builds') and not db.rows('SELECT * FROM review_events')
    with TestClient(api.app,base_url='http://127.0.0.1',client=('127.0.0.1',50000)) as client:
        assets = client.get('/api/assets',params={'product_id':product_id,'limit':100}).json()['items']
        good = next(asset for asset in assets if asset['quality']=='ok')
        response = client.get(good['video_url'],headers={'Range':'bytes=0-1023'})
        assert response.status_code == 206 and len(response.content)==1024
        abnormal = next(asset for asset in assets if asset['quality']!='ok')
        rejected = client.post('/api/review',headers={'X-Workbench':'1'},json={
            'items':[{'id':abnormal['id'],'revision':abnormal['revision']}],'status':'approved'})
        assert rejected.status_code == 400 and '异常镜头不能通过' in rejected.text
        assert not db.rows('SELECT * FROM review_events')
        report.update(range_status=response.status_code,playable_asset=good['id'],abnormal_asset=abnormal['id'],
                      abnormal_review_status=rejected.status_code)
    report['source_unchanged'] = all(service.file_hash(source['path'])==source['id'] for source in [failed,normal])
    assert report['source_unchanged']
    if args.phase == 'warm':
        assert report['assets_before'] == report['assets_after']
    report['passed'] = True
    service.atomic_json(report_path,report)
    print(json.dumps(report,ensure_ascii=False,indent=2),flush=True)


if __name__ == '__main__':
    main()
