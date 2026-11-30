import json
import os
import time
import sys
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_workbench import context, asset_fixture
from workbench import db, jobs, service, worker
from workbench.frames import sample_frames, extract_frames


def imported_source(context):
    client, config, actor, product_id = context
    source = Path(config['source_roots'][0])/'recover.mp4'
    source.write_bytes(b'recovery-fixture-not-real-video')
    os.utime(source,(time.time()-120,time.time()-120))
    payload = {'files':service.scan_directory(source.parent),'config':service.product(product_id)['config']}
    job_id = jobs.enqueue(product_id,'process',payload,actor)
    job = db.rows('SELECT * FROM jobs WHERE id=?',(job_id,))[0]
    stored = jobs.ingest(job)[0]
    with db.transaction() as connection:
        connection.execute("UPDATE jobs SET status='failed' WHERE id=?",(job_id,))
    return job, source, stored


def test_real_tail_targets_use_bounded_last_pts():
    segments = [{'start':64,'end':64.01741502448988}]
    frames = [(63.96666698880878,'before'),(64.0,'last')]
    result = list(sample_frames(frames,segments))
    assert len(result) == 3
    assert all(entry[2] == 'last' for entry in result)
    assert all(0 < entry[3]['error'] < .014 for entry in result)


def test_tail_gap_and_cross_scene_frame_are_rejected():
    with pytest.raises(RuntimeError,match='超限'):
        list(sample_frames([(0,'last')],[{'start':0,'end':3}]))
    with pytest.raises(RuntimeError,match='候选'):
        list(sample_frames([(1.9,'before'),(3.1,'after')],[{'start':2,'end':3}]))


def test_vfr_nearest_pts_and_nonmonotonic_rejection():
    timestamps = [0,.032,.07,.101,.14,.174,.21,.25,.29,.333,.37,.4]
    segments = [{'start':0,'end':.4}]
    result = list(sample_frames([(stamp,str(stamp)) for stamp in timestamps],segments))
    assert [entry[3]['actual'] for entry in result] == [.101,.21,.29]
    with pytest.raises(RuntimeError,match='不单调'):
        list(sample_frames([(0,'first'),(-.1,'second')],[{'start':0,'end':3}]))


@pytest.mark.parametrize('origin',[5,-5])
def test_extraction_normalizes_nonzero_start_and_fractional_timebase(tmp_path,monkeypatch,origin):
    class Image:
        def convert(self, mode):
            return self
        def thumbnail(self, size, resample):
            pass
        def save(self, path, quality):
            path.write_bytes(b'test-thumbnail')
    class Container:
        streams = SimpleNamespace(video=[SimpleNamespace(start_time=origin*30007460,
                                  time_base=Fraction(1,30007460),average_rate=30)])
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def decode(self, stream):
            for index in range(13):
                yield SimpleNamespace(time=Fraction(origin*30007460+round(index*30007460/30),30007460),to_image=Image)
    monkeypatch.setitem(sys.modules,'av',SimpleNamespace(open=lambda path:Container()))
    monkeypatch.setitem(sys.modules,'PIL',SimpleNamespace(Image=SimpleNamespace(Resampling=SimpleNamespace(LANCZOS=1))))
    segments = [{'start':0,'end':.4}]
    extract_frames('fake.mp4',segments,tmp_path)
    assert segments[0]['frame_quality'] == 'ok'
    assert [entry['actual'] for entry in segments[0]['frame_samples']] == pytest.approx([.1,.2,.3])
    assert all(Path(frame).exists() for frame in segments[0]['frames'])


def test_extraction_marks_duplicate_tail_samples(tmp_path,monkeypatch):
    class Image:
        def convert(self, mode):
            return self
        def thumbnail(self, size, resample):
            pass
        def save(self, path, quality):
            path.write_bytes(b'tail-test-thumbnail')
    class Container:
        streams = SimpleNamespace(video=[SimpleNamespace(start_time=0,time_base=Fraction(1,30),average_rate=30)])
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def decode(self, stream):
            yield SimpleNamespace(time=64,to_image=Image)
    monkeypatch.setitem(sys.modules,'av',SimpleNamespace(open=lambda path:Container()))
    monkeypatch.setitem(sys.modules,'PIL',SimpleNamespace(Image=SimpleNamespace(Resampling=SimpleNamespace(LANCZOS=1))))
    segments = [{'start':64,'end':64.01741502448988}]
    extract_frames('fake.mp4',segments,tmp_path)
    assert segments[0]['frame_quality'] == 'representative_frame_exception'
    assert len(segments[0]['frames']) == 3
    assert {entry['actual'] for entry in segments[0]['frame_samples']} == {64}


def test_cancelled_ingest_is_not_downgraded_to_source_failure(context):
    job, original, stored = imported_source(context)
    with db.transaction() as connection:
        connection.execute('UPDATE jobs SET cancel_requested=1 WHERE id=?',(job['id'],))
    failures = []
    with pytest.raises(service.DomainError,match='取消'):
        jobs.ingest(job,failures)
    assert failures == []


def test_source_recovery_cannot_cross_product_boundary(context):
    client, config, actor, product_id = context
    job, original, stored = imported_source(context)
    other = service.create_product('无权复用未关联源',service.template(),actor)
    with pytest.raises(service.DomainError,match='不属于'):
        jobs.managed_source(dict(job,product_id=other),stored['id'])
    assert client.post('/api/products/'+other+'/recover',json={'source_ids':[stored['id']]}).status_code == 403


def test_missing_original_reuses_verified_identity(context):
    job, original, stored = imported_source(context)
    original.unlink()
    assert jobs.ingest(job) == [stored]
    assert len(db.rows('SELECT * FROM sources')) == 1
    assert len(db.rows('SELECT * FROM product_sources')) == 1
    assert db.rows('SELECT original_path FROM sources')[0]['original_path'] == str(original)


def test_modified_original_does_not_silently_fall_back(context):
    job, original, stored = imported_source(context)
    original.write_bytes(b'modified-after-import')
    with pytest.raises(service.DomainError,match='发生变化'):
        jobs.ingest(job)


def test_corrupt_managed_copy_is_rejected(context):
    job, original, stored = imported_source(context)
    original.unlink()
    managed = Path(stored['path'])
    managed.write_bytes(b'X'*managed.stat().st_size)
    with pytest.raises(service.DomainError,match='SHA256'):
        jobs.ingest(job)


def test_import_failure_isolated_and_progress_retained(context):
    job, original, stored = imported_source(context)
    payload = json.loads(job['payload'])
    payload['files'].insert(0,{'path':str(original.parent/'missing.mp4'),'name':'missing','bytes':1,'mtime_ns':1})
    job['payload'] = json.dumps(payload)
    failures = []
    assert jobs.ingest(job,failures) == [stored]
    assert len(failures) == 1 and failures[0]['stage'] == 'import'
    jobs.event(job['id'],'cache','cache')
    jobs.event(job['id'],'failed','failure')
    current = db.rows('SELECT done,total FROM jobs WHERE id=?',(job['id'],))[0]
    assert current == {'done':2,'total':2}


def test_recovery_endpoint_ownership_and_current_rules(context):
    client, config, actor, product_id = context
    job, original, stored = imported_source(context)
    current = service.product(product_id)
    current['config']['categories'][0]['name'] = '新的正确类别'
    response = client.put('/api/products/'+product_id,json={'name':current['name'],'revision':current['revision'],'config':current['config']})
    assert response.status_code == 200
    response = client.post('/api/products/'+product_id+'/recover',json={'source_ids':['unknown']})
    assert response.status_code == 403
    response = client.post('/api/products/'+product_id+'/recover',json={'source_ids':[stored['id']],'parent_job_id':job['id']})
    assert response.status_code == 200
    recovery = db.rows('SELECT * FROM jobs WHERE id=?',(response.json()['id'],))[0]
    payload = json.loads(recovery['payload'])
    assert recovery['parent_id'] == job['id']
    assert payload['config_revision'] == 2
    assert payload['config']['categories'][0]['name'] == '新的正确类别'
    original.unlink()
    assert jobs.ingest(recovery) == [stored]
    assert client.put('/api/products/'+product_id,json={'name':current['name'],'revision':2,'config':current['config']}).status_code == 409


def test_retry_uses_current_not_historical_rules(context):
    client, config, actor, product_id = context
    job, original, stored = imported_source(context)
    current = service.product(product_id)
    current['config']['categories'][0]['name'] = '更新后的类别'
    assert client.put('/api/products/'+product_id,json={'name':current['name'],'revision':1,'config':current['config']}).status_code == 200
    response = client.post('/api/jobs/'+job['id']+'/retry')
    assert response.status_code == 200
    payload = json.loads(db.rows('SELECT payload FROM jobs WHERE id=?',(response.json()['id'],))[0]['payload'])
    assert payload['config']['categories'][0]['name'] == '更新后的类别'


def test_cannot_replace_categories_with_existing_assets(context):
    client, config, actor, product_id = context
    asset_fixture(context)
    current = service.product(product_id)
    current['config']['categories'][0]['name'] = '不可覆盖人工结果'
    assert client.put('/api/products/'+product_id,json={'name':current['name'],'revision':1,'config':current['config']}).status_code == 400


def test_product_rename_preserves_sources_and_job_history(context):
    client, config, actor, product_id = context
    job, original, stored = imported_source(context)
    current = service.product(product_id)
    response = client.put('/api/products/'+product_id,json={'name':' 蓬松水／头发喷雾 ','revision':1,'config':current['config']})
    assert response.status_code == 200
    renamed = service.product(product_id)
    assert renamed['name'] == renamed['config']['product'] == '蓬松水／头发喷雾'
    assert renamed['revision'] == 2
    assert db.rows('SELECT source_id FROM product_sources WHERE product_id=?',(product_id,)) == [{'source_id':stored['id']}]
    assert db.rows('SELECT product_id,status FROM jobs WHERE id=?',(job['id'],))[0] == {'product_id':product_id,'status':'failed'}
    assert json.loads(db.rows('SELECT payload FROM jobs WHERE id=?',(job['id'],))[0]['payload'])['config']['product'] == current['name']


@pytest.mark.parametrize('name',['   ','过'*81])
def test_product_rename_rejects_invalid_name(context,name):
    client, config, actor, product_id = context
    current = service.product(product_id)
    assert client.put('/api/products/'+product_id,json={'name':name,'revision':1,'config':current['config']}).status_code == 400
    assert service.product(product_id)['revision'] == 1


def test_product_rename_rejects_duplicate(context):
    client, config, actor, product_id = context
    current = service.product(product_id)
    service.create_product('已有产品',current['config'],actor)
    assert client.put('/api/products/'+product_id,json={'name':'已有产品','revision':1,'config':current['config']}).status_code == 409
    assert service.product(product_id)['name'] == current['name']


def test_register_checkpoints_isolated_idempotent_and_visible(context):
    client, config, actor, product_id = context
    job, original, stored = imported_source(context)
    category = service.product(product_id)['config']['categories'][0]['name']
    clip = {'path':stored['path'],'sha256':stored['id'],'start':0,'end':3,'render_key':'test',
            'actual_duration':3,'quality':'ok','predicted_category':category,'confidence':.5,'roles':[],
            'thumbnail':str(config['data']/'thumb.jpg')}
    workspace = config['data']/'jobs'/job['id']
    good = {'id':stored['id'],'clips':[clip]}
    bad = {'id':'bad','clips':[dict(clip,sha256='incorrect')]}
    service.atomic_json(workspace/'sources'/(stored['id']+'.json'),good)
    service.atomic_json(workspace/'sources/bad.json',bad)
    registered, failures = set(), []
    sources = [{'id':'bad','name':'bad'},stored]
    worker.register_checkpoints(job,workspace,sources,registered,failures)
    worker.register_checkpoints(job,workspace,sources,registered,failures)
    assert registered == {stored['id']} and len(failures) == 1
    assert len(db.rows('SELECT * FROM assets')) == 1
    items = client.get('/api/assets',params={'product_id':product_id}).json()['items']
    assert len(items) == 1 and items[0]['status'] == 'pending'
    assert client.get(items[0]['video_url'],headers={'Range':'bytes=0-4'}).status_code == 206
    assert not db.rows('SELECT * FROM builds')
    assert not db.rows('SELECT * FROM review_events')


def test_worker_keeps_partial_and_failure_progress(context,monkeypatch):
    job, original, stored = imported_source(context)
    monkeypatch.setattr(worker,'run_process',lambda job:'partial')
    worker.run_job(job)
    assert db.rows('SELECT status FROM jobs WHERE id=?',(job['id'],))[0]['status'] == 'partial'
    jobs.event(job['id'],'source_complete','completed source',23,26)
    def fail(job):
        raise RuntimeError('failure')
    monkeypatch.setattr(worker,'run_process',fail)
    worker.run_job(job)
    result = db.rows('SELECT status,done,total FROM jobs WHERE id=?',(job['id'],))[0]
    assert result == {'status':'failed','done':23,'total':26}
