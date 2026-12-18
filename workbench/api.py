import json
import ipaddress
import base64
import binascii
import os
import re
import secrets
import sqlite3
import time
import uuid
from contextlib import asynccontextmanager
from typing import Annotated, Literal
from urllib.parse import urlsplit, quote

from fastapi import Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import db
from . import jobs, publishing, review as reviews, service
from . import frameworks, framework_links, product_browser, framework_editor, framework_intake, copy_workflow
from . import intake_preview, framework_path, alignment_review, native_framework_export, candidate_audio, candidate_batch, candidate_adoption
from . import capcut_local_import, material_evaluation, material_visual, material_usage
from . import copy_export, production, minimax_audio, material_plan, batch_plans, visual_match, material_quality, batch_render, audio_import, audio_timeline, audio_fit
from . import voiced_batches, voiced_render, master_workspace, master_audio, master_structure, master_picture, master_render, master_reference_variant
from . import finishing, finishing_packaging, finishing_audio, packaging_render, master_audio_apply, master_alignment
from . import feishu_backflow
from .security import digest, hash_password, verify_password
from .settings import ROOT, settings


@asynccontextmanager
async def lifespan(app):
    config = settings()
    if config.get('local_no_auth') and config.get('trusted_lan_no_auth'):
        raise RuntimeError('本机免登录与受信任局域网免登录不能同时启用')
    if config.get('local_no_auth') and config.get('host') != '127.0.0.1':
        raise RuntimeError('免登录模式只允许本机127.0.0.1监听')
    if config.get('trusted_lan_no_auth') and config.get('host') not in {'0.0.0.0', '::'}:
        raise RuntimeError('受信任局域网免登录必须使用网络监听地址')
    if config.get('trusted_lan_no_auth') and '*' in config.get('allowed_hosts', []):
        raise RuntimeError('受信任局域网免登录禁止通配主机名')
    db.init()
    candidate_adoption.recover()
    candidate_batch.recover()
    master_audio_apply.recover()
    master_alignment.recover()
    framework_intake.recover()
    copy_workflow.recover()
    production.recover()
    audio_import.recover()
    visual_match.recover()
    material_quality.recover()
    material_visual.recover()
    batch_render.recover()
    voiced_render.recover()
    master_render.recover()
    feishu_backflow.kick()
    service.atomic_json(settings()['data']/'server-status.json',{'pid':os.getpid(),'started':db.now()})
    yield


app = FastAPI(title='素材库工作台',version='1.0.0',lifespan=lifespan,docs_url=None,redoc_url=None,openapi_url=None)
app.add_middleware(TrustedHostMiddleware,allowed_hosts=settings()['allowed_hosts'])


@app.exception_handler(service.DomainError)
async def domain_error(request,error):
    return JSONResponse({'detail':str(error)},status_code=error.status)


@app.exception_handler(RequestValidationError)
async def validation_error(request,error):
    messages = [str(item['loc'][-1])+': '+item['msg'] for item in error.errors()]
    return JSONResponse({'detail':'输入不符合要求：'+'; '.join(messages)},status_code=422)


@app.middleware('http')
async def boundary(request,call_next):
    if settings().get('local_no_auth') and (
        not request.client or request.client.host not in {'127.0.0.1','::1'}
        or any(header in request.headers for header in ('forwarded','x-forwarded-for','x-forwarded-host'))
    ):
        return JSONResponse({'detail':'免登录模式仅限本机直接访问，不允许网络转发'},status_code=403)
    if settings().get('trusted_lan_no_auth') and (
        not _trusted_lan_client(request)
        or any(header in request.headers for header in ('forwarded','x-forwarded-for','x-forwarded-host'))
    ):
        return JSONResponse({'detail':'免登录入口仅限受信任局域网直接访问，不允许公网或网络转发'},status_code=403)
    if request.method not in {'GET','HEAD','OPTIONS'}:
        origin = request.headers.get('origin')
        if request.headers.get('x-workbench') != '1' or (origin and urlsplit(origin).netloc != request.headers.get('host')):
            return JSONResponse({'detail':'请求来源校验失败'},status_code=403)
        if len(await request.body()) > 1024*1024:
            return JSONResponse({'detail':'请求体过大'},status_code=413)
    response = await call_next(request)
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['X-Frame-Options'] = 'DENY'
    response.headers['Referrer-Policy'] = 'same-origin'
    response.headers['Cache-Control'] = 'no-store'
    response.headers['Content-Security-Policy'] = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; media-src 'self' blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'"
    return response


_TRUSTED_LAN_NETWORKS = tuple(
    ipaddress.ip_network(value) for value in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')
)
_DEVICE_COOKIE = 'workbench_device'
_DEVICE_COOKIE_MAX_AGE = 2 * 365 * 24 * 3600


def _trusted_lan_client(request):
    if not request.client:
        return False
    try:
        address = ipaddress.ip_address(request.client.host.split('%', 1)[0])
    except ValueError:
        return False
    return address.is_loopback or any(address in network for network in _TRUSTED_LAN_NETWORKS)


def _trusted_device_user(request):
    token = request.cookies.get(_DEVICE_COOKIE, '')
    if not token:
        return None
    records = db.rows('''SELECT u.id,u.name,u.role FROM device_bindings d JOIN users u ON u.id=d.user_id
        WHERE d.token=? AND u.active=1''', (digest(token),))
    if not records:
        return None
    return {**records[0], 'local_no_auth': True, 'device_bound': True}


def _require_trusted_device_mode(request):
    if not settings().get('trusted_lan_no_auth') or not _trusted_lan_client(request):
        raise service.DomainError('设备绑定入口不可用', 404)


def current_user(request:Request):
    bearer = request.headers.get('authorization','')
    if bearer.startswith('Bearer ') and db.rows('SELECT name FROM api_tokens WHERE token=?',(digest(bearer[7:]),)):
        return {'id':'api','name':'下游项目','role':'consumer'}
    if bearer:
        raise service.DomainError('访问凭证无效',401)
    if settings().get('local_no_auth'):
        if not request.client or request.client.host not in {'127.0.0.1','::1'}:
            raise service.DomainError('免登录模式仅限本机',403)
        return {'id':'local-operator','name':'本机工作空间','role':'admin','local_no_auth':True}
    if settings().get('trusted_lan_no_auth'):
        if not _trusted_lan_client(request):
            raise service.DomainError('免登录入口仅限受信任局域网',403)
        user = _trusted_device_user(request)
        if not user:
            raise service.DomainError('这台电脑尚未绑定员工身份',401)
        return user
    token = request.cookies.get('workbench_session','')
    records = db.rows('''SELECT u.id,u.name,u.role FROM sessions s JOIN users u ON u.id=s.user_id
        WHERE s.token=? AND s.expires>? AND u.active=1''',(digest(token),time.time()))
    if not records:
        raise service.DomainError('请先登录',401)
    return records[0]


def admin(user=Depends(current_user)):
    if user['role'] != 'admin':
        raise service.DomainError('需要管理员权限',403)
    return user


def reviewer(user=Depends(current_user)):
    if user['role'] not in {'admin','reviewer'}:
        raise service.DomainError('需要审核权限',403)
    return user


class Credentials(BaseModel):
    name:str = Field(min_length=1,max_length=80)
    password:str = Field(min_length=12,max_length=128)


class DeviceBindingInput(BaseModel):
    user_id:str = Field(min_length=1,max_length=160,pattern=r'^[A-Za-z0-9_-]+$')


@app.get('/api/bootstrap')
def bootstrap(request:Request):
    config = settings()
    trusted_device = bool(config.get('trusted_lan_no_auth'))
    local = bool(config.get('local_no_auth') or trusted_device)
    result = {
        'setup_required':not local and not bool(db.rows('SELECT id FROM users LIMIT 1')),
        'local_no_auth':local,
    }
    if trusted_device:
        result.update(
            device_binding_required=_trusted_device_user(request) is None,
            access_mode='trusted_lan_device',
        )
    return result


@app.get('/api/device-binding/users')
def device_binding_users(request:Request):
    _require_trusted_device_mode(request)
    return db.rows('SELECT id,name,role FROM users WHERE active=1 ORDER BY name,id')


@app.post('/api/device-binding')
def bind_device(body:DeviceBindingInput,request:Request):
    _require_trusted_device_mode(request)
    if _trusted_device_user(request):
        raise service.DomainError('这台电脑已经绑定员工身份',409)
    users = db.rows('SELECT id,name,role FROM users WHERE id=? AND active=1',(body.user_id,))
    if not users:
        raise service.DomainError('员工不存在或已停用',404)
    token = secrets.token_urlsafe(32)
    with db.transaction() as connection:
        connection.execute(
            'INSERT INTO device_bindings(token,user_id,created) VALUES(?,?,?)',
            (digest(token),users[0]['id'],db.now()),
        )
        db.audit(connection,users[0]['id'],'device_bind',users[0]['id'],{})
    response = JSONResponse({'ok':True,'user':users[0]})
    response.set_cookie(
        _DEVICE_COOKIE,token,httponly=True,samesite='lax',secure=settings()['secure_cookie'],
        max_age=_DEVICE_COOKIE_MAX_AGE,
    )
    return response


@app.post('/api/setup')
def setup(body:Credentials,request:Request):
    if not body.name.strip():
        raise service.DomainError('账号不能为空')
    if request.client.host not in {'127.0.0.1','::1','testclient'}:
        raise service.DomainError('首次管理员只能在服务器本机创建',403)
    with db.transaction() as connection:
        if connection.execute('SELECT 1 FROM users LIMIT 1').fetchone():
            raise service.DomainError('管理员已初始化',409)
        identifier = uuid.uuid4().hex
        connection.execute('INSERT INTO users(id,name,password,role) VALUES(?,?,?,?)',
                           (identifier,body.name.strip(),hash_password(body.password),'admin'))
        db.audit(connection,identifier,'setup',identifier,{})
    return {'ok':True}


login_attempts = {}


@app.post('/api/login')
def login(body:Credentials,request:Request):
    identity = request.client.host
    attempts = [stamp for stamp in login_attempts.get(identity,[]) if stamp > time.time()-300]
    if len(attempts) >= 15:
        raise service.DomainError('登录尝试过多，请5分钟后重试',429)
    login_attempts[identity] = attempts+[time.time()]
    records = db.rows('SELECT * FROM users WHERE name=? AND active=1',(body.name.strip(),))
    if not records or not verify_password(body.password,records[0]['password']):
        raise service.DomainError('账号或密码错误',401)
    token = secrets.token_urlsafe(32)
    with db.transaction() as connection:
        connection.execute('DELETE FROM sessions WHERE expires<?',(time.time(),))
        connection.execute('INSERT INTO sessions VALUES(?,?,?)',(digest(token),records[0]['id'],time.time()+12*3600))
    login_attempts.pop(identity,None)
    response = JSONResponse({'ok':True})
    response.set_cookie('workbench_session',token,httponly=True,samesite='strict',secure=settings()['secure_cookie'],max_age=12*3600)
    return response


@app.post('/api/logout')
def logout(request:Request,user=Depends(current_user)):
    with db.transaction() as connection:
        connection.execute('DELETE FROM sessions WHERE token=?',(digest(request.cookies.get('workbench_session','')),))
    response = JSONResponse({'ok':True})
    response.delete_cookie('workbench_session')
    return response


@app.get('/api/me')
def me(user=Depends(current_user)):
    return user


@app.get('/api/products')
def products(user=Depends(current_user)):
    if user['role'] == 'consumer':
        raise service.DomainError('下游凭证仅能调用/v1接口',403)
    result = db.rows('SELECT * FROM products ORDER BY created')
    for row in result:
        row['config'] = json.loads(row['config'])
        counts = db.rows("SELECT status,count(*) AS count FROM assets WHERE product_id=? AND quality<>'archived' GROUP BY status",(row['id'],))
        row['counts'] = {record['status']:record['count'] for record in counts}
        row['published'] = len(publishing.published_assets(row['id'])[1])
    return result


@app.get('/api/template')
def template(user=Depends(admin)):
    return service.template()


@app.get('/api/integrations/frameworks')
def framework_catalog(source_product_id:str=Query(pattern=r'^[A-Za-z0-9_-]{1,160}$'),
                      offset:int=Query(default=0,ge=0,le=10000),limit:int=Query(default=20,ge=1,le=20),user=Depends(reviewer)):
    return frameworks.catalog(source_product_id,offset,limit)


@app.post('/api/integrations/frameworks/preview')
def framework_preview(body:frameworks.PreviewInput,user=Depends(reviewer)):
    return frameworks.preview(body)


@app.get('/api/integrations/framework-mapping')
def framework_mapping(source_product_id:str=Query(pattern=r'^[A-Za-z0-9_-]{1,160}$'),user=Depends(reviewer)):
    return framework_links.mapping_for(source_product_id)


@app.get('/api/integrations/framework-links')
def saved_frameworks(material_product_id:str=Query(pattern=r'^[A-Za-z0-9_-]{1,160}$'),
                     offset:int=Query(default=0,ge=0),limit:int=Query(default=20,ge=1,le=20),user=Depends(reviewer)):
    return framework_links.list_links(material_product_id,offset,limit)


@app.post('/api/integrations/product-material')
def save_product_material(body:framework_links.ProductMappingInput,user=Depends(reviewer)):
    return framework_links.save_product_mapping(body,user['id'])


class MaterialEvaluationReview(BaseModel):
    run_id:str=Field(min_length=1,max_length=160)
    sample_id:str=Field(min_length=1,max_length=160)
    revision:int=Field(ge=0)
    decision:str=Field(pattern=r'^(usable|unusable|uncertain)$')
    category:str=Field(min_length=1,max_length=160)
    note:str=Field(default='',max_length=1000)


@app.get('/api/products/{product_id}/evaluation')
def get_material_evaluation(product_id:str,user=Depends(reviewer)):
    return material_evaluation.get(product_id)


@app.post('/api/products/{product_id}/evaluation/review')
def review_material_evaluation(product_id:str,body:MaterialEvaluationReview,user=Depends(reviewer)):
    return material_evaluation.review(product_id,body,user['id'])


class MaterialEvaluationBatch(BaseModel):
    run_id:str=Field(min_length=1,max_length=160)
    revision:int=Field(ge=0)
    sample_ids:list[str]=Field(default_factory=list,max_length=200)
    action:str=Field(default='approve',pattern=r'^(approve|delete|restore)$')


@app.post('/api/products/{product_id}/evaluation/batch')
def batch_material_evaluation(product_id:str,body:MaterialEvaluationBatch,user=Depends(reviewer)):
    return material_evaluation.batch(product_id,body,user['id'])


@app.post('/api/products/{product_id}/evaluation/calibrate')
def calibrate_material_evaluation(product_id:str,body:MaterialEvaluationBatch,user=Depends(reviewer)):
    from . import material_admission
    return material_admission.calibrate(product_id,body,user['id'])


@app.get('/api/products/{product_id}/evaluation/context/{sample_id}')
def material_source_context(product_id:str,sample_id:str,run_id:str,user=Depends(reviewer)):
    from . import material_context
    return material_context.describe(product_id,sample_id,run_id)


@app.get('/api/products/{product_id}/evaluation/context/{sample_id}/video')
def material_source_context_video(product_id:str,sample_id:str,run_id:str,source_sha256:str,user=Depends(reviewer)):
    from . import material_context
    return FileResponse(material_context.media(product_id,sample_id,run_id,source_sha256),headers={'Cache-Control':'no-store'})


@app.get('/api/products/{product_id}/evaluation/visual')
def get_material_visual(product_id:str,user=Depends(reviewer)):
    return material_visual.status(product_id)


@app.post('/api/products/{product_id}/evaluation/visual')
def start_material_visual(product_id:str,body:MaterialEvaluationBatch,user=Depends(reviewer)):
    return material_visual.start(product_id,body,user['id'])


@app.get('/api/products/{product_id}/evaluation/visual/{run_id}/{name}')
def material_visual_frame(product_id:str,run_id:str,name:str,user=Depends(reviewer)):
    return FileResponse(material_visual.frame(product_id,run_id,name),media_type='image/jpeg')


@app.post('/api/products/{product_id}/evaluation/admit')
def admit_material_evaluation(product_id:str,body:MaterialEvaluationBatch,user=Depends(reviewer)):
    from . import material_admission
    return material_admission.admit(product_id,body,user['id'])


@app.get('/api/products/{product_id}/evaluation/media/{sample_id}')
def material_evaluation_media(product_id:str,sample_id:str,kind:str='video',user=Depends(reviewer)):
    path=material_evaluation.media(product_id,sample_id,kind)
    return FileResponse(path,media_type='video/mp4' if kind=='video' else 'image/jpeg')


@app.post('/api/integrations/framework-links')
def save_framework(body:framework_links.SaveInput,user=Depends(reviewer)):
    return framework_links.save(body,user['id'])


@app.get('/api/integrations/framework-links/{identifier}')
def saved_framework(identifier:str,user=Depends(reviewer)):
    return framework_links.get_link(identifier)


@app.post('/api/integrations/framework-links/{identifier}/check')
def check_saved_framework(identifier:str,user=Depends(reviewer)):
    return framework_links.recheck(identifier)


@app.get('/api/browser/products')
def browse_products(offset:int=Query(default=0,ge=0,le=10000),limit:int=Query(default=100,ge=1,le=100),user=Depends(reviewer)):
    return product_browser.catalog(offset,limit)


@app.get('/api/browser/editor')
def get_framework_editor(product_id:str=Query(pattern=r'^[A-Za-z0-9_-]{1,160}$'),framework_id:str=Query(pattern=r'^[A-Za-z0-9_-]{1,160}$'),user=Depends(reviewer)):
    return framework_editor.exchange('',{'product_id':product_id,'framework_id':framework_id})


@app.post('/api/browser/editor')
def save_framework_editor(body:framework_editor.Document,user=Depends(reviewer)):
    return production.submit(body.model_dump(),user['id'])


@app.get('/api/browser/editor/jobs/{request_id}')
def framework_editor_job(request_id:str,product_id:str=Query(pattern=r'^[A-Za-z0-9_-]{1,160}$'),user=Depends(reviewer)):
    if not re.fullmatch(r'[a-f0-9-]{36}',request_id):raise service.DomainError('保存请求标识无效',422)
    result=framework_editor.exchange('/jobs/'+request_id,{'product_id':product_id})
    production.observe(request_id,product_id,result)
    return result


@app.get('/api/browser/material-products')
def browse_local_products(user=Depends(reviewer)):
    return product_browser.unlinked_materials()


@app.get('/api/browser/products/{source_id}')
def browse_product(source_id:str,user=Depends(reviewer)):
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,160}',source_id):raise service.DomainError('产品标识无效',422)
    return product_browser.detail(source_id)


@app.get('/api/browser/products/{source_id}/image')
def browse_product_image(source_id:str,user=Depends(reviewer)):
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,160}',source_id):raise service.DomainError('产品标识无效',422)
    content,mime=product_browser.image(source_id)
    return Response(content,media_type=mime)


@app.get('/api/browser/framework')
def browse_framework(source_product_id:str=Query(pattern=r'^[A-Za-z0-9_-]{1,160}$'),framework_id:str=Query(pattern=r'^[A-Za-z0-9_-]{1,160}$'),
                     revision:str=Query(pattern=r'^[a-f0-9]{64}$'),user=Depends(reviewer)):
    return product_browser.framework(source_product_id,framework_id,revision)


class ProductInput(BaseModel):
    name:str
    config:dict
    revision:int = 1


@app.post('/api/products')
def create_product(body:ProductInput,user=Depends(admin)):
    return {'id':service.create_product(body.name,body.config,user['id'])}


@app.put('/api/products/{product_id}')
def update_product(product_id:str,body:ProductInput,user=Depends(admin)):
    name = body.name.strip()
    if not name or len(name) > 80:
        raise service.DomainError('产品名需1–80字')
    config = service.validate_config(body.config)
    with db.transaction() as connection:
        current = connection.execute('SELECT * FROM products WHERE id=?',(product_id,)).fetchone()
        if not current or current['revision'] != body.revision:
            raise service.DomainError('产品版本冲突，请刷新',409)
        if connection.execute("SELECT 1 FROM jobs WHERE product_id=? AND status IN ('queued','running')",(product_id,)).fetchone():
            raise service.DomainError('该产品有在途任务，完成或取消后再修改规则',409)
        if connection.execute('SELECT 1 FROM products WHERE name=? AND id<>?',(name,product_id)).fetchone():
            raise service.DomainError('产品名称已存在',409)
        config['product'] = name
        old_categories = {entry['name'] for entry in json.loads(current['config'])['categories']}
        if not old_categories.issubset({entry['name'] for entry in config['categories']}):
            if connection.execute('SELECT 1 FROM assets WHERE product_id=?',(product_id,)).fetchone() or connection.execute('SELECT 1 FROM builds WHERE product_id=?',(product_id,)).fetchone():
                raise service.DomainError('已有镜头/发布版本，不能删除或改名类别；可增加或调整描述')
        connection.execute('UPDATE products SET name=?,config=?,revision=revision+1 WHERE id=?',(name,service.json_text(config),product_id))
        db.audit(connection,user['id'],'update_rules',product_id,{'revision':body.revision+1,'previous_name':current['name'],'name':name})
    return {'ok':True}


class ScanInput(BaseModel):
    path:str = Field(min_length=1,max_length=1000)
    recursive:bool = False


@app.post('/api/scan')
def scan(body:ScanInput,user=Depends(admin)):
    files = service.scan_directory(body.path,body.recursive)
    return {'count':len(files),'bytes':sum(item['bytes'] for item in files),'files':files}


class ProcessInput(ScanInput):
    product_id:str


@app.post('/api/jobs')
def create_job(body:ProcessInput,user=Depends(admin)):
    files = service.scan_directory(body.path,body.recursive)
    if not files:
        raise service.DomainError('目录没有支持的视频')
    config = service.product(body.product_id)['config']
    return {'id':jobs.enqueue(body.product_id,'process',{'files':files,'config':config},user['id'])}


@app.get('/api/jobs')
def list_jobs(user=Depends(reviewer)):
    return db.rows('''SELECT j.id,j.product_id,p.name AS product,j.kind,j.status,j.stage,j.done,j.total,j.message,
        j.created,j.started,j.finished,j.heartbeat,j.attempt,j.cancel_requested FROM jobs j JOIN products p ON p.id=j.product_id
        ORDER BY j.created DESC,j.rowid DESC LIMIT 100''')


class RecoveryInput(BaseModel):
    source_ids:list[str] = Field(min_length=1,max_length=1000)
    parent_job_id:str | None = None


@app.post('/api/products/{product_id}/recover')
def recover_sources(product_id:str,body:RecoveryInput,user=Depends(admin)):
    current = service.product(product_id)
    source_ids = list(dict.fromkeys(body.source_ids))
    owned = {row['source_id'] for row in db.rows('SELECT source_id FROM product_sources WHERE product_id=?',(product_id,))}
    if not set(source_ids).issubset(owned):
        raise service.DomainError('恢复源必须属于当前产品',403)
    if body.parent_job_id:
        parents = db.rows("SELECT id FROM jobs WHERE id=? AND product_id=? AND kind='process' AND status IN ('failed','partial','cancelled','interrupted','completed')",(body.parent_job_id,product_id))
        if not parents:
            raise service.DomainError('恢复父任务不属于当前产品或尚未结束',409)
    payload = {'source_ids':source_ids,'config':current['config'],'config_revision':current['revision']}
    return {'id':jobs.enqueue(product_id,'process',payload,user['id'],body.parent_job_id)}


@app.get('/api/jobs/{job_id}/events')
def events(job_id:str,after:int=0,user=Depends(reviewer)):
    return db.rows('SELECT * FROM job_events WHERE job_id=? AND id>? ORDER BY id LIMIT 200',(job_id,after))


@app.post('/api/jobs/{job_id}/cancel')
def cancel(job_id:str,user=Depends(admin)):
    with db.transaction() as connection:
        row = connection.execute('SELECT status FROM jobs WHERE id=?',(job_id,)).fetchone()
        if not row or row['status'] not in {'queued','running'}:
            raise service.DomainError('任务已结束或不存在',409)
        connection.execute('UPDATE jobs SET cancel_requested=1 WHERE id=?',(job_id,))
        if row['status'] == 'queued':
            connection.execute('UPDATE jobs SET status=?,stage=?,finished=? WHERE id=?',('cancelled','cancelled',db.now(),job_id))
        db.audit(connection,user['id'],'cancel',job_id,{})
    return {'ok':True,'message':'当前阶段结束后停止'}


@app.post('/api/jobs/{job_id}/retry')
def retry(job_id:str,user=Depends(admin)):
    records = db.rows('SELECT * FROM jobs WHERE id=?',(job_id,))
    if not records or records[0]['status'] not in {'failed','partial','cancelled','interrupted'}:
        raise service.DomainError('只能重试失败、取消或中断的任务',409)
    job = records[0]
    payload = json.loads(job['payload'])
    if job['kind'] == 'process':
        current = service.product(job['product_id'])
        payload.update(config=current['config'],config_revision=current['revision'])
    return {'id':jobs.enqueue(job['product_id'],job['kind'],payload,user['id'],job_id)}


@app.get('/api/assets')
def assets(product_id:str,status:str='pending',category:str='',q:str='',offset:int=Query(0,ge=0),limit:int=Query(24,ge=1,le=100),user=Depends(current_user)):
    if user['role'] == 'consumer':
        raise service.DomainError('请使用/v1/assets',403)
    service.product(product_id)
    params = [product_id]
    filters = ['a.product_id=?', "a.quality='archived'" if status=='trash' else "a.quality<>'archived'"]
    if user['role'] == 'viewer' or status == 'published':
        _,published = publishing.published_assets(product_id)
        identifiers = {entry['id'] for entry in published}
        if not identifiers:
            return {'items':[],'total':0}
        filters.append('a.id IN ('+','.join('?' for _ in identifiers)+')')
        params.extend(identifiers)
    elif status not in {'all','trash'}:
        filters.append('a.status=?')
        params.append(status)
    if category:
        filters.append('a.category=?')
        params.append(category)
    if q:
        filters.append('(s.name LIKE ? OR a.category LIKE ? OR a.tags LIKE ? OR a.roles LIKE ?)')
        params.extend(['%'+q+'%']*4)
    where = ' AND '.join(filters)
    total = db.rows('SELECT count(*) AS total FROM assets a JOIN sources s ON s.id=a.source_id WHERE '+where,params)[0]['total']
    result = db.rows('SELECT a.*,s.name AS source_name FROM assets a JOIN sources s ON s.id=a.source_id WHERE '+where+' ORDER BY a.source_id,a.start LIMIT ? OFFSET ?',params+[limit,offset])
    for entry in result:
        for field in ['roles','tags']:
            entry[field] = json.loads(entry[field])
        entry['video_url'] = '/api/media/'+entry['id']
        entry['thumbnail_url'] = '/api/media/'+entry['id']+'/thumbnail'
        entry.pop('path')
        entry.pop('thumbnail')
    return {'items':result,'total':total}


def visible_asset(asset_id,user):
    records = db.rows('SELECT * FROM assets WHERE id=?',(asset_id,))
    if not records:
        raise service.DomainError('镜头不存在',404)
    asset = records[0]
    if user['role'] not in {'admin','reviewer'}:
        _,snapshots = publishing.published_assets(asset['product_id'])
        if asset_id not in {record['id'] for record in snapshots}:
            raise service.DomainError('素材尚未发布或已撤回',404)
    return asset


@app.get('/api/media/{asset_id}')
def video(asset_id:str,user=Depends(current_user)):
    asset = visible_asset(asset_id,user)
    path = service.data_path(asset['path'])
    if not path.is_file():
        raise service.DomainError('视频文件缺失',404)
    return FileResponse(path,media_type='video/mp4',filename=asset_id+'.mp4',content_disposition_type='inline')


@app.get('/api/media/{asset_id}/thumbnail')
def thumbnail(asset_id:str,user=Depends(current_user)):
    asset = visible_asset(asset_id,user)
    path = service.data_path(asset['thumbnail'])
    if not path.is_file():
        raise service.DomainError('预览图缺失',404)
    return FileResponse(path,media_type='image/jpeg')


class ReviewItem(BaseModel):
    id:str
    revision:int


class AssetArchiveInput(BaseModel):
    product_id:str
    items:list[ReviewItem] = Field(min_length=1,max_length=200)
    restore:bool = False


@app.post('/api/assets/archive')
def archive_assets(body:AssetArchiveInput,user=Depends(reviewer)):
    from . import material_admission
    return material_admission.archive(body.product_id,[v.model_dump() for v in body.items],body.restore,user['id'])


class ReviewInput(BaseModel):
    items:list[ReviewItem] = Field(min_length=1,max_length=200)
    category:str|None = None
    roles:list[str]|None = None
    tags:list[str]|None = None
    status:str


@app.post('/api/review')
def review(body:ReviewInput,user=Depends(reviewer)):
    reviews.review([item.model_dump() for item in body.items],body.category,body.roles,body.tags,body.status,user['id'])
    return {'ok':True}


@app.get('/api/assets/{asset_id}/history')
def history(asset_id:str,user=Depends(reviewer)):
    return db.rows('SELECT actor,after_json,created FROM review_events WHERE asset_id=? ORDER BY id DESC LIMIT 100',(asset_id,))


@app.post('/api/products/{product_id}/publish')
def publish(product_id:str,user=Depends(admin)):
    return {'id':jobs.enqueue(product_id,'publish',{},user['id'])}


@app.get('/api/products/{product_id}/builds')
def builds(product_id:str,user=Depends(admin)):
    return db.rows('SELECT * FROM builds WHERE product_id=? ORDER BY created DESC,rowid DESC',(product_id,))


@app.get('/api/v1/products')
def consumer_products(user=Depends(current_user)):
    return db.rows('SELECT id,name,active_build FROM products WHERE active_build IS NOT NULL')


@app.get('/api/v1/assets')
def consumer_assets(product_id:str,category:str='',role:str='',min_seconds:float=0,max_seconds:float=20,
                    build_id:str|None=None,offset:int=Query(0,ge=0),limit:int=Query(100,ge=1,le=100),user=Depends(current_user)):
    build,items = publishing.published_assets(product_id,build_id)
    result = [entry for entry in items if (not category or entry['category']==category) and (not role or role in entry['roles']) and min_seconds<=entry['actual_duration']<=max_seconds]
    for entry in result:
        entry['video_url'] = '/api/media/'+entry['id']
    return {'schema_version':1,'build_id':build,'total':len(result),'items':result[offset:offset+limit],
            'next_offset':offset+limit if offset+limit<len(result) else None}


class UserInput(Credentials):
    role:str


@app.get('/api/users')
def users(user=Depends(admin)):
    return db.rows('SELECT id,name,role,active FROM users ORDER BY name')


@app.post('/api/users')
def add_user(body:UserInput,user=Depends(admin)):
    if body.role not in {'admin','reviewer','viewer'} or not body.name.strip():
        raise service.DomainError('账号或角色无效')
    identifier = uuid.uuid4().hex
    try:
        with db.transaction() as connection:
            connection.execute('INSERT INTO users(id,name,password,role) VALUES(?,?,?,?)',
                               (identifier,body.name.strip(),hash_password(body.password),body.role))
            db.audit(connection,user['id'],'create_user',identifier,{'role':body.role})
    except sqlite3.IntegrityError:
        raise service.DomainError('账号已存在',409)
    return {'id':identifier}


@app.post('/api/users/{user_id}/disable')
def disable_user(user_id:str,user=Depends(admin)):
    if user_id == user['id']:
        raise service.DomainError('不能停用自己')
    with db.transaction() as connection:
        connection.execute('UPDATE users SET active=0 WHERE id=?',(user_id,))
        connection.execute('DELETE FROM sessions WHERE user_id=?',(user_id,))
        db.audit(connection,user['id'],'disable_user',user_id,{})
    return {'ok':True}


class TokenInput(BaseModel):
    name:str = Field(min_length=1,max_length=80)


@app.get('/api/tokens')
def tokens(user=Depends(admin)):
    return db.rows('SELECT token AS id,name,created FROM api_tokens ORDER BY created DESC')


@app.post('/api/tokens')
def token(body:TokenInput,user=Depends(admin)):
    raw = secrets.token_urlsafe(32)
    with db.transaction() as connection:
        connection.execute('INSERT INTO api_tokens VALUES(?,?,?)',(digest(raw),body.name,db.now()))
        db.audit(connection,user['id'],'create_token',digest(raw),{'name':body.name})
    return {'token':raw,'message':'仅显示一次；只读已发布素材'}


@app.delete('/api/tokens/{token_id}')
def revoke_token(token_id:str,user=Depends(admin)):
    with db.transaction() as connection:
        connection.execute('DELETE FROM api_tokens WHERE token=?',(token_id,))
        db.audit(connection,user['id'],'revoke_token',token_id,{})
    return {'ok':True}


@app.get('/api/system')
def system(user=Depends(reviewer)):
    config = settings()
    worker_file = config['data']/'worker-status.json'
    worker = json.loads(worker_file.read_text(encoding='utf-8')) if worker_file.exists() else {}
    backup_file = config['data']/'backup-status.json'
    backup = json.loads(backup_file.read_text(encoding='utf-8')) if backup_file.exists() else {}
    provider_file = config['data']/'private'/'copy-provider-health.json'
    try: provider_raw = json.loads(provider_file.read_text(encoding='utf-8'))
    except (OSError,ValueError,TypeError): provider_raw = {}
    provider_health = {'version':1,'providers':{}}
    allowed_provider_fields = {'consecutiveFailures','openUntil','probeUntil','status','lastSuccessAt','lastFailureAt','lastCategory'}
    for name,value in provider_raw.get('providers',{}).items() if isinstance(provider_raw,dict) else []:
        if not isinstance(name,str) or not re.fullmatch(r'[a-z0-9_-]{1,40}',name) or not isinstance(value,dict):continue
        provider_health['providers'][name]={key:item for key,item in value.items()
            if key in allowed_provider_fields and isinstance(item,(str,int,float,bool))}
    return {'engine_exists':config['engine_python'].exists(),'worker_alive':time.time()-worker.get('heartbeat',0)<15,
        'paid_api_enabled':False,'auto_publish_enabled':False,'backup':backup,
        'copy_provider':provider_health,
        'source_roots':config['source_roots'],'data_path':str(config['data']),
        'capabilities':{'scene_detection':True,'visual_suggestions':True,'human_review':True,'structured_query':True,
                        'semantic_search':False,'full_asr_ocr':False,'auto_publish':False,'near_duplicate':False}}


@app.post('/api/backup')
def backup(user=Depends(admin)):
    result = publishing.backup()
    service.atomic_json(settings()['data']/'backup-status.json',{**result,'completed':db.now(),'error':None})
    return result


@app.get('/api/audit')
def audit(user=Depends(admin)):
    return db.rows('SELECT * FROM audit ORDER BY id DESC LIMIT 100')


class IntakeInput(BaseModel):
    product_id: str = Field(pattern=r'^[A-Za-z0-9_-]{1,160}$')
    kind: str = Field(pattern=r'^(local|upload|url)$')
    value: str = Field(default='',max_length=2000)
    name: str = Field(default='',max_length=300)
    size: int = Field(default=0,ge=0,le=500*1024*1024)


class IntakeEdit(BaseModel):
    revision: int = Field(ge=1)
    result: dict


class CopyAction(BaseModel):
    revision: int = Field(ge=0)
    mode: str = Field(pattern=r'^(prepare|translate|repair_translation|classify)$')
    line_ids: list[str] | None = Field(default=None, min_length=1, max_length=500)


class CopyEdit(BaseModel):
    revision: int = Field(ge=1)
    draft: dict


class CopyProductionInput(BaseModel):
    revision: int = Field(ge=1)


class CopyResolution(BaseModel):
    revision: int = Field(ge=1)
    line_id: str = Field(max_length=80)
    issue_id: str = Field(max_length=80)
    action: str = Field(pattern=r'^(apply|remember|acknowledge)$')


@app.get('/api/browser/intake/{identifier}/copy')
def copy_get(identifier:str,product_id:str,user=Depends(reviewer)):
    return copy_workflow.get(identifier,product_id)


@app.get('/api/browser/intake/{identifier}/copy/export')
def copy_download(identifier:str,product_id:str,revision:int=Query(ge=1),format:str='txt',language:str='all',user=Depends(reviewer)):
    content,filename=copy_export.render(identifier,product_id,revision,format,language)
    return Response(content,media_type='application/x-subrip' if format=='srt' else 'text/plain',
                    headers={'Content-Disposition':"attachment; filename*=UTF-8''"+quote(filename),'Cache-Control':'no-store'})


@app.post('/api/browser/intake/{identifier}/copy')
def copy_edit(identifier:str,product_id:str,body:CopyEdit,user=Depends(reviewer)):
    return copy_workflow.save(identifier,product_id,body.revision,body.draft)


@app.post('/api/browser/intake/{identifier}/copy/action')
def copy_action(identifier:str,product_id:str,body:CopyAction,user=Depends(reviewer)):
    return copy_workflow.begin(identifier,product_id,body.revision,body.mode,line_ids=body.line_ids)


@app.post('/api/browser/intake/{identifier}/copy/resolve')
def copy_resolve(identifier:str,product_id:str,body:CopyResolution,user=Depends(reviewer)):
    return copy_workflow.resolve(identifier,product_id,**body.model_dump())


@app.get('/api/browser/intake')
def intake_list(product_id:str,user=Depends(reviewer)):
    return {'items':framework_intake.listing(product_id)}


@app.post('/api/browser/intake')
def intake_create(body:IntakeInput,user=Depends(reviewer)):
    return framework_intake.create(**body.model_dump())


@app.get('/api/browser/intake/{identifier}')
def intake_read(identifier:str,product_id:str,user=Depends(reviewer)):
    return framework_intake.public(framework_intake.read(identifier,product_id))


@app.post('/api/browser/intake/{identifier}/chunk')
async def intake_chunk(identifier:str,product_id:str,offset:int,request:Request,user=Depends(reviewer)):
    return framework_intake.chunk(identifier,product_id,offset,await request.body())


@app.post('/api/browser/intake/{identifier}/finish')
def intake_finish(identifier:str,product_id:str,user=Depends(reviewer)):
    return framework_intake.finish(identifier,product_id)


@app.post('/api/browser/intake/{identifier}/retry')
def intake_retry(identifier:str,product_id:str,user=Depends(reviewer)):
    return framework_intake.retry(identifier,product_id)


@app.post('/api/browser/intake/{identifier}/edit')
def intake_edit(identifier:str,product_id:str,body:IntakeEdit,user=Depends(reviewer)):
    return framework_intake.edit(identifier,product_id,body.revision,body.result)


@app.get('/api/browser/intake/{identifier}/document')
def intake_document(identifier:str,product_id:str,user=Depends(reviewer)):
    return framework_intake.document(identifier,product_id)


@app.post('/api/browser/intake/{identifier}/production')
def intake_production(identifier:str,product_id:str,body:CopyProductionInput,user=Depends(reviewer)):
    state=framework_intake.read(identifier,product_id)
    current=copy_workflow.view(state)
    if current.get('revision')!=body.revision:raise service.DomainError('文案版本已变化，请刷新后重试',409)
    document=copy_workflow.production_document(state)
    production.submit(document,user['id'])
    return production.get(document['request_id'],product_id)

@app.get('/api/browser/intake/{identifier}/media')
def intake_media(identifier:str,product_id:str,user=Depends(reviewer)):
    path=intake_preview.media(identifier,product_id)
    return FileResponse(path,media_type='video/mp4',headers={'Cache-Control':'no-store'})


class MiniMaxKey(BaseModel):
    key: SecretStr | None = None
    provider: str | None = None

class ProductionStart(BaseModel):
    voices: dict[str,str]
    revision: int | None = None

class VoiceArrangement(ProductionStart):
    revision: int

class VoiceAudition(BaseModel):
    speaker: str
    voice: str

class VoiceAlias(BaseModel):
    identifier: str
    name: str

class ManagementFeedbackInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    owner: str = Field(default='',max_length=200)
    due_date: str = Field(default='',max_length=40)
    review_status: str = Field(default='',max_length=100)
    management_note: str = Field(default='',max_length=4000)

@app.post('/api/browser/minimax/alias')
def minimax_alias(body:VoiceAlias,user=Depends(reviewer)):
    return minimax_audio.alias(body.identifier,body.name)

@app.get('/api/browser/minimax/previews/{identifier}')
def minimax_preview_file(identifier:str,user=Depends(reviewer)):
    return FileResponse(minimax_audio.preview_file(identifier),media_type='audio/wav')

@app.post('/api/browser/production/{identifier}/voices')
def production_voices(identifier:str,product_id:str,body:VoiceArrangement,user=Depends(reviewer)):
    return production.save_voices(identifier,product_id,body.voices,body.revision)

@app.post('/api/browser/production/{identifier}/audition')
def production_audition(identifier:str,product_id:str,body:VoiceAudition,user=Depends(reviewer)):
    return production.audition(identifier,product_id,body.speaker,body.voice)

@app.get('/api/browser/minimax')
def minimax_status(user=Depends(reviewer)):
    return minimax_audio.connection()

@app.post('/api/browser/minimax')
def minimax_key(body:MiniMaxKey,user=Depends(admin)):
    return minimax_audio.save_connection(body.provider or minimax_audio.provider(),body.key.get_secret_value() if body.key else None)

@app.get('/api/browser/minimax/voices')
def minimax_voices(user=Depends(reviewer)):
    return minimax_audio.voices()

@app.get('/api/browser/production')
def production_list(product_id:str,user=Depends(reviewer)):
    return production.listing(product_id)

@app.get('/api/browser/production/{identifier}')
def production_get(identifier:str,product_id:str,user=Depends(reviewer)):
    return production.get(identifier,product_id)

@app.get('/api/browser/production/{identifier}/feishu-sync')
def production_feishu_sync(identifier:str,product_id:str,user=Depends(reviewer)):
    return feishu_backflow.status(identifier,product_id)

@app.post('/api/browser/production/{identifier}/feishu-sync/{event_id}/retry')
def production_feishu_retry(identifier:str,event_id:str,product_id:str,user=Depends(reviewer)):
    result=feishu_backflow.retry(event_id,identifier,product_id,user['id'])
    feishu_backflow.kick()
    return result

@app.get('/api/browser/production/{identifier}/management-feedback')
def production_management_feedback(identifier:str,product_id:str,user=Depends(reviewer)):
    production.read(identifier,product_id)
    return {'feedback':feishu_backflow.get_feedback(identifier,product_id)}

@app.put('/api/browser/production/{identifier}/management-feedback')
def production_management_feedback_save(identifier:str,product_id:str,body:ManagementFeedbackInput,user=Depends(reviewer)):
    return {'feedback':feishu_backflow.save_feedback(
        identifier,product_id,body.model_dump(),user['id'])}

@app.post('/api/browser/production/{identifier}/management-feedback/pull')
def production_management_feedback_pull(identifier:str,product_id:str,user=Depends(reviewer)):
    return {'feedback':feishu_backflow.pull_feedback(identifier,product_id,user['id'])}

@app.post('/api/browser/feishu-sync/flush')
def feishu_sync_flush(user=Depends(admin)):
    return feishu_backflow.sync_pending()

@app.get('/api/browser/production/{identifier}/path')
def framework_path_get(identifier:str,product_id:str,user=Depends(reviewer)):
    return framework_path.get(identifier,product_id)

@app.get('/api/browser/production/{identifier}/path/files/{artifact}')
def framework_path_file(identifier:str,artifact:str,product_id:str,user=Depends(reviewer)):
    path=framework_path.file(identifier,product_id,artifact)
    media_type={'.mp4':'video/mp4','.wav':'audio/wav','.zip':'application/zip',
                '.srt':'application/x-subrip','.md':'text/markdown'}.get(path.suffix.lower(),'application/octet-stream')
    return FileResponse(path,media_type=media_type,filename=path.name,
                        content_disposition_type='inline' if path.suffix.lower() in {'.mp4','.wav'} else 'attachment',
                        headers={'Cache-Control':'no-store'})

class MaterialRange(BaseModel):
    start:float = Field(ge=0,allow_inf_nan=False)
    end:float = Field(gt=0,allow_inf_nan=False)
    note:str = Field(default='',max_length=400)
    asset_sha256:str|None = Field(default=None,pattern=r'^[a-f0-9]{64}$')

class MaterialSlot(BaseModel):
    id:str = Field(pattern=r'^S[0-9]{3}$')
    category:str = Field(max_length=60)
    asset_ids:list[str] = Field(max_length=100)
    ranges:dict[str,MaterialRange]|None = None

class MaterialPlanInput(BaseModel):
    revision:int = Field(ge=0)
    framework_digest:str = Field(pattern=r'^[a-f0-9]{64}$')
    slots:list[MaterialSlot] = Field(min_length=1,max_length=200)

@app.get('/api/browser/production/{identifier}/materials')
def production_materials(identifier:str,product_id:str,user=Depends(reviewer)):
    return material_plan.get(identifier,product_id)

@app.put('/api/browser/production/{identifier}/materials')
def save_production_materials(identifier:str,product_id:str,body:MaterialPlanInput,user=Depends(reviewer)):
    return material_plan.save(identifier,product_id,body.model_dump(),user['id'])

@app.get('/api/browser/production/{identifier}/materials/proposal')
def propose_production_materials(identifier:str,product_id:str,user=Depends(reviewer)):
    return material_plan.propose(identifier,product_id)

class MaterialUsageObservation(BaseModel):
    model_config = {'extra': 'forbid'}
    purpose:str = Field(min_length=1,max_length=40)
    object:str = Field(min_length=1,max_length=100)
    action:str = Field(min_length=1,max_length=100)
    status:str = Field(pattern=r'^(observed|needs_review)$')
    evidence:str = Field(min_length=1,max_length=2000)

class MaterialUsageInput(BaseModel):
    model_config = {'extra': 'forbid'}
    target:str = Field(pattern=r'^(slot|asset)$')
    id:str = Field(min_length=1,max_length=100)
    context_digest:str = Field(pattern=r'^[a-f0-9]{64}$')
    expected_slot_signature:str|None = Field(pattern=r'^[a-f0-9]{64}$')
    expected_asset_signature:str|None = Field(pattern=r'^[a-f0-9]{64}$')
    material_revision:int = Field(ge=0)
    asset_revision:int|None = Field(default=None,ge=0)
    asset_sha256:str|None = Field(default=None,pattern=r'^[a-f0-9]{64}$')
    observation:MaterialUsageObservation

@app.get('/api/browser/production/{identifier}/materials/usage')
def get_material_usage(identifier:str,product_id:str,user=Depends(reviewer)):
    return material_usage.get(identifier,product_id)

@app.put('/api/browser/production/{identifier}/materials/usage')
def save_material_usage(identifier:str,product_id:str,body:MaterialUsageInput,user=Depends(reviewer)):
    return material_usage.save(identifier,product_id,body.model_dump(),user['id'])

@app.get('/api/browser/production/{identifier}/materials/export')
def export_production_materials(identifier:str,product_id:str,user=Depends(reviewer)):
    result=material_plan.get(identifier,product_id)
    result.pop('proposal_config',None)
    return Response(service.json_text(result).encode('utf-8'),media_type='application/json',
                    headers={'Content-Disposition':'attachment; filename="material-plan.json"'})

class MaterialObservation(BaseModel):
    slot_id:str = Field(pattern=r'^S[0-9]{3}$')
    note:str = Field(min_length=1,max_length=1000)

class MaterialObservationsInput(BaseModel):
    revision:int = Field(ge=0)
    notes:list[MaterialObservation] = Field(min_length=1,max_length=200)

@app.post('/api/browser/production/{identifier}/materials/observations')
def save_material_observations(identifier:str,product_id:str,body:MaterialObservationsInput,user=Depends(reviewer)):
    return material_plan.save_observations(identifier,product_id,body.revision,[n.model_dump() for n in body.notes],user['id'])

class BatchPlanInput(BaseModel):
    revision:int = Field(ge=0)
    count:int = Field(default=12,ge=1,le=100)
    seed:int = Field(default=1,ge=0,le=2147483647)
    minimum_clip_seconds:float = Field(default=0,ge=0,le=30,allow_inf_nan=False)
    minimum_difference:float = Field(default=.4,ge=.4,le=1,allow_inf_nan=False)
    max_source_share:float = Field(default=.4,ge=.1,le=1,allow_inf_nan=False)
    avoid_adjacent_source:bool = True

class VoicedBatchInput(BatchPlanInput):
    audio_signature:str = Field(pattern=r'^[a-f0-9]{64}$')
    master_signature:str|None = Field(default=None,pattern=r'^[a-f0-9]{64}$')
    picture_signature:str|None = Field(default=None,pattern=r'^[a-f0-9]{64}$')
    finishing_signature:str|None = Field(default=None,pattern=r'^[a-f0-9]{64}$')

class MasterSlotInput(BaseModel):
    id:str = Field(pattern=r'^S[0-9]{3}$')
    mode:str = Field(pattern=r'^(locked|replaceable|review)$')
    note:str = Field(default='',max_length=1000)

class MasterInput(BaseModel):
    revision:int = Field(ge=0,le=2147483647,strict=True)
    document_digest:str = Field(pattern=r'^[a-f0-9]{64}$')
    audio_signature:str = Field(pattern=r'^[a-f0-9]{64}$')
    slots:list[MasterSlotInput] = Field(min_length=1,max_length=200)

class ProductionReferenceInput(BaseModel):
    model_config = {'extra': 'forbid'}
    intake_id:str = Field(pattern=r'^[a-f0-9]{32}$')
    revision:int = Field(ge=0,le=2147483647,strict=True)

@app.get('/api/browser/production/{identifier}/master')
def production_master(identifier:str,product_id:str,user=Depends(reviewer)):
    return master_picture.enrich(identifier,product_id,master_alignment.enrich(identifier,product_id,master_structure.enrich(identifier,product_id,master_workspace.get(identifier,product_id))))

@app.put('/api/browser/production/{identifier}/master')
def save_production_master(identifier:str,product_id:str,body:MasterInput,user=Depends(reviewer)):
    return master_picture.enrich(identifier,product_id,master_alignment.enrich(identifier,product_id,master_structure.enrich(identifier,product_id,master_workspace.save(identifier,product_id,body.model_dump(),user['id']))))

@app.put('/api/browser/production/{identifier}/reference')
def bind_production_reference(identifier:str,product_id:str,body:ProductionReferenceInput,user=Depends(reviewer)):
    production.bind_reference(identifier,product_id,body.intake_id,body.revision,user['id'])
    return master_picture.enrich(identifier,product_id,master_alignment.enrich(identifier,product_id,master_structure.enrich(identifier,product_id,master_workspace.get(identifier,product_id))))

class MasterRenderInput(BaseModel):
    model_config = {'extra': 'forbid'}
    render_signature:str = Field(pattern=r'^[a-f0-9]{64}$')

@app.get('/api/browser/production/{identifier}/master/render')
def master_render_status(identifier:str,product_id:str,user=Depends(reviewer)):
    return master_render.get(identifier,product_id)

@app.post('/api/browser/production/{identifier}/master/render')
def start_master_render(identifier:str,product_id:str,body:MasterRenderInput,user=Depends(admin)):
    return master_render.start(identifier,product_id,body.render_signature)

@app.post('/api/browser/production/{identifier}/master/renders/{render_id}/cancel')
def cancel_master_render(identifier:str,product_id:str,render_id:str,user=Depends(admin)):
    return master_render.cancel(identifier,product_id,render_id)

@app.get('/api/browser/production/{identifier}/master/renders/{render_id}/files/{name}')
def master_render_artifact(identifier:str,product_id:str,render_id:str,name:str,user=Depends(reviewer)):
    path=master_render.artifact(identifier,product_id,render_id,name)
    media_type=next((mime for extension,mime in {'.mp4':'video/mp4','.wav':'audio/wav',
        '.srt':'application/x-subrip','.zip':'application/zip','.json':'application/json'}.items()
        if name.endswith(extension)),'application/octet-stream')
    return FileResponse(path,media_type=media_type,filename=name,
        content_disposition_type='inline' if name.endswith(('.mp4','.wav')) else 'attachment')

class MasterPictureClipInput(BaseModel):
    model_config = {'extra': 'forbid'}
    kind:str = Field(pattern=r'^(asset|reference)$')
    asset_id:str | None = Field(default=None,pattern=r'^[a-f0-9]{32}$')
    asset_sha256:str | None = Field(default=None,pattern=r'^[a-f0-9]{64}$')
    start:float = Field(ge=0,le=3600,allow_inf_nan=False)
    end:float = Field(gt=0,le=3600,allow_inf_nan=False)

class MasterPictureSlotInput(BaseModel):
    model_config = {'extra': 'forbid'}
    id:str = Field(pattern=r'^S[0-9]{3}$')
    note:str = Field(default='',max_length=1000)
    clips:list[MasterPictureClipInput] = Field(min_length=1,max_length=200)

class MasterGroupMediaInput(BaseModel):
    model_config = {'extra': 'forbid'}
    group_id:str = Field(pattern=r'^G001$')
    variant_id:str = Field(pattern=r'^[a-f0-9]{64}$')
    original_sha256:str = Field(pattern=r'^[a-f0-9]{64}$')
    variant_sha256:str = Field(pattern=r'^[a-f0-9]{64}$')
    source_start:float = Field(ge=0,le=600,allow_inf_nan=False)
    source_end:float = Field(gt=0,le=600,allow_inf_nan=False)

class MasterPictureInput(BaseModel):
    model_config = {'extra': 'forbid'}
    revision:int = Field(ge=0,le=2147483647,strict=True)
    document_digest:str = Field(pattern=r'^[a-f0-9]{64}$')
    audio_signature:str = Field(pattern=r'^[a-f0-9]{64}$')
    master_signature:str = Field(pattern=r'^[a-f0-9]{64}$')
    slots:list[MasterPictureSlotInput] = Field(max_length=200)
    group_media:list[MasterGroupMediaInput] | None = Field(default=None,max_length=1)

@app.get('/api/browser/production/{identifier}/master/pictures')
def production_master_pictures(identifier:str,product_id:str,user=Depends(reviewer)):
    return master_picture.get(identifier,product_id)

@app.put('/api/browser/production/{identifier}/master/pictures')
def save_production_master_pictures(identifier:str,product_id:str,body:MasterPictureInput,user=Depends(reviewer)):
    return master_picture.save(identifier,product_id,body.model_dump(exclude_none=True),user['id'])

class MasterVariantInput(BaseModel):
    model_config = {'extra': 'forbid'}
    source_id:str = Field(pattern=r'^[a-f0-9]{64}$')
    original_sha256:str = Field(pattern=r'^[a-f0-9]{64}$')

@app.post('/api/browser/production/{identifier}/master/reference-variants')
def register_master_reference_variant(identifier:str,product_id:str,body:MasterVariantInput,user=Depends(admin)):
    return master_reference_variant.register(identifier,product_id,body.model_dump(),user['id'])

@app.get('/api/browser/production/{identifier}/master/reference-variants/{variant_id}/media')
def master_reference_variant_media(identifier:str,product_id:str,variant_id:str,user=Depends(reviewer)):
    path,_ = master_reference_variant.resolve(identifier,product_id,variant_id)
    return FileResponse(path,media_type='video/mp4')

class MasterReferenceInput(BaseModel):
    model_config = {'extra': 'forbid'}
    intake_id:str = Field(pattern=r'^[a-f0-9]{32}$')
    sha256:str = Field(pattern=r'^[a-f0-9]{64}$')
    duration:float = Field(gt=0,le=3600,allow_inf_nan=False)

class MasterInsertionInput(BaseModel):
    model_config = {'extra': 'forbid'}
    id:str = Field(pattern=r'^I[0-9]{3}$')
    after_slot:str = Field(pattern=r'^S[0-9]{3}$')
    reference_start:float = Field(ge=0,le=3600,allow_inf_nan=False)
    reference_end:float = Field(gt=0,le=3600,allow_inf_nan=False)
    mode:str = Field(pattern=r'^locked$')
    audio_mode:str = Field(pattern=r'^silent$')
    reason:str = Field(default='',max_length=1000)

class MasterStructureInput(BaseModel):
    model_config = {'extra': 'forbid'}
    revision:int = Field(ge=0,le=2147483647,strict=True)
    document_digest:str = Field(pattern=r'^[a-f0-9]{64}$')
    audio_signature:str = Field(pattern=r'^[a-f0-9]{64}$')
    reference:MasterReferenceInput
    insertions:list[MasterInsertionInput] = Field(max_length=20)
    picture_groups:list[dict] | None = Field(default=None,max_length=20)

@app.put('/api/browser/production/{identifier}/master/structure')
def save_master_structure(identifier:str,product_id:str,body:MasterStructureInput,user=Depends(reviewer)):
    value=body.model_dump()
    if value['picture_groups'] is None:value.pop('picture_groups')
    return master_picture.enrich(identifier,product_id,master_alignment.enrich(identifier,product_id,master_structure.save(identifier,product_id,value,user['id'])))

class MasterAlignmentApplyInput(BaseModel):
    model_config = {'extra': 'forbid'}
    plan_id:str = Field(pattern=r'^[a-f0-9]{64}$')

class MasterAlignmentRestoreInput(BaseModel):
    model_config = {'extra': 'forbid'}
    operation_id:str = Field(pattern=r'^[a-f0-9]{32}$')

@app.get('/api/browser/production/{identifier}/master/alignment')
def master_alignment_status(identifier:str,product_id:str,user=Depends(reviewer)):
    return master_alignment.status(identifier,product_id)

class MasterAlignmentOptions(BaseModel):
    model_config = {'extra': 'forbid'}
    voice_speed:float | None = Field(default=None,ge=1,le=1.5,allow_inf_nan=False)
    picture_speed:float | None = Field(default=None,ge=.8,le=1,allow_inf_nan=False)
    audio_offset_seconds:float | None = Field(default=None,ge=-2,le=2,allow_inf_nan=False)
    candidate_ids:list[str] | None = Field(default=None,max_length=24)

class MasterAlignmentPlanInput(BaseModel):
    model_config = {'extra': 'forbid'}
    slot_id:str | None = Field(default=None,pattern=r'^S[0-9]{3}$')
    mode:str = Field(default='align',pattern=r'^(align|silence)$')
    options:MasterAlignmentOptions | None = None
    expected_plan_id:str | None = Field(default=None,pattern=r'^(?:[a-f0-9]{64})?$')

class MasterAlignmentReviewInput(BaseModel):
    model_config = {'extra': 'forbid'}
    plan_id:str = Field(pattern=r'^[a-f0-9]{64}$')
    slot_id:str = Field(pattern=r'^S[0-9]{3}$')
    action:str = Field(pattern=r'^(audition|confirm)$')

class MasterAlignmentHistoryInput(BaseModel):
    model_config = {'extra': 'forbid'}
    direction:str = Field(pattern=r'^(undo|redo)$')
    expected_plan_id:str | None = Field(default=None,pattern=r'^[a-f0-9]{64}$')

class MasterAlignmentBatchReviewInput(BaseModel):
    model_config = {'extra': 'forbid'}
    plan_id:str = Field(pattern=r'^[a-f0-9]{64}$')
    slot_ids:list[Annotated[str, Field(pattern=r'^S[0-9]{3}$')]] = Field(min_length=1,max_length=500)
    auditioned_slot_ids:list[Annotated[str, Field(pattern=r'^S[0-9]{3}$')]] = Field(default_factory=list,max_length=500)

@app.post('/api/browser/production/{identifier}/master/alignment/plan')
def master_alignment_plan(identifier:str,product_id:str,body:MasterAlignmentPlanInput | None=None,user=Depends(reviewer)):
    body=body or MasterAlignmentPlanInput()
    return master_alignment.plan(identifier,product_id,slot_id=body.slot_id,mode=body.mode,
        options=body.options.model_dump(exclude_none=True) if body.options else None,expected_plan_id=body.expected_plan_id)

@app.post('/api/browser/production/{identifier}/master/alignment/review')
def master_alignment_review(identifier:str,product_id:str,body:MasterAlignmentReviewInput,user=Depends(reviewer)):
    return master_alignment.review(identifier,product_id,body.plan_id,body.slot_id,body.action,user['id'])

@app.post('/api/browser/production/{identifier}/master/alignment/history')
def master_alignment_history(identifier:str,product_id:str,body:MasterAlignmentHistoryInput,user=Depends(reviewer)):
    return master_alignment.history(identifier,product_id,body.direction,user['id'],expected_plan_id=body.expected_plan_id)

@app.post('/api/browser/production/{identifier}/master/alignment/review-batch')
def master_alignment_review_batch(identifier:str,product_id:str,body:MasterAlignmentBatchReviewInput,user=Depends(reviewer)):
    return master_alignment.review_batch(identifier,product_id,body.plan_id,body.slot_ids,body.auditioned_slot_ids,user['id'])

@app.post('/api/browser/production/{identifier}/master/alignment/redo')
def master_alignment_redo(identifier:str,product_id:str,body:MasterAlignmentRestoreInput,user=Depends(reviewer)):
    return master_alignment.redo(identifier,product_id,body.operation_id,user['id'])

@app.get('/api/browser/production/{identifier}/master/alignment/plans/{plan_id}/preview.wav')
def master_alignment_preview(identifier:str,product_id:str,plan_id:str,user=Depends(reviewer)):
    return FileResponse(master_alignment.artifact(identifier,product_id,plan_id),media_type='audio/wav')

@app.post('/api/browser/production/{identifier}/master/alignment/apply')
def master_alignment_apply(identifier:str,product_id:str,body:MasterAlignmentApplyInput,user=Depends(reviewer)):
    result=master_alignment.apply(identifier,product_id,body.plan_id,user['id'])
    try:
        state=production.read(identifier,product_id)
    except service.DomainError:
        state={}
    feishu_backflow.safe_enqueue('master_ready',identifier,product_id,{
        'revision':body.plan_id,'framework_name':state.get('name',''),
        'stage':'master_ready','segment_count':len(state.get('document',{}).get('segments',[])),
    })
    return result

@app.post('/api/browser/production/{identifier}/master/alignment/restore')
def master_alignment_restore(identifier:str,product_id:str,body:MasterAlignmentRestoreInput,user=Depends(reviewer)):
    return master_alignment.restore(identifier,product_id,body.operation_id,user['id'])

@app.get('/api/browser/production/{identifier}/master/structure/{signature}/files/{name}')
def master_structure_artifact(identifier:str,product_id:str,signature:str,name:str,user=Depends(reviewer)):
    target=master_structure.artifact(identifier,product_id,signature,name)
    return FileResponse(target,media_type='audio/wav' if name.endswith('.wav') else 'application/x-subrip',
                        filename=name if name.endswith('.srt') else None)

class AlignmentCandidateInput(BaseModel):
    model_config = {'extra': 'forbid'}
    plan_id:str = Field(pattern=r'^[a-f0-9]{64}$')
    document_digest:str = Field(pattern=r'^[a-f0-9]{64}$')
    revision:int = Field(ge=0,strict=True)
    zh:str = Field(min_length=1,max_length=4000)
    th:str = Field(min_length=1,max_length=4000)
    notes:str = Field(default='',max_length=1000)

class AlignmentCandidateDecisionInput(BaseModel):
    model_config = {'extra': 'forbid'}
    plan_id:str = Field(pattern=r'^[a-f0-9]{64}$')
    document_digest:str = Field(pattern=r'^[a-f0-9]{64}$')
    candidate_id:str = Field(pattern=r'^[a-f0-9]{32}$')
    revision:int = Field(ge=1,strict=True)
    decision:str = Field(pattern=r'^(accept|reject)$')
    comment:str = Field(default='',max_length=2000)
    acknowledged_warnings:list[str] = Field(default_factory=list,max_length=20)

class CandidateBatchItem(BaseModel):
    model_config = {'extra':'forbid'}
    slot_id:str = Field(pattern=r'^S[0-9]{3}$')
    candidate_id:str = Field(pattern=r'^[a-f0-9]{32}$')
    revision:int = Field(ge=1,strict=True)

class CandidateBatchInput(BaseModel):
    model_config = {'extra':'forbid'}
    plan_id:str = Field(pattern=r'^[a-f0-9]{64}$')
    document_digest:str = Field(pattern=r'^[a-f0-9]{64}$')
    items:list[CandidateBatchItem] = Field(min_length=1,max_length=40)

class CandidateBatchReview(BaseModel):
    model_config = {'extra':'forbid'}
    slot_id:str = Field(pattern=r'^S[0-9]{3}$')
    action:str = Field(pattern=r'^(audition|approve|reject)$')

class CandidateBatchAdopt(BaseModel):
    model_config = {'extra':'forbid'}
    slot_ids:list[str] = Field(min_length=1,max_length=40)

class CandidateBatchRestore(BaseModel):
    model_config = {'extra':'forbid'}
    operation_id:str = Field(pattern=r'^[a-f0-9]{32}$')
    direction:str = Field(pattern=r'^(undo|redo)$')

@app.get('/api/browser/production/{identifier}/master/candidate-batch')
def candidate_batch_get(identifier:str,product_id:str,user=Depends(reviewer)):
    return candidate_batch.get(identifier,product_id)

@app.post('/api/browser/production/{identifier}/master/candidate-batch')
def candidate_batch_start(identifier:str,product_id:str,body:CandidateBatchInput,user=Depends(reviewer)):
    return candidate_batch.start(identifier,product_id,body.model_dump(),user['id'])

@app.post('/api/browser/production/{identifier}/master/candidate-batch/restore')
def candidate_batch_restore(identifier:str,product_id:str,body:CandidateBatchRestore,user=Depends(reviewer)):
    return candidate_adoption.restore(identifier,product_id,body.operation_id,body.direction,user['id'])

@app.post('/api/browser/production/{identifier}/master/candidate-batch/{job_id}/review')
def candidate_batch_review(identifier:str,product_id:str,job_id:str,body:CandidateBatchReview,user=Depends(reviewer)):
    return candidate_batch.decide(identifier,product_id,job_id,body.slot_id,body.action,user['id'])

@app.post('/api/browser/production/{identifier}/master/candidate-batch/{job_id}/adopt')
def candidate_batch_adopt(identifier:str,product_id:str,job_id:str,body:CandidateBatchAdopt,user=Depends(reviewer)):
    return candidate_adoption.apply(identifier,product_id,job_id,body.slot_ids,user['id'])

@app.get('/api/browser/production/{identifier}/master/candidate-batch/{job_id}/{slot_id}/preview.mp4')
def candidate_batch_file(identifier:str,product_id:str,job_id:str,slot_id:str,user=Depends(reviewer)):
    return FileResponse(candidate_batch.artifact(identifier,product_id,job_id,slot_id,'preview.mp4'),media_type='video/mp4')

class CandidateAudioInput(BaseModel):
    model_config = {'extra': 'forbid'}
    plan_id:str = Field(pattern=r'^[a-f0-9]{64}$')
    document_digest:str = Field(pattern=r'^[a-f0-9]{64}$')
    candidate_id:str = Field(pattern=r'^[a-f0-9]{32}$')
    revision:int = Field(ge=1,strict=True)

@app.get('/api/browser/production/{identifier}/master/review/candidates/{slot_id}/audio')
def candidate_audio_get(identifier:str,product_id:str,slot_id:str,user=Depends(reviewer)):
    return candidate_audio.get(identifier,product_id,slot_id)

@app.post('/api/browser/production/{identifier}/master/review/candidates/{slot_id}/audio')
def candidate_audio_generate(identifier:str,product_id:str,slot_id:str,body:CandidateAudioInput,user=Depends(reviewer)):
    return candidate_audio.generate(identifier,product_id,slot_id,body.model_dump(),user['id'])

@app.get('/api/browser/production/{identifier}/master/review/candidates/{slot_id}/audio/{audio_id}')
def candidate_audio_file(identifier:str,product_id:str,slot_id:str,audio_id:str,user=Depends(reviewer)):
    return FileResponse(candidate_audio.artifact(identifier,product_id,slot_id,audio_id),media_type='audio/wav')

class NativeFrameworkExportInput(BaseModel):
    model_config = {'extra': 'forbid'}
    expected_signature:str = Field(pattern=r'^[a-f0-9]{64}$')

class NativeFrameworkAcceptanceInput(NativeFrameworkExportInput):
    action:Literal['opened','saved','reopened','accepted']

class LocalCapCutImportInput(NativeFrameworkExportInput):
    expected_target:str = Field(min_length=3,max_length=1024)

def require_local_capcut(request:Request):
    if not request.client or request.client.host not in ('127.0.0.1','::1'):
        raise service.DomainError('本机 CapCut 导入仅允许从服务器本机操作。',403)

@app.get('/api/browser/production/{identifier}/master/capcut-local')
def capcut_local_status(identifier:str,product_id:str,request:Request,user=Depends(reviewer)):
    require_local_capcut(request)
    return capcut_local_import.status(identifier,product_id)

@app.post('/api/browser/production/{identifier}/master/capcut-local')
def capcut_local_install(identifier:str,product_id:str,body:LocalCapCutImportInput,request:Request,user=Depends(reviewer)):
    require_local_capcut(request)
    return capcut_local_import.install(identifier,product_id,body.expected_signature,body.expected_target,user['id'])

@app.get('/api/browser/production/{identifier}/master/review')
def alignment_review_get(identifier:str,product_id:str,user=Depends(reviewer)):
    return alignment_review.get(identifier,product_id)

@app.post('/api/browser/production/{identifier}/master/review/candidates/{slot_id}')
def alignment_candidate_save(identifier:str,product_id:str,slot_id:str,body:AlignmentCandidateInput,user=Depends(reviewer)):
    return alignment_review.save_candidate(identifier,product_id,slot_id,body.model_dump(),user['id'])

@app.post('/api/browser/production/{identifier}/master/review/candidates/{slot_id}/decision')
def alignment_candidate_decision(identifier:str,product_id:str,slot_id:str,body:AlignmentCandidateDecisionInput,user=Depends(reviewer)):
    return alignment_review.record_review(identifier,product_id,slot_id,body.model_dump(),user['id'])

@app.get('/api/browser/production/{identifier}/master/native-export')
def native_framework_status(identifier:str,product_id:str,user=Depends(reviewer)):
    return native_framework_export.get(identifier,product_id)

@app.post('/api/browser/production/{identifier}/master/native-export')
def native_framework_start(identifier:str,product_id:str,body:NativeFrameworkExportInput,user=Depends(reviewer)):
    result=native_framework_export.start(identifier,product_id,body.expected_signature,user['id'])
    if result.get('status')=='ready':
        try:
            state=production.read(identifier,product_id)
        except service.DomainError:
            state={}
        feishu_backflow.safe_enqueue('capcut_exported',identifier,product_id,{
            'revision':result.get('render_signature') or body.expected_signature,
            'framework_name':state.get('name',''),'stage':'capcut_exported',
            'export_id':result.get('export_id',''),
        })
    return result

@app.post('/api/browser/production/{identifier}/master/native-export/{export_id}/application-acceptance')
def native_framework_acceptance(identifier:str,product_id:str,export_id:str,body:NativeFrameworkAcceptanceInput,user=Depends(reviewer)):
    return native_framework_export.record_application_acceptance(identifier,product_id,export_id,
        body.expected_signature,body.action,user['id'])

@app.get('/api/browser/production/{identifier}/master/native-export/{export_id}/files/{name}')
def native_framework_file(identifier:str,product_id:str,export_id:str,name:str,user=Depends(reviewer)):
    target=native_framework_export.artifact(identifier,product_id,export_id,name)
    return FileResponse(target,filename=name,media_type='application/zip' if name.endswith('.zip') else 'application/json' if name.endswith('.json') else 'text/plain')


class MasterAudioPreviewInput(BaseModel):
    model_config = {'extra': 'forbid'}
    source_signature:str = Field(pattern=r'^[a-f0-9]{64}$')
    candidate_ids:list[str] = Field(default_factory=list,max_length=24)
    speed:float = Field(default=1,ge=.8,le=1.25,allow_inf_nan=False)

@app.get('/api/browser/production/{identifier}/master/audio/{slot_id}')
def master_audio_analysis(identifier:str,product_id:str,slot_id:str,user=Depends(reviewer)):
    return master_audio.get(identifier,product_id,slot_id)

@app.post('/api/browser/production/{identifier}/master/audio/{slot_id}/preview')
def master_audio_audition(identifier:str,product_id:str,slot_id:str,body:MasterAudioPreviewInput,user=Depends(reviewer)):
    return master_audio.preview(identifier,product_id,slot_id,body.model_dump())

@app.get('/api/browser/production/{identifier}/master/audio/{slot_id}/previews/{preview_id}/{name}')
def master_audio_artifact(identifier:str,product_id:str,slot_id:str,preview_id:str,name:str,user=Depends(reviewer)):
    return FileResponse(master_audio.artifact(identifier,product_id,slot_id,preview_id,name),media_type='audio/wav')

class AudioApplyInput(BaseModel):
    model_config = {'extra': 'forbid'}
    source_signature:str = Field(pattern=r'^[a-f0-9]{64}$')
    preview_id:str = Field(pattern=r'^[a-f0-9]{32,64}$')
    impact_signature:str | None = Field(default=None,pattern=r'^[a-f0-9]{64}$')

class AudioRestoreInput(BaseModel):
    model_config = {'extra': 'forbid'}
    source_signature:str = Field(pattern=r'^[a-f0-9]{64}$')
    operation_id:str = Field(pattern=r'^[a-f0-9-]{32,64}$')
    impact_signature:str | None = Field(default=None,pattern=r'^[a-f0-9]{64}$')

@app.get('/api/browser/production/{identifier}/master/audio/{slot_id}/edits')
def audio_edit_history(identifier:str,product_id:str,slot_id:str,user=Depends(reviewer)):
    return master_audio_apply.get_history(identifier,product_id,slot_id)

@app.post('/api/browser/production/{identifier}/master/audio/{slot_id}/impact')
def audio_edit_impact(identifier:str,product_id:str,slot_id:str,body:AudioApplyInput,user=Depends(reviewer)):
    return master_audio_apply.impact(identifier,product_id,slot_id,body.model_dump(exclude_none=True))

@app.post('/api/browser/production/{identifier}/master/audio/{slot_id}/apply')
def audio_edit_apply(identifier:str,product_id:str,slot_id:str,body:AudioApplyInput,user=Depends(reviewer)):
    return master_audio_apply.apply(identifier,product_id,slot_id,body.model_dump(exclude_none=True),user['id'])

@app.post('/api/browser/production/{identifier}/master/audio/{slot_id}/restore-impact')
def audio_edit_restore_impact(identifier:str,product_id:str,slot_id:str,body:AudioRestoreInput,user=Depends(reviewer)):
    return master_audio_apply.restore_impact(identifier,product_id,slot_id,body.model_dump(exclude_none=True))

@app.post('/api/browser/production/{identifier}/master/audio/{slot_id}/restore')
def audio_edit_restore(identifier:str,product_id:str,slot_id:str,body:AudioRestoreInput,user=Depends(reviewer)):
    return master_audio_apply.restore(identifier,product_id,slot_id,body.model_dump(exclude_none=True),user['id'])

@app.post('/api/browser/production/{identifier}/master/audio/{slot_id}/confirm-review')
def audio_edit_confirm(identifier:str,product_id:str,slot_id:str,body:AudioRestoreInput,user=Depends(reviewer)):
    return master_audio_apply.confirm_review(identifier,product_id,slot_id,body.model_dump(exclude_none=True),user['id'])

class FinishingCueInput(BaseModel):
    model_config = {'extra': 'forbid'}
    id:str | None = Field(default=None,max_length=100)
    slot_id:str = Field(pattern=r'^S[0-9]{3}$')
    start:float = Field(ge=0,le=3600,allow_inf_nan=False)
    end:float = Field(gt=0,le=3600,allow_inf_nan=False)
    text:str = Field(min_length=1,max_length=2000)

class FinishingInput(BaseModel):
    model_config = {'extra': 'forbid'}
    revision:int = Field(ge=0,strict=True)
    master_signature:str = Field(pattern=r'^[a-f0-9]{64}$')
    captions:list[FinishingCueInput] = Field(min_length=1,max_length=1000)
    style:dict
    bgm:dict
    bgm_segments:list[dict] | None = Field(default=None,max_length=32)
    effects:list[dict] | None = Field(default=None,max_length=64)
    packaging:dict | None = None
    voice_balance:dict | None = None
    rebuild:bool = False

class CaptionWrapInput(BaseModel):
    model_config = {'extra': 'forbid'}
    revision:int = Field(ge=0,strict=True)
    master_signature:str = Field(pattern=r'^[a-f0-9]{64}$')
    captions:list[FinishingCueInput] = Field(min_length=1,max_length=1000)
    style:dict

@app.post('/api/browser/production/{identifier}/finishing/captions/wrap')
def finishing_caption_wrap(identifier:str,product_id:str,body:CaptionWrapInput,user=Depends(reviewer)):
    return finishing.wrap_captions(identifier,product_id,body.model_dump(exclude_none=True))

class FinishingPreviewInput(BaseModel):
    model_config = {'extra': 'forbid'}
    revision:int = Field(ge=0,strict=True)
    signature:str = Field(pattern=r'^[a-f0-9]{64}$')

class FinishingImageInput(BaseModel):
    model_config = {'extra': 'forbid'}
    filename:str = Field(min_length=1,max_length=180)
    content_base64:str = Field(min_length=4,max_length=11184816)

class FinishingDefaultInput(BaseModel):
    model_config = {'extra': 'forbid'}
    revision:int = Field(ge=0,strict=True)
    finishing_revision:int = Field(ge=0,strict=True)
    signature:str = Field(pattern=r'^[a-f0-9]{64}$')

@app.get('/api/browser/production/{identifier}/finishing/images')
def finishing_images(identifier:str,product_id:str,user=Depends(reviewer)):
    return finishing_packaging.image_catalog(identifier,product_id)

@app.post('/api/browser/production/{identifier}/finishing/images')
def finishing_image_upload(identifier:str,product_id:str,body:FinishingImageInput,user=Depends(reviewer)):
    try:
        content=base64.b64decode(body.content_base64,validate=True)
    except (ValueError,binascii.Error) as error:
        raise service.DomainError('商品图编码无效',422) from error
    return finishing_packaging.image_upload(identifier,product_id,body.filename,content)

@app.get('/api/browser/production/{identifier}/finishing/images/{asset_id}')
def finishing_image(identifier:str,product_id:str,asset_id:str,variant:str=Query(default='original',pattern=r'^(original|cutout)$'),user=Depends(reviewer)):
    path=finishing_packaging.image_artifact(identifier,product_id,asset_id,variant=variant)
    return FileResponse(path,media_type='image/png' if path.suffix.lower()=='.png' else 'image/jpeg')

@app.post('/api/browser/production/{identifier}/finishing/images/{asset_id}/cutout')
def finishing_image_cutout(identifier:str,product_id:str,asset_id:str,user=Depends(reviewer)):
    return finishing_packaging.image_cutout(identifier,product_id,asset_id)

@app.get('/api/browser/production/{identifier}/finishing/packaging/overlay')
def finishing_packaging_preview(identifier:str,product_id:str,signature:str=Query(pattern=r'^[a-f0-9]{64}$'),user=Depends(reviewer)):
    return FileResponse(packaging_render.preview(identifier,product_id,signature),media_type='image/png')

@app.get('/api/browser/production/{identifier}/finishing/product-default')
def finishing_default(identifier:str,product_id:str,user=Depends(reviewer)):
    return finishing.product_default(identifier,product_id)

@app.put('/api/browser/production/{identifier}/finishing/product-default')
def finishing_default_save(identifier:str,product_id:str,body:FinishingDefaultInput,user=Depends(reviewer)):
    return finishing.save_product_default(identifier,product_id,body.model_dump())

@app.get('/api/browser/production/{identifier}/finishing/effects')
def finishing_effects(identifier:str,product_id:str,user=Depends(reviewer)):
    production.read(identifier,product_id)
    value=finishing.get(identifier,product_id,include_music=False)
    return {**finishing_audio.catalog(identifier,product_id),
            'suggestions':finishing_audio.suggestions(identifier,product_id)}

@app.get('/api/browser/production/{identifier}/finishing/effects/{asset_id}/audio')
def finishing_effect_audio(identifier:str,product_id:str,asset_id:str,user=Depends(reviewer)):
    production.read(identifier,product_id)
    return FileResponse(finishing_audio.effect_audio(identifier,product_id,asset_id),media_type='audio/wav')

@app.get('/api/browser/production/{identifier}/finishing')
def finishing_get(identifier:str,product_id:str,user=Depends(reviewer)):
    return finishing.get(identifier,product_id,include_music=False)

@app.put('/api/browser/production/{identifier}/finishing')
def finishing_save(identifier:str,product_id:str,body:FinishingInput,user=Depends(reviewer)):
    return finishing.save(identifier,product_id,body.model_dump(exclude_none=True))

@app.get('/api/browser/production/{identifier}/finishing/bgm')
def finishing_catalog(identifier:str,product_id:str,user=Depends(reviewer)):
    return finishing.catalog(identifier,product_id)

@app.get('/api/browser/production/{identifier}/finishing/bgm/{asset_id}/audio')
def finishing_bgm_audio(identifier:str,product_id:str,asset_id:str,user=Depends(reviewer)):
    return FileResponse(finishing.bgm_audio(identifier,product_id,asset_id))

@app.get('/api/browser/production/{identifier}/finishing/subtitles/{lang}.srt')
def finishing_subtitle(identifier:str,product_id:str,lang:str,user=Depends(reviewer)):
    return Response(finishing.subtitle(identifier,product_id,lang),media_type='application/x-subrip',headers={'Content-Disposition':f'attachment; filename="{lang}.srt"'})

@app.post('/api/browser/production/{identifier}/finishing/preview')
def finishing_preview(identifier:str,product_id:str,body:FinishingPreviewInput,user=Depends(reviewer)):
    return finishing.preview(identifier,product_id,body.model_dump())

@app.get('/api/browser/production/{identifier}/finishing/preview/{preview_id}/audio')
def finishing_preview_audio(identifier:str,product_id:str,preview_id:str,user=Depends(reviewer)):
    return FileResponse(finishing.preview_artifact(identifier,product_id,preview_id),media_type='audio/wav')

@app.get('/api/browser/production/{identifier}/materials/visual')
def visual_index_status(identifier:str,product_id:str,user=Depends(reviewer)):
    plan=material_plan.get(identifier,product_id)
    if not plan['material']:raise service.DomainError('先关联本产品素材库',409)
    return visual_match.status(plan['material']['id'])|{'defaults':{s['id']:visual_match.defaults(s,plan['material']['categories']) for s in plan['slots']}}

@app.post('/api/browser/production/{identifier}/materials/visual')
def visual_index_start(identifier:str,product_id:str,user=Depends(admin)):
    plan=material_plan.get(identifier,product_id)
    if not plan['material']:raise service.DomainError('先关联本产品素材库',409)
    return visual_match.start(plan['material']['id'])

class MaterialQualityInput(BaseModel):
    revision:int = Field(ge=0)

@app.get('/api/browser/production/{identifier}/materials/quality')
def material_quality_status(identifier:str,product_id:str,user=Depends(reviewer)):
    return material_quality.status(identifier,product_id)

@app.post('/api/browser/production/{identifier}/materials/quality')
def material_quality_start(identifier:str,product_id:str,body:MaterialQualityInput,user=Depends(admin)):
    return material_quality.start(identifier,product_id,body.revision)

@app.get('/api/browser/production/{identifier}/materials/quality/export')
def material_quality_export(identifier:str,product_id:str,user=Depends(reviewer)):
    return Response(service.json_text(material_quality.status(identifier,product_id)).encode('utf-8'),media_type='application/json',
                    headers={'Content-Disposition':'attachment; filename="material-quality.json"'})

@app.get('/api/browser/production/{identifier}/materials/quality/frames/{run_id}/{name}')
def material_quality_frame(identifier:str,product_id:str,run_id:str,name:str,user=Depends(reviewer)):
    return FileResponse(material_quality.frame(identifier,product_id,run_id,name),media_type='image/jpeg')

@app.get('/api/browser/production/{identifier}/materials/search')
def visual_material_search(identifier:str,product_id:str,slot_id:str,object:str='',action:str='',
                           offset:int=Query(0,ge=0),limit:int=Query(12,ge=1,le=100),user=Depends(reviewer)):
    return visual_match.search(identifier,product_id,slot_id,object,action,offset,limit)

@app.get('/api/browser/production/{identifier}/batches')
def list_batch_plans(identifier:str,product_id:str,user=Depends(reviewer)):
    return batch_plans.listing(identifier,product_id)

@app.post('/api/browser/production/{identifier}/batches')
def generate_batch_plans(identifier:str,product_id:str,body:BatchPlanInput,user=Depends(reviewer)):
    return batch_plans.generate(identifier,product_id,body.model_dump(),user['id'])

@app.get('/api/browser/production/{identifier}/batches/{batch_id}')
def get_batch_plan(identifier:str,batch_id:str,product_id:str,user=Depends(reviewer)):
    return batch_plans.get(identifier,product_id,batch_id)

@app.get('/api/browser/production/{identifier}/batches/{batch_id}/export')
def export_batch_plan(identifier:str,batch_id:str,product_id:str,user=Depends(reviewer)):
    result=batch_plans.get(identifier,product_id,batch_id)
    return Response(service.json_text(result).encode('utf-8'),media_type='application/json',
                    headers={'Content-Disposition':'attachment; filename="batch-plan.json"'})

@app.post('/api/browser/production/{identifier}/start')
def production_start(identifier:str,product_id:str,body:ProductionStart,user=Depends(reviewer)):
    return production.start(identifier,product_id,body.voices,body.revision)

@app.post('/api/browser/production/{identifier}/retry-save')
def production_retry_save(identifier:str,product_id:str,user=Depends(reviewer)):
    state=production.read(identifier,product_id)
    if state['saved']:return production.view(state)
    production.submit(state['document'],user['id'])
    return production.get(identifier,product_id)

@app.get('/api/browser/production/{identifier}/files/{name}')
def production_file(identifier:str,name:str,product_id:str,user=Depends(reviewer)):
    state=production.read(identifier,product_id)
    if state['stage']!='audio_ready' or name not in {'voiceover.wav','zh.srt','th.srt','production-package.zip'}:
        raise service.DomainError('制作文件尚未生成',404)
    return FileResponse(audio_timeline.artifact(identifier,product_id,name),filename=name,
        content_disposition_type='inline' if name=='voiceover.wav' else 'attachment')


class AudioImportFile(BaseModel):
    slot_id: str = Field(pattern=r'^S[0-9]{3}$')
    name: str = Field(min_length=1,max_length=250)
    size: int = Field(gt=0,le=40*1024*1024)

class AudioImportInput(BaseModel):
    identity: str = Field(pattern=r'^[a-f0-9]{64}$')
    voice_revision: int = Field(ge=0)
    files: list[AudioImportFile] = Field(min_length=1,max_length=200)

@app.get('/api/browser/production/{identifier}/audio/import')
def audio_import_info(identifier:str,product_id:str,user=Depends(reviewer)):
    return audio_import.current(identifier,product_id)

@app.post('/api/browser/production/{identifier}/audio/import')
def audio_import_begin(identifier:str,product_id:str,body:AudioImportInput,user=Depends(reviewer)):
    return audio_import.begin(identifier,product_id,body.model_dump())

@app.get('/api/browser/production/{identifier}/audio/import/{run_id}')
def audio_import_status(identifier:str,product_id:str,run_id:str,user=Depends(reviewer)):
    return audio_import.public(audio_import.read(identifier,product_id,run_id))

@app.post('/api/browser/production/{identifier}/audio/import/{run_id}/{slot_id}/chunk')
async def audio_import_chunk(identifier:str,product_id:str,run_id:str,slot_id:str,offset:int,request:Request,user=Depends(reviewer)):
    return audio_import.chunk(identifier,product_id,run_id,slot_id,offset,await request.body())

@app.post('/api/browser/production/{identifier}/audio/import/{run_id}/finish')
def audio_import_finish(identifier:str,product_id:str,run_id:str,user=Depends(reviewer)):
    return audio_import.finish(identifier,product_id,run_id)

@app.post('/api/browser/production/{identifier}/audio/import/{run_id}/cancel')
def audio_import_cancel(identifier:str,product_id:str,run_id:str,user=Depends(reviewer)):
    return audio_import.cancel(identifier,product_id,run_id)

@app.get('/api/browser/production/{identifier}/audio/timeline')
def audio_timeline_get(identifier:str,product_id:str,user=Depends(reviewer)):
    return audio_timeline.get(identifier,product_id)

@app.get('/api/browser/production/{identifier}/audio/fit')
def audio_fit_get(identifier:str,product_id:str,user=Depends(reviewer)):
    return audio_fit.get(identifier,product_id)

@app.get('/api/browser/library/status')
def library_status(user=Depends(reviewer)):
    from . import native_library
    return {'authority':'workbench' if native_library.enabled() else 'feishu','feishu_required':not native_library.enabled()}

@app.get('/api/browser/library/history/{identifier}')
def framework_history(identifier:str,product_id:str,user=Depends(reviewer)):
    from . import native_library
    if not native_library.enabled():raise service.DomainError('框架尚未迁入工作台',409)
    return native_library.history(product_id,identifier)


app.mount('/static'  ,StaticFiles(directory=ROOT/'web'),name='static')


@app.get('/')
def index():
    return FileResponse(ROOT/'web'/'browse-index.html',media_type='text/html')

@app.get('/api/browser/production/{identifier}/batches/{batch_id}/render')
def batch_render_status(identifier:str,batch_id:str,product_id:str,user=Depends(reviewer)):
    return batch_render.get(identifier,product_id,batch_id)

@app.post('/api/browser/production/{identifier}/batches/{batch_id}/render')
def start_batch_render(identifier:str,batch_id:str,product_id:str,user=Depends(admin)):
    return batch_render.start(identifier,product_id,batch_id)

@app.post('/api/browser/production/{identifier}/batches/{batch_id}/render/cancel')
def cancel_batch_render(identifier:str,batch_id:str,product_id:str,user=Depends(admin)):
    return batch_render.cancel(identifier,product_id,batch_id)

@app.get('/api/browser/production/{identifier}/batches/{batch_id}/render/files/{name}')
def batch_render_artifact(identifier:str,batch_id:str,product_id:str,name:str,user=Depends(reviewer)):
    path=batch_render.artifact(identifier,product_id,batch_id,name)
    return FileResponse(path,media_type='video/mp4' if name.endswith('.mp4') else 'application/zip' if name.endswith('.zip') else 'application/json',
                        filename=None if name.endswith('.mp4') else name)


@app.get('/api/browser/production/{identifier}/voiced-batches')
def list_voiced_batches(identifier:str,product_id:str,user=Depends(reviewer)):
    return voiced_batches.listing(identifier,product_id)

@app.post('/api/browser/production/{identifier}/voiced-batches')
def generate_voiced_batch(identifier:str,product_id:str,body:VoicedBatchInput,user=Depends(reviewer)):
    # Keep historical defaults while distinguishing omitted master bindings
    # from explicit null (which must fail the complete-master preflight).
    optional_bindings={'master_signature','picture_signature','finishing_signature'}
    payload=body.model_dump(exclude=optional_bindings-body.model_fields_set)
    return voiced_batches.generate(identifier,product_id,payload,user['id'])

@app.get('/api/browser/production/{identifier}/voiced-batches/{batch_id}')
def get_voiced_batch(identifier:str,batch_id:str,product_id:str,user=Depends(reviewer)):
    return voiced_batches.get(identifier,product_id,batch_id)

@app.get('/api/browser/production/{identifier}/voiced-batches/{batch_id}/render')
def voiced_render_status(identifier:str,batch_id:str,product_id:str,user=Depends(reviewer)):
    return voiced_render.get(identifier,product_id,batch_id)

@app.post('/api/browser/production/{identifier}/voiced-batches/{batch_id}/render')
def start_voiced_render(identifier:str,batch_id:str,product_id:str,user=Depends(admin)):
    return voiced_render.start(identifier,product_id,batch_id)

@app.post('/api/browser/production/{identifier}/voiced-batches/{batch_id}/cancel')
@app.post('/api/browser/production/{identifier}/voiced-batches/{batch_id}/render/cancel')
def cancel_voiced_render(identifier:str,batch_id:str,product_id:str,user=Depends(admin)):
    return voiced_render.cancel(identifier,product_id,batch_id)

@app.get('/api/browser/production/{identifier}/voiced-batches/{batch_id}/files/{name}')
@app.get('/api/browser/production/{identifier}/voiced-batches/{batch_id}/render/files/{name}')
def voiced_render_artifact(identifier:str,batch_id:str,product_id:str,name:str,user=Depends(reviewer)):
    path=voiced_render.artifact(identifier,product_id,batch_id,name)
    media_type=next((mime for extension,mime in {'.mp4':'video/mp4','.wav':'audio/wav',
        '.srt':'application/x-subrip','.zip':'application/zip','.json':'application/json'}.items()
        if name.endswith(extension)),'application/octet-stream')
    return FileResponse(path,media_type=media_type,filename=name,
        content_disposition_type='inline' if name.endswith(('.mp4','.wav')) else 'attachment')
