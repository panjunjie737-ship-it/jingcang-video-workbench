"""Durable, downstream-only Feishu backflow for production milestones.

The workbench remains the source of truth.  Feishu receives projections and may
only write the four explicitly approved management fields back.
"""
import hashlib
import json
import os
import pathlib
import shutil
import sqlite3
import subprocess
import threading
import uuid
from datetime import date

import httpx

from . import db, service


SCHEMA = '''
CREATE TABLE IF NOT EXISTS feishu_outbox(
  id TEXT PRIMARY KEY,
  idempotency_key TEXT UNIQUE NOT NULL,
  production_id TEXT NOT NULL,
  product_id TEXT NOT NULL,
  event_type TEXT NOT NULL,
  revision TEXT NOT NULL,
  payload TEXT NOT NULL,
  payload_hash TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('pending','syncing','synced','failed')),
  attempts INTEGER NOT NULL DEFAULT 0,
  last_error TEXT NOT NULL DEFAULT '',
  remote_record_id TEXT NOT NULL DEFAULT '',
  created TEXT NOT NULL,
  updated TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS feishu_outbox_production
  ON feishu_outbox(product_id,production_id,created);
CREATE TABLE IF NOT EXISTS feishu_management_feedback(
  production_id TEXT PRIMARY KEY,
  product_id TEXT NOT NULL,
  content TEXT NOT NULL,
  revision INTEGER NOT NULL,
  actor TEXT NOT NULL,
  updated TEXT NOT NULL
);
'''

EVENT_TYPES = {'framework_saved', 'voice_ready', 'master_ready', 'capcut_exported'}
FEEDBACK_FIELDS = {'owner', 'due_date', 'review_status', 'management_note'}
CONFIG_NAMES = ('FEISHU_APP_ID','FEISHU_APP_SECRET','FEISHU_BITABLE_APP_TOKEN',
                'FEISHU_FRAMEWORK_TABLE_ID','FEISHU_DAILY_TABLE_ID')
TOKEN_URL = 'https://accounts.feishu.cn/oauth/v3/token'
OPEN_API = 'https://open.feishu.cn/open-apis/bitable/v1'
BRIDGE_POINTER = pathlib.Path(__file__).resolve().parent.parent/'data'/'feishu-bridge.json'
_SYNC_LOCK = threading.Lock()


def _encoded(value):
    return service.json_text(value)


def _hash(value):
    return hashlib.sha256(_encoded(value).encode('utf-8')).hexdigest()


def _public(row):
    return {
        'id': row['id'], 'event_type': row['event_type'], 'revision': row['revision'],
        'status': row['status'], 'attempts': row['attempts'],
        'last_error': row['last_error'], 'remote_record_id': row['remote_record_id'],
        'created': row['created'], 'updated': row['updated'],
    }


def enqueue(event_type, production_id, product_id, payload):
    """Append one immutable milestone event, idempotent per milestone revision."""
    from . import production
    production.read(production_id, product_id)
    if event_type not in EVENT_TYPES:
        raise service.DomainError('飞书回流里程碑类型无效')
    if not isinstance(payload, dict) or payload.get('revision') in (None, ''):
        raise service.DomainError('飞书回流记录缺少版本')
    revision = str(payload['revision'])
    key = hashlib.sha256(f'{production_id}:{event_type}:{revision}'.encode('utf-8')).hexdigest()
    payload_hash = _hash(payload)
    timestamp = db.now()
    with db.transaction() as connection:
        existing = connection.execute(
            'SELECT * FROM feishu_outbox WHERE idempotency_key=?', (key,)
        ).fetchone()
        if existing:
            existing = dict(existing)
            if existing['payload_hash'] != payload_hash:
                raise service.DomainError('同一里程碑版本的同步内容发生变化', 409)
            return _public(existing)
        identifier = str(uuid.uuid4())
        connection.execute('''INSERT INTO feishu_outbox(
          id,idempotency_key,production_id,product_id,event_type,revision,payload,payload_hash,
          status,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
          (identifier,key,production_id,product_id,event_type,revision,_encoded(payload),payload_hash,
           'pending',timestamp,timestamp))
        db.audit(connection, 'system', 'enqueue_feishu_backflow', identifier,
                 {'production_id':production_id,'product_id':product_id,'event_type':event_type,'revision':revision})
    return _public(db.rows('SELECT * FROM feishu_outbox WHERE id=?', (identifier,))[0])


def safe_enqueue(event_type, production_id, product_id, payload):
    """Never let an optional downstream projection block local production."""
    try:
        if configuration().get('mode')=='verified_bridge' and event_type!='framework_saved':
            return None
        result=enqueue(event_type, production_id, product_id, payload)
        kick()
        return result
    except Exception:
        return None


def status(production_id, product_id):
    from . import production
    production.read(production_id, product_id)
    config=configuration()
    if config.get('mode')=='verified_bridge':
        _reconcile_verified_bridge_status(production_id,product_id,config)
    rows = db.rows('''SELECT * FROM feishu_outbox
      WHERE production_id=? AND product_id=? ORDER BY created,id''', (production_id,product_id))
    counts = {name: sum(1 for row in rows if row['status']==name)
              for name in ('pending','syncing','synced','failed')}
    return {'production_id':production_id,'counts':counts,'items':[_public(row) for row in rows],
            'configured':config['configured'],'missing':config['missing'],
            'feedback':get_feedback(production_id,product_id)}


def retry(event_id, production_id, product_id, actor):
    from . import production
    production.read(production_id, product_id)
    with db.transaction() as connection:
        row = connection.execute('SELECT * FROM feishu_outbox WHERE id=?', (event_id,)).fetchone()
        if not row:
            raise service.DomainError('同步记录不存在', 404)
        row = dict(row)
        if row['production_id'] != production_id or row['product_id'] != product_id:
            raise service.DomainError('同步记录不属于该制作任务', 409)
        connection.execute("UPDATE feishu_outbox SET status='pending',last_error='',updated=? WHERE id=?",
                           (db.now(),event_id))
        db.audit(connection, actor, 'retry_feishu_backflow', event_id,
                 {'production_id':production_id,'product_id':product_id})
    return _public(db.rows('SELECT * FROM feishu_outbox WHERE id=?', (event_id,))[0])


def _normalize_feedback(feedback):
    if set(feedback) != FEEDBACK_FIELDS:
        raise service.DomainError('飞书只允许回写负责人、截止日期、审核状态和管理备注')
    result = {key: str(feedback.get(key,'')).strip() for key in FEEDBACK_FIELDS}
    limits = {'owner':200,'due_date':40,'review_status':100,'management_note':4000}
    if any(len(result[key]) > limits[key] for key in result):
        raise service.DomainError('飞书管理字段长度超出限制')
    if result['due_date']:
        try: date.fromisoformat(result['due_date'])
        except ValueError: raise service.DomainError('截止日期必须是 YYYY-MM-DD')
    return {key:result[key] for key in ('owner','due_date','review_status','management_note')}


def save_feedback(production_id, product_id, feedback, actor):
    from . import production
    production.read(production_id, product_id)
    content = _normalize_feedback(feedback)
    with db.transaction() as connection:
        current = connection.execute(
            'SELECT revision FROM feishu_management_feedback WHERE production_id=?', (production_id,)
        ).fetchone()
        revision = (current['revision'] if current else 0) + 1
        connection.execute('''INSERT INTO feishu_management_feedback(
          production_id,product_id,content,revision,actor,updated) VALUES(?,?,?,?,?,?)
          ON CONFLICT(production_id) DO UPDATE SET product_id=excluded.product_id,
          content=excluded.content,revision=excluded.revision,actor=excluded.actor,updated=excluded.updated''',
          (production_id,product_id,_encoded(content),revision,actor,db.now()))
        db.audit(connection,actor,'save_feishu_management_feedback',production_id,
                 {'product_id':product_id,'fields':sorted(FEEDBACK_FIELDS),'revision':revision})
    return content | {'revision':revision}


def get_feedback(production_id, product_id):
    rows = db.rows('SELECT * FROM feishu_management_feedback WHERE production_id=? AND product_id=?',
                   (production_id,product_id))
    if not rows:
        return None
    return json.loads(rows[0]['content']) | {'revision':rows[0]['revision']}


def configuration():
    values = {name:os.environ.get(name,'').strip() for name in CONFIG_NAMES}
    if all(values.values()):
        return values | {'configured':True,'missing':[],'mode':'environment'}
    bridge_value=os.environ.get('MATERIAL_FEISHU_BRIDGE_ROOT','').strip()
    if not bridge_value and BRIDGE_POINTER.is_file():
        try:
            pointer=json.loads(BRIDGE_POINTER.read_text(encoding='utf-8-sig'))
            bridge_value=str(pointer.get('bridge_root','')).strip() if isinstance(pointer,dict) else ''
        except (OSError,ValueError):
            bridge_value=''
    if bridge_value:
        root=pathlib.Path(bridge_value).resolve()
        required={
            'bridge_runner':root/'run.ps1',
            'dpapi_credential':root/'.private'/'feishu_secret.dpapi',
            'actor_mapping':root/'.private'/'team-actors.json',
        }
        missing=[name for name,path in required.items() if not path.is_file()]
        return {'configured':not missing,'missing':missing,'mode':'verified_bridge',
                'bridge_root':str(root)}
    return values | {'configured':False,'missing':[name for name,value in values.items() if not value],
                     'mode':'unconfigured'}


def _json_output(text):
    for line in reversed((text or '').splitlines()):
        line=line.strip()
        if not line.startswith('{'):continue
        try:return json.loads(line)
        except ValueError:continue
    raise service.DomainError('飞书桥接未返回可解析状态',502)


def _run_verified_bridge(config, *, production_id='', product_id=''):
    root=pathlib.Path(config['bridge_root'])
    marker=f'__FEEDBACK__:{production_id}' if production_id else '__TEAM_ONLY__'
    product=product_id if production_id else '__TEAM_ONLY__'
    shell=shutil.which('pwsh.exe') or shutil.which('powershell.exe') or 'powershell.exe'
    command=[shell,'-NoProfile','-NonInteractive','-WindowStyle','Hidden',
             '-ExecutionPolicy','Bypass','-File',str(root/'run.ps1'),
             '-ProductId',marker,'-ProductName',product]
    flags=0x08000000 if os.name=='nt' else 0
    try:
        completed=subprocess.run(command,cwd=str(root),capture_output=True,text=True,
                                 encoding='utf-8',errors='replace',timeout=120,
                                 creationflags=flags,check=False)
    except subprocess.TimeoutExpired:
        raise service.DomainError('飞书桥接执行超时',502)
    if completed.returncode:
        raise service.DomainError('飞书桥接执行失败，请查看桥接状态文件',502)
    return _json_output(completed.stdout)


def _read_verified_bridge_status(config):
    path=pathlib.Path(config['bridge_root'])/'team_status.json'
    try:
        value=json.loads(path.read_text(encoding='utf-8-sig'))
        if not isinstance(value,dict):raise ValueError('status must be an object')
        return value
    except (OSError,ValueError):
        return {'status':'team_sync_pending','items':[]}


def _verified_bridge_match(result,production_id):
    return next((item for item in result.get('items',[])
                 if isinstance(item,dict) and item.get('production_id')==production_id
                 and item.get('record_id')),None)


def _reconcile_verified_bridge_status(production_id,product_id,config):
    result=_read_verified_bridge_status(config)
    match=_verified_bridge_match(result,production_id)
    if not match:return False
    with db.transaction() as connection:
        connection.execute('''UPDATE feishu_outbox SET status='synced',last_error='',
          remote_record_id=?,updated=? WHERE production_id=? AND product_id=?
          AND event_type='framework_saved' AND status!='synced' ''',
          (match['record_id'],db.now(),production_id,product_id))
    return True


def _sync_verified_bridge(row, config):
    # The central server runs under a non-interactive Windows identity.  It must
    # never attempt to decrypt the interactive user's DPAPI credential.  The
    # separately scheduled bridge owns Feishu access and publishes this
    # credential-free status projection for reconciliation here.
    result=_read_verified_bridge_status(config)
    match=_verified_bridge_match(result,row['production_id'])
    timestamp=db.now()
    with db.transaction() as connection:
        if match and match.get('record_id'):
            connection.execute("UPDATE feishu_outbox SET status='synced',last_error='',remote_record_id=?,updated=? WHERE id=?",
                               (match['record_id'],timestamp,row['id']))
        else:
            messages={
                'waiting_for_actor_mapping':'飞书桥接等待确认镜仓账号与飞书姓名映射',
                'waiting_for_personal_save':'飞书桥接等待个人账号完成一次真实框架保存',
                'team_sync_busy':'飞书桥接正在执行，稍后会自动重试',
                'team_sync_pending':'飞书桥接等待定时同步结果',
            }
            message=messages.get(result.get('status'),'当前框架尚未满足飞书正式回流条件')
            connection.execute("UPDATE feishu_outbox SET status='pending',last_error=?,updated=? WHERE id=?",
                               (message,timestamp,row['id']))
    return _public(db.rows('SELECT * FROM feishu_outbox WHERE id=?',(row['id'],))[0]) | {
        'configured':True,'mode':'verified_bridge'}


def _client_token(event_id, suffix='framework'):
    if suffix == 'framework':
        return str(uuid.UUID(event_id))
    raw = bytearray(hashlib.sha256(f'{event_id}:{suffix}'.encode()).digest()[:16])
    raw[6] = (raw[6] & 0x0f) | 0x40
    raw[8] = (raw[8] & 0x3f) | 0x80
    return str(uuid.UUID(bytes=bytes(raw)))


def _response_json(response, operation):
    if response.status_code >= 400:
        raise service.DomainError(f'{operation} HTTP {response.status_code}', 502)
    try:
        value = response.json()
    except ValueError:
        raise service.DomainError(f'{operation}返回了无效 JSON', 502)
    if value.get('code') not in (None,0):
        raise service.DomainError(f'{operation}失败（错误码 {value.get("code")}）', 502)
    return value


def _tenant_token(client, config):
    response = client.post(TOKEN_URL,data={
        'grant_type':'client_credentials','client_id':config['FEISHU_APP_ID'],
        'client_secret':config['FEISHU_APP_SECRET'],
    },headers={'Content-Type':'application/x-www-form-urlencoded'})
    value = _response_json(response,'飞书认证')
    token = value.get('access_token')
    if not isinstance(token,str) or not token:
        raise service.DomainError('飞书认证响应缺少访问凭证',502)
    return token


def _record_fields(row, payload, daily=False):
    common = {
        '镜仓事件ID':row['id'],'制作任务ID':row['production_id'],'产品ID':row['product_id'],
        '框架名称':str(payload.get('framework_name','')),'发生时间':row['created'],
    }
    if daily:
        return common | {'日期':row['created'][:10],'工作节点':row['event_type'],'状态':'已完成'}
    feedback = get_feedback(row['production_id'],row['product_id']) or {}
    return common | {
        '里程碑':row['event_type'],'版本':row['revision'],'阶段':str(payload.get('stage','')),
        '分段数':int(payload.get('segment_count',0) or 0),'负责人':feedback.get('owner',''),
        '截止日期':feedback.get('due_date',''),'审核状态':feedback.get('review_status',''),
        '管理备注':feedback.get('management_note',''),
    }


def _create_record(client, token, config, table, row, payload, suffix):
    url = f'{OPEN_API}/apps/{config["FEISHU_BITABLE_APP_TOKEN"]}/tables/{table}/records'
    response = client.post(url,params={'client_token':_client_token(row['id'],suffix)},
        headers={'Authorization':f'Bearer {token}','Content-Type':'application/json; charset=utf-8'},
        json={'fields':_record_fields(row,payload,daily=suffix=='daily')})
    value = _response_json(response,'飞书多维表格写入')
    record = (value.get('data') or {}).get('record') or {}
    identifier = record.get('record_id')
    if not isinstance(identifier,str) or not identifier:
        raise service.DomainError('飞书多维表格响应缺少记录编号',502)
    return identifier


def sync_event(event_id, client=None):
    """Project one pending outbox event to the two configured Feishu tables."""
    rows = db.rows('SELECT * FROM feishu_outbox WHERE id=?',(event_id,))
    if not rows:
        raise service.DomainError('同步记录不存在',404)
    row = rows[0]
    if row['status']=='synced':
        return _public(row) | {'configured':True}
    config = configuration()
    if not config['configured']:
        return _public(row) | {'configured':False,'missing':config['missing']}
    with db.transaction() as connection:
        connection.execute("UPDATE feishu_outbox SET status='syncing',attempts=attempts+1,updated=? WHERE id=?",
                           (db.now(),event_id))
    row = db.rows('SELECT * FROM feishu_outbox WHERE id=?',(event_id,))[0]
    if config.get('mode')=='verified_bridge':
        try:
            return _sync_verified_bridge(row,config)
        except service.DomainError as error:
            with db.transaction() as connection:
                connection.execute("UPDATE feishu_outbox SET status='failed',last_error=?,updated=? WHERE id=?",
                                   (str(error)[:500],db.now(),event_id))
            return _public(db.rows('SELECT * FROM feishu_outbox WHERE id=?',(event_id,))[0]) | {
                'configured':True,'mode':'verified_bridge'}
    owned = client is None
    client = client or httpx.Client(timeout=httpx.Timeout(15,connect=8))
    try:
        row = db.rows('SELECT * FROM feishu_outbox WHERE id=?',(event_id,))[0]
        payload = json.loads(row['payload'])
        token = _tenant_token(client,config)
        framework_id = _create_record(client,token,config,config['FEISHU_FRAMEWORK_TABLE_ID'],row,payload,'framework')
        _create_record(client,token,config,config['FEISHU_DAILY_TABLE_ID'],row,payload,'daily')
        with db.transaction() as connection:
            connection.execute("UPDATE feishu_outbox SET status='synced',last_error='',remote_record_id=?,updated=? WHERE id=?",
                               (framework_id,db.now(),event_id))
    except Exception as error:
        if isinstance(error,service.DomainError):message=str(error)
        elif isinstance(error,httpx.TimeoutException):message='飞书接口请求超时'
        elif isinstance(error,httpx.HTTPError):message='飞书接口连接失败'
        else:message='飞书同步发生本地错误'
        with db.transaction() as connection:
            connection.execute("UPDATE feishu_outbox SET status='failed',last_error=?,updated=? WHERE id=?",
                               (message[:500],db.now(),event_id))
    finally:
        if owned:client.close()
    return _public(db.rows('SELECT * FROM feishu_outbox WHERE id=?',(event_id,))[0]) | {'configured':True}


def sync_pending(limit=20, client=None):
    limit=max(1,min(int(limit),100))
    rows=db.rows("SELECT id FROM feishu_outbox WHERE status IN ('pending','failed') ORDER BY created,id LIMIT ?",(limit,))
    return {'items':[sync_event(row['id'],client) for row in rows]}


def pull_feedback(production_id, product_id, actor, client=None):
    """Read only the four approved management columns from the latest projection."""
    from . import production
    production.read(production_id,product_id)
    config=configuration()
    if not config['configured']:
        raise service.DomainError('飞书回流尚未配置完整',409)
    rows=db.rows('''SELECT remote_record_id FROM feishu_outbox
      WHERE production_id=? AND product_id=? AND status='synced' AND remote_record_id!=''
      ORDER BY created DESC,id DESC LIMIT 1''',(production_id,product_id))
    if not rows:
        raise service.DomainError('当前框架尚无已同步的飞书记录',409)
    if config.get('mode')=='verified_bridge':
        value=_run_verified_bridge(config,production_id=production_id,product_id=product_id)
        feedback={key:value.get(key,'') for key in FEEDBACK_FIELDS}
        return save_feedback(production_id,product_id,feedback,actor)
    owned=client is None;client=client or httpx.Client(timeout=httpx.Timeout(15,connect=8))
    try:
        token=_tenant_token(client,config)
        url=(f'{OPEN_API}/apps/{config["FEISHU_BITABLE_APP_TOKEN"]}/tables/'
             f'{config["FEISHU_FRAMEWORK_TABLE_ID"]}/records/{rows[0]["remote_record_id"]}')
        response=client.get(url,headers={'Authorization':f'Bearer {token}'})
        value=_response_json(response,'飞书管理字段读取')
        fields=((value.get('data') or {}).get('record') or {}).get('fields') or {}
        feedback={
            'owner':fields.get('负责人',''),'due_date':fields.get('截止日期',''),
            'review_status':fields.get('审核状态',''),'management_note':fields.get('管理备注',''),
        }
        if any(not isinstance(item,str) for item in feedback.values()):
            raise service.DomainError('飞书管理字段类型与约定不一致',409)
        return save_feedback(production_id,product_id,feedback,actor)
    finally:
        if owned:client.close()


def _sync_worker():
    if not _SYNC_LOCK.acquire(blocking=False):return
    try:
        # This projection is optional and runs after the local transaction has
        # already succeeded.  Tests and maintenance can replace the active
        # SQLite database while a daemon is winding down; contain that race so
        # it never escapes the background thread or affects local production.
        try:sync_pending()
        except Exception:return
    finally:_SYNC_LOCK.release()


def kick():
    """Start one best-effort background drain when Feishu is configured."""
    if not configuration()['configured']:return False
    try:
        pending=db.rows("SELECT 1 FROM feishu_outbox WHERE status IN ('pending','failed') LIMIT 1")
    except Exception:
        return False
    if not pending:return False
    threading.Thread(target=_sync_worker,daemon=True,name='feishu-backflow').start()
    return True
