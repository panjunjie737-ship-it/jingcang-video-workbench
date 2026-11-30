import json
import os
import queue
import subprocess
import threading
import time

from . import db
from .jobs import cancelled, event, ingest, register_result, require_running
from .publishing import backup, publish
from .service import atomic_json
from .settings import ROOT, settings


def register_checkpoints(job, workspace, sources, registered, failures):
    for source in sources:
        source_id = source['id']
        path = workspace/'sources'/(source_id+'.json')
        if source_id in registered or any(item.get('id') == source_id for item in failures) or not path.is_file():
            continue
        try:
            result = json.loads(path.read_text(encoding='utf-8'))
            if result['id'] != source_id or not result['clips']:
                raise RuntimeError('源结果身份不符或没有镜头')
            register_result(job,[result])
            registered.add(source_id)
            event(job['id'],'registered',f"已安全入库：{source['name']}；{len(result['clips'])}个镜头待审核")
        except Exception as error:
            failures.append({'id':source_id,'name':source['name'],'stage':'register','error':str(error)})
            event(job['id'],'source_failed','入库隔离：'+source['name']+'；'+str(error))


def run_process(job):
    started = time.perf_counter()
    config = settings()
    ingestion_failures = []
    sources = ingest(job,ingestion_failures)
    ingest_seconds = time.perf_counter()-started
    require_running(job['id'])
    payload = json.loads(job['payload'])
    workspace = config['data']/'jobs'/job['id']
    workspace.mkdir(parents=True,exist_ok=True)
    request = {'engine':str(config['engine']),'sources':sources,'config':payload['config'],
        'cache':str(config['data']/'cache'),'result_file':str(workspace/'result.json'),'cancel_file':str(workspace/'cancel'),
        'ingest_failures':ingestion_failures}
    atomic_json(workspace/'request.json',request)
    atomic_json(workspace/'failures.json',ingestion_failures)
    if not sources:
        atomic_json(workspace/'summary.json',{'total':len(ingestion_failures),'registered':0,'failed':len(ingestion_failures),
                    'ingest_seconds':round(ingest_seconds,3),'seconds':round(time.perf_counter()-started,3)})
        raise RuntimeError('没有通过SHA256校验的可处理源；详见failures.json')
    registered = set()
    registration_failures = []
    environment = dict(os.environ,PYTHONIOENCODING='utf-8',PYTHONUTF8='1',PYTHONDONTWRITEBYTECODE='1',HF_HUB_OFFLINE='1')
    command = [str(config['engine_python']),'-m','workbench.bridge',str(workspace/'request.json')]
    process = subprocess.Popen(command,cwd=ROOT,env=environment,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                               text=True,encoding='utf-8',errors='replace',creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    messages = queue.Queue()
    def reader():
        for line in process.stdout:
            messages.put(line.rstrip())
        process.stdout.close()
    reader_thread = threading.Thread(target=reader,daemon=True)
    reader_thread.start()
    with (workspace/'engine.log').open('a',encoding='utf-8') as logfile:
        while process.poll() is None or not messages.empty() or reader_thread.is_alive():
            if cancelled(job['id']):
                (workspace/'cancel').touch(exist_ok=True)
            with db.transaction() as connection:
                connection.execute('UPDATE jobs SET heartbeat=? WHERE id=?',(db.now(),job['id']))
            try:
                line = messages.get(timeout=1)
            except queue.Empty:
                continue
            logfile.write(line+'\n')
            logfile.flush()
            if line.startswith('WB:'):
                progress = json.loads(line[3:])
                event(job['id'],**progress)
                if progress['stage'] == 'source_complete':
                    register_checkpoints(job,workspace,sources,registered,registration_failures)
    register_checkpoints(job,workspace,sources,registered,registration_failures)
    failures = json.loads((workspace/'failures.json').read_text(encoding='utf-8'))+registration_failures
    if process.returncode:
        lines = (workspace/'engine.log').read_text(encoding='utf-8').splitlines()
        failures.append({'stage':'engine','error':' / '.join(lines[-4:])[-1800:]})
    missing = {source['id'] for source in sources}-registered-{item.get('id') for item in failures}
    failures.extend({'id':source_id,'stage':'incomplete','error':'源处理未完成，已有成功源保留'} for source_id in sorted(missing))
    atomic_json(workspace/'failures.json',failures)
    summary_path = workspace/'summary.json'
    summary = json.loads(summary_path.read_text(encoding='utf-8')) if summary_path.exists() else {}
    summary.update(registered=len(registered),failed_sources=len(sources)+len(ingestion_failures)-len(registered),
                   ingest_seconds=round(ingest_seconds,3),wall_seconds=round(time.perf_counter()-started,3),
                   registered_source_ids=sorted(registered))
    atomic_json(summary_path,summary)
    require_running(job['id'])
    if not registered:
        raise RuntimeError('没有源成功入库：'+'；'.join(item['error'] for item in failures)[:1600])
    if failures:
        event(job['id'],'partial',f'部分完成：{len(registered)}源已入库，{summary["failed_sources"]}源未入库；异常见处理日志/failures.json，成功镜头待审核')
        return 'partial'
    event(job['id'],'ready_for_review','处理完成，所有新镜头等待人工审核',len(sources),len(sources))
    return 'completed'


def run_job(job):
    try:
        status = 'completed'
        if job['kind'] == 'process':
            status = run_process(job)
        elif job['kind'] == 'publish':
            publish(job)
        else:
            raise RuntimeError('未知任务类型')
        with db.transaction() as connection:
            connection.execute('UPDATE jobs SET status=?,finished=? WHERE id=?',(status,db.now(),job['id']))
    except Exception as error:
        status = 'cancelled' if cancelled(job['id']) else 'failed'
        event(job['id'],status,str(error)[:2000])
        with db.transaction() as connection:
            connection.execute('UPDATE jobs SET status=?,finished=? WHERE id=?',(status,db.now(),job['id']))


def main():
    import msvcrt
    db.init()
    lock = (settings()['data']/'worker.lock').open('a+b')
    lock.seek(0)
    if lock.read(1) == b'':
        lock.write(b'0')
        lock.flush()
    lock.seek(0)
    try:
        msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
    except OSError:
        raise SystemExit('Worker already running')
    with db.transaction() as connection:
        connection.execute('UPDATE jobs SET status=?,stage=?,message=?,finished=? WHERE status=?',
                           ('interrupted','interrupted','Worker曾中断，请检查后重试；已完成缓存保留',db.now(),'running'))
    def maintenance():
        last_backup = 0
        while True:
            atomic_json(settings()['data']/'worker-status.json',{'pid':os.getpid(),'heartbeat':time.time()})
            if time.time()-last_backup > settings()['metadata_backup_hours']*3600:
                try:
                    result = backup()
                    atomic_json(settings()['data']/'backup-status.json',{**result,'completed':db.now(),'error':None})
                except Exception as error:
                    atomic_json(settings()['data']/'backup-status.json',{'error':str(error),'completed':None})
                last_backup = time.time()
            time.sleep(5)
    threading.Thread(target=maintenance,daemon=True).start()
    while True:
        with db.transaction() as connection:
            candidate = connection.execute('SELECT * FROM jobs WHERE status=? ORDER BY created,id LIMIT 1',('queued',)).fetchone()
            job = dict(candidate) if candidate else None
            if job:
                connection.execute('UPDATE jobs SET status=?,started=?,heartbeat=? WHERE id=?',('running',db.now(),db.now(),job['id']))
        if job:
            run_job(job)
        else:
            time.sleep(1)


if __name__ == '__main__':
    main()
