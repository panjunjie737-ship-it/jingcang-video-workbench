import json
import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from workbench import api, db, jobs, publishing, review, service
from workbench.bridge import split_scenes
from workbench.security import digest, hash_password, verify_password
from workbench.settings import settings

PASSWORD = 'test-only-long-password'


def test_atomic_json_uses_short_temporary_name_for_long_cache_paths(tmp_path):
    target = tmp_path / (('a' * 150) + '.json')
    service.atomic_json(target, {'status': 'ready'})
    assert json.loads(target.read_text(encoding='utf-8')) == {'status': 'ready'}
    assert not list(tmp_path.glob('.tmp-*'))


@pytest.fixture
def context(tmp_path,monkeypatch):
    config = settings()
    config['local_no_auth'] = False
    config['data'] = tmp_path/'data'
    config['source_roots'] = [str(tmp_path/'input')]
    config['backup_destination'] = ''
    (tmp_path/'input').mkdir()
    for module in [api,db,jobs,publishing,service]:
        monkeypatch.setattr(module,'settings',lambda:config)
    with TestClient(api.app,base_url='http://127.0.0.1',headers={'X-Workbench':'1'}) as client:
        assert client.post('/api/setup',json={'name':'admin','password':PASSWORD}).status_code==200
        assert client.post('/api/login',json={'name':'admin','password':PASSWORD}).status_code==200
        actor = client.get('/api/me').json()['id']
        product_id = service.create_product('测试产品',service.template(),actor)
        yield client,config,actor,product_id


def asset_fixture(context,status='pending',quality='ok'):
    client,config,actor,product_id = context
    path = config['data']/'fixture.mp4'
    path.write_bytes(b'permission-test-fixture-not-real-video')
    thumb = config['data']/'fixture.jpg'
    thumb.write_bytes(b'thumbnail-permission-fixture')
    source_id = service.file_hash(path)
    job_id = jobs.enqueue(product_id,'process',{},actor)
    category = service.product(product_id)['config']['categories'][0]['name']
    with db.transaction() as connection:
        connection.execute('INSERT INTO sources VALUES(?,?,?,?,?,?)',(source_id,str(path),'fixture','fixture',path.stat().st_size,db.now()))
        connection.execute('UPDATE jobs SET status=? WHERE id=?',('completed',job_id))
    jobs.register_result({'id':job_id,'product_id':product_id,'payload':json.dumps({'actor':actor})},
        [{'id':source_id,'clips':[{'path':str(path),'sha256':source_id,'start':0,'end':3,'render_key':'fixture',
        'actual_duration':3,'quality':quality,'predicted_category':category,'confidence':.7,'roles':['痛点'],'thumbnail':str(thumb)}]}])
    asset = db.rows('SELECT * FROM assets')[0]
    if status!='pending':
        review.review([{'id':asset['id'],'revision':1}],None,None,None,status,actor)
        asset = db.rows('SELECT * FROM assets')[0]
    return asset


def test_atomic_json_retries_windows_reader_lock(tmp_path, monkeypatch):
    original = Path.replace
    attempts = []
    def replace(source, destination):
        attempts.append(1)
        if len(attempts) < 3:
            raise PermissionError('temporary Windows reader lock')
        return original(source, destination)
    monkeypatch.setattr(Path, 'replace', replace)
    path = tmp_path/'status.json'
    service.atomic_json(path, {'ready': True})
    assert json.loads(path.read_text()) == {'ready': True}
    assert len(attempts) == 3


def test_system_exposes_only_sanitized_translation_provider_health(context):
    client,config,*_ = context
    target=config['data']/'private'/'copy-provider-health.json'
    target.parent.mkdir(parents=True,exist_ok=True)
    target.write_text(json.dumps({'version':1,'providers':{'dashscope':{
        'status':'open','consecutiveFailures':3,'openUntil':123456,'probeUntil':0,
        'lastSuccessAt':120000,'lastFailureAt':123000,'lastCategory':'transient_failure',
        'secret':'must-never-appear','url':'https://private.invalid/token','response':'private body',
    }}}),encoding='utf-8')
    result=client.get('/api/system').json()['copy_provider']
    assert result=={'version':1,'providers':{'dashscope':{
        'status':'open','consecutiveFailures':3,'openUntil':123456,'probeUntil':0,
        'lastSuccessAt':120000,'lastFailureAt':123000,'lastCategory':'transient_failure',
    }}}
    assert 'must-never-appear' not in json.dumps(result)


def test_password_hash():
    value = hash_password(PASSWORD)
    assert value!=PASSWORD and verify_password(PASSWORD,value)
    assert not verify_password('incorrect',value)


def test_anonymous_and_csrf(context):
    client,*_ = context
    assert client.post('/api/setup',json={'name':'second','password':PASSWORD}).status_code==409
    assert client.post('/api/logout',headers={'Origin':'https://attacker.example'},json={}).status_code==403
    client.cookies.clear()
    assert client.get('/api/products').status_code==401
    assert client.get('/api/media/unknown').status_code==401


def test_pending_hidden_and_roles(context):
    client,config,actor,product_id=context
    asset=asset_fixture(context)
    assert client.post('/api/users',json={'name':'viewer','password':PASSWORD,'role':'viewer'}).status_code==200
    client.post('/api/login',json={'name':'viewer','password':PASSWORD})
    assert client.get('/api/assets',params={'product_id':product_id,'status':'all'}).json()['total']==0
    assert client.get('/api/media/'+asset['id']).status_code==404
    assert client.get('/api/jobs').status_code==403
    assert client.post('/api/products/'+product_id+'/publish').status_code==403
    assert client.get('/api/v1/assets',params={'product_id':product_id}).json()['items']==[]


def test_review_conflict_and_atomic_batch(context):
    client,config,actor,product_id=context
    asset=asset_fixture(context)
    with pytest.raises(service.DomainError):
        review.review([{'id':asset['id'],'revision':1},{'id':'missing','revision':1}],None,None,None,'approved',actor)
    assert db.rows('SELECT status FROM assets')[0]['status']=='pending'
    review.review([{'id':asset['id'],'revision':1}],None,None,['test'],'approved',actor)
    with pytest.raises(service.DomainError,match='其他人'):
        review.review([{'id':asset['id'],'revision':1}],None,None,None,'rejected',actor)
    assert len(db.rows('SELECT * FROM review_events'))==1


def test_duration_gate(context):
    client,config,actor,product_id=context
    asset=asset_fixture(context,quality='duration_exception')
    with pytest.raises(service.DomainError,match='异常'):
        review.review([{'id':asset['id'],'revision':1}],None,None,None,'approved',actor)


def test_publish_range_token_and_withdrawal(context):
    client,config,actor,product_id=context
    asset=asset_fixture(context,status='approved')
    job_id=jobs.enqueue(product_id,'publish',{},actor)
    publishing.publish(db.rows('SELECT * FROM jobs WHERE id=?',(job_id,))[0])
    build,items=publishing.published_assets(product_id)
    assert len(items)==1
    build_record=db.rows('SELECT * FROM builds')[0]
    target=Path(build_record['path'])/items[0]['file']
    assert target.is_file() and service.file_hash(target)==asset['sha256']
    assert target.stat().st_ino!=Path(asset['path']).stat().st_ino
    response=client.get('/api/media/'+asset['id'],headers={'Range':'bytes=0-4'})
    assert response.status_code==206 and len(response.content)==5
    token=client.post('/api/tokens',json={'name':'test consumer'}).json()['token']
    client.cookies.clear()
    headers={'Authorization':'Bearer '+token}
    assert client.get('/api/v1/assets',params={'product_id':product_id},headers=headers).json()['total']==1
    assert client.get('/api/jobs',headers=headers).status_code==403
    assert client.get('/api/v1/assets',params={'product_id':product_id,'build_id':'old'},headers=headers).status_code==409
    review.review([{'id':asset['id'],'revision':2}],None,None,None,'pending',actor)
    assert client.get('/api/v1/assets',params={'product_id':product_id},headers=headers).json()['total']==0
    assert client.get('/api/media/'+asset['id'],headers=headers).status_code==404
    assert target.exists()


def test_publish_pending_and_corrupt(context):
    client,config,actor,product_id=context
    asset=asset_fixture(context)
    job_id=jobs.enqueue(product_id,'publish',{},actor)
    job=db.rows('SELECT * FROM jobs WHERE id=?',(job_id,))[0]
    with pytest.raises(service.DomainError,match='没有审核'):
        publishing.publish(job)
    review.review([{'id':asset['id'],'revision':1}],None,None,None,'approved',actor)
    Path(asset['path']).write_bytes(b'corrupted')
    with pytest.raises(service.DomainError,match='校验失败'):
        publishing.publish(job)
    assert not service.product(product_id)['active_build']


def test_directory_and_reserved_names(context):
    client,config,actor,product_id=context
    assert client.post('/api/scan',json={'path':'C:\\Windows'}).status_code==403
    config=service.template()
    config['categories'][0]['name']='../escape'
    with pytest.raises(service.DomainError):service.validate_config(config)
    config['categories'][0]['name']='CON'
    with pytest.raises(service.DomainError):service.validate_config(config)


def test_duplicate_source_multi_product(context):
    client,config,actor,product_id=context
    source=Path(config['source_roots'][0])/'clip.mp4'
    source.write_bytes(b'dedup-test-fixture')
    os.utime(source,(time.time()-120,time.time()-120))
    files=service.scan_directory(source.parent)
    job_id=jobs.enqueue(product_id,'process',{'files':files},actor)
    job=db.rows('SELECT * FROM jobs WHERE id=?',(job_id,))[0]
    first=jobs.ingest(job)
    other=service.create_product('第二产品',service.template(),actor)
    second_id=jobs.enqueue(other,'process',{'files':files},actor)
    second=jobs.ingest(db.rows('SELECT * FROM jobs WHERE id=?',(second_id,))[0])
    assert first[0]['id']==second[0]['id']
    assert len(db.rows('SELECT * FROM sources'))==1
    assert len(db.rows('SELECT * FROM product_sources'))==2
    assert source.read_bytes()==b'dedup-test-fixture'


def test_cancel_retry_and_backup(context):
    client,config,actor,product_id=context
    job=jobs.enqueue(product_id,'process',{'files':[]},actor)
    assert client.post('/api/jobs/'+job+'/cancel').status_code==200
    response=client.post('/api/jobs/'+job+'/retry')
    assert response.status_code==200
    new=db.rows('SELECT * FROM jobs WHERE id=?',(response.json()['id'],))[0]
    assert new['attempt']==2 and new['parent_id']==job
    result=publishing.backup()
    assert Path(result['path']).exists()
    assert result['independent_destination_configured'] is False


@pytest.mark.parametrize('scenes',[[(0,1),(1,11)],[(0,20)],[(0,.7),(.7,6.7)],[(0,6.01)]])
def test_contiguous_shot_normalization(scenes):
    clips=split_scenes(scenes,{'minimum_seconds':1.5,'maximum_seconds':6,'target_seconds':3.5})
    assert clips[0]['start']==scenes[0][0] and clips[-1]['end']==scenes[-1][1]
    for previous,current in zip(clips,clips[1:]):assert abs(previous['end']-current['start'])<.000001
    assert all(clip['end']-clip['start']<=6.000001 for clip in clips)
    for start,end in scenes:assert any(abs(clip['start']-start)<.000001 for clip in clips)
