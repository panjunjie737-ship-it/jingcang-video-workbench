import json
import os
import subprocess
import time
import uuid
from pathlib import Path

from workbench import db, jobs, publishing, review, service, worker
from workbench.settings import ROOT, settings


def main():
    workspace=ROOT/'data'/'validation'/('pipeline-'+uuid.uuid4().hex[:8])
    os.environ['MATERIAL_DATA']=str(workspace/'catalog')
    config=settings()
    fixtures=workspace/'input'
    fixtures.mkdir(parents=True)
    config['source_roots']=[str(fixtures)]
    for module in [service,jobs,publishing,worker,db]:
        module.settings=lambda:config
    ffmpeg=config['engine']/'tools'/'ffmpeg'/'bin'/'ffmpeg.exe'
    source=fixtures/'验证视频_测试图.mp4'
    subprocess.run([str(ffmpeg),'-hide_banner','-loglevel','error','-f','lavfi','-i',
        'testsrc2=size=320x180:rate=25:duration=9','-c:v','libx264','-pix_fmt','yuv420p',str(source)],check=True)
    os.utime(source,(time.time()-120,time.time()-120))
    original=service.file_hash(source)
    db.init()
    product_id=service.create_product('验证专用（非真实产品素材）',service.template(),'test-runner')
    payload={'files':service.scan_directory(fixtures),'config':service.product(product_id)['config']}
    job_id=jobs.enqueue(product_id,'process',payload,'test-runner')
    job=db.rows('SELECT * FROM jobs WHERE id=?',(job_id,))[0]
    started=time.perf_counter()
    worker.run_process(job)
    cold=time.perf_counter()-started
    with db.transaction() as connection:
        connection.execute('UPDATE jobs SET status=? WHERE id=?',('completed',job_id))
    assets=db.rows('SELECT * FROM assets ORDER BY start')
    assert len(assets)>=2 and all(asset['status']=='pending' for asset in assets)
    assert all(asset['quality']=='ok' for asset in assets),assets
    assert publishing.published_assets(product_id)[1]==[]
    review.review([{'id':asset['id'],'revision':asset['revision']} for asset in assets],None,None,None,'approved','test-runner')
    publish_id=jobs.enqueue(product_id,'publish',{},'test-runner')
    publishing.publish(db.rows('SELECT * FROM jobs WHERE id=?',(publish_id,))[0])
    build,output=publishing.published_assets(product_id)
    assert len(output)==len(assets)
    next_job=jobs.enqueue(product_id,'process',payload,'test-runner')
    started=time.perf_counter()
    worker.run_process(db.rows('SELECT * FROM jobs WHERE id=?',(next_job,))[0])
    warm=time.perf_counter()-started
    assert len(db.rows('SELECT * FROM assets'))==len(assets)
    assert all(asset['status']=='approved' for asset in db.rows('SELECT * FROM assets'))
    assert service.file_hash(source)==original
    report={'passed':True,'synthetic_only':True,'sources':1,'clips':len(assets),'duration_seconds':9,
        'cold_seconds':round(cold,2),'warm_seconds':round(warm,2),'build_id':build,
        'export_path':db.rows('SELECT path FROM builds WHERE id=?',(build,))[0]['path'],
        'original_unchanged':True,'paid_api_calls':0,'note':'验证流程可用；不代表产品分类准确率或15条真实素材性能'}
    service.atomic_json(ROOT/'data'/'pipeline-validation.json',report)
    service.atomic_json(workspace/'report.json',report)
    print(json.dumps(report,ensure_ascii=False,indent=2),flush=True)


if __name__=='__main__':
    main()
