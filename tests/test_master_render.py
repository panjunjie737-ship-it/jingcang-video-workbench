import copy
import json
import math
import struct
import subprocess
import wave
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from workbench import (audio_timeline, batch_render, batch_render_worker, db,
                       framework_intake, master_render as r, production, service)

ENGINE = Path(r'F:\视频素材\素材库引擎')
FF = ENGINE / 'tools/ffmpeg/bin/ffmpeg.exe'
REAL_CONTEXT = r.context


@pytest.fixture
def case(tmp_path, monkeypatch):
    data = tmp_path / 'data'; root = data / 'production' / 'p'; root.mkdir(parents=True)
    monkeypatch.setattr(service, 'settings', lambda: {'data': data, 'engine': ENGINE})
    monkeypatch.setattr(production, 'root', lambda: data / 'production')
    monkeypatch.setattr(production, 'folder', lambda i: data / 'production' / i)
    def owned(i, p):
        if (i, p) != ('p', 'product'): raise service.DomainError('归属错误', 409)
        return {}
    monkeypatch.setattr(production, 'read', owned)
    source = root / 'source.video'
    if not FF.is_file(): pytest.skip('local FFmpeg required')
    subprocess.run([str(FF), '-v', 'error', '-nostdin', '-y', '-f', 'lavfi', '-i',
        'color=c=green:s=160x240:r=30:d=1.2', '-f', 'lavfi', '-i',
        'color=c=red:s=160x240:r=30:d=1', '-filter_complex',
        '[0:v][1:v]concat=n=2:v=1:a=0[v]', '-map', '[v]', '-c:v', 'libx264',
        '-preset', 'ultrafast', '-f', 'mp4', str(source)], check=True, capture_output=True,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), timeout=30)
    monkeypatch.setattr(framework_intake, 'read', lambda *args: {})
    monkeypatch.setattr(framework_intake, 'folder', lambda i: root)
    total = 66240; signature = 'c' * 64
    pcm = b''.join(struct.pack('<h', 0 if 22400 <= i < 38400 else int(7000 * math.sin(i/10))) for i in range(total))
    audio = root / 'audio'; audio.mkdir()
    for name in ('voiceover.wav', 'segment.wav'):
        with wave.open(str(audio / name), 'wb') as f:
            f.setparams((1, 2, 32000, 0, 'NONE', 'not compressed')); f.writeframes(pcm)
    slots = [dict(id='S001', speaker='A', zh='开场', th='สวัสดีค่ะ', start_sample=0, end_sample=22400),
             dict(id='S002', speaker='B', zh='后段', th='ทดสอบภาษาไทย', start_sample=38400, end_sample=total)]
    for lang in ('zh', 'th'):
        (audio / (lang + '.srt')).write_text('1\n00:00:00,000 --> 00:00:00,700\n'+slots[0][lang]+
            '\n\n2\n00:00:01,200 --> 00:00:02,070\n'+slots[1][lang]+'\n', encoding='utf-8')
    project = {'slots': [{'voice': 'segment.wav', 'voice_sha256': service.file_hash(audio / 'segment.wav')}]}
    monkeypatch.setattr(audio_timeline, 'load', lambda *args: ({}, audio, project, 'b' * 64))
    monkeypatch.setattr(r, '_audio_sources', lambda *args: {n: audio/n for n in ('voiceover.wav','zh.srt','th.srt')})
    monkeypatch.setattr(r, 'threading', SimpleNamespace(Thread=lambda **kwargs: SimpleNamespace(start=lambda: None)))
    segment = lambda s,e,a,b,**kw: dict(slot_id=kw.pop('slot_id','S001'),kind='reference',source_start=a,source_end=b,
        start_sample=s,end_sample=e,start_frame=(s*30+31999)//32000,end_frame=(e*30+31999)//32000,**kw)
    plan = dict(total_samples=total, sample_rate=32000, frames=63, slots=slots, gaps=[], can_render_review=True,
        blocking_reasons=[], pending_assets=[], warnings=['仅内部检查片'], segments=[
            segment(0,38400,0,1.2,group_id='G001'), segment(38400,total,1.2,2.07,slot_id='S002')])
    master = dict(production_id='p',product_id='product',audio_signature='b'*64,audio={},master_audio={'signature':'d'*64},
        reference=dict(intake_id='a'*32,sha256=service.file_hash(source),duration=2.2),master_structure={})
    binding = {'master_signature': 'd'*64}
    def context(i,p):
        owned(i,p); return master,plan,binding,signature
    monkeypatch.setattr(r, 'context', context)
    return SimpleNamespace(data=data,root=root,master=master,plan=plan,signature=signature,source=source,audio=audio)


def test_preflight_rejects_gaps_before_any_output(case):
    case.plan.update(can_render_review=False,blocking_reasons=['S004画面不足1.2秒'])
    with pytest.raises(service.DomainError, match='S004'):
        r.start('p','product',case.signature)
    assert not (case.root/'master-renders').exists()
    with pytest.raises(service.DomainError, match='刷新'):
        r.start('p','product','f'*64)


def test_frozen_master_project_cancel_and_recover(case):
    value=r.start('p','product',case.signature)
    out=r.folder('p',case.signature[:32])
    assert value['status']=='running' and value['final_video'] is False
    assert (out/'voiceover.wav').read_bytes()==(case.audio/'voiceover.wav').read_bytes()
    request=json.loads((out/'request.json').read_text(encoding='utf-8'))
    assert request['kind']=='master_review' and request['slots'][1]['start_sample']==38400
    assert request['audio_signature']=='d'*64 and request['total_samples']==66240
    assert 'voices/segment.wav' in request['audio_hashes']
    assert r.start('p','product',case.signature)['run_id']==value['run_id']
    assert r.cancel('p','product',case.signature[:32])['status']=='cancelling'
    r.recover(); assert r.get('p','product')['status']=='failed'
    with pytest.raises(service.DomainError): r.get('p','foreign')


@pytest.mark.parametrize('kind',r.KINDS)
def test_shared_render_activity(case,kind):
    service.atomic_json(case.data/'production/other'/kind/('f'*32)/'status.json',{'status':'running'})
    with pytest.raises(service.DomainError,match='已有批次'):r.start('p','product',case.signature)
    assert not (case.root/'master-renders').exists()


def test_source_change_and_foreign_asset(case,monkeypatch):
    case.source.write_bytes(b'changed')
    with pytest.raises(service.DomainError,match='源文件'):r.prepare(case.master,case.plan)
    case.plan['segments'][0].update(kind='asset',asset_id='a'*32,asset_sha256='b'*64)
    monkeypatch.setattr(db,'rows',lambda *args:[dict(product_id='foreign')])
    with pytest.raises(service.DomainError,match='当前产品'):r.prepare(case.master,case.plan)


def test_real_worker_preserves_master_axis_and_recovers(case):
    r.start('p','product',case.signature); out=r.folder('p',case.signature[:32])
    batch_render_worker.main(out/'request.json')
    value=r.get('p','product'); assert value['status']=='ready'
    item=value['outputs'][0]
    assert item['name']=='M001-master-check.mp4' and item['frames']==63
    assert abs(item['audio_duration']-2.07)<1/32000
    manifest=json.loads((out/'manifest.json').read_text(encoding='utf-8'))
    assert manifest['kind']=='master_review' and not manifest['final_video']
    assert manifest['slots'][1]['start_sample']==38400
    assert len(manifest['variants'][0]['timeline'])==2
    with zipfile.ZipFile(r.artifact('p','product',case.signature[:32],'master-video.zip')) as z:
        assert {'voiceover.wav','zh.srt','th.srt','voices/segment.wav','production-project.json'}<=set(z.namelist())
        assert z.read('voiceover.wav')==(case.audio/'voiceover.wav').read_bytes()
        assert z.read('th.srt')==(case.audio/'th.srt').read_bytes()
        project=json.loads(z.read('production-project.json'))
        assert project['voice_sources'][0]['voice']=='voices/segment.wav'
        assert z.read(project['voice_sources'][0]['voice'])==(case.audio/'segment.wav').read_bytes()
    # Last frame before the source cut must stay green; the next shot is red.
    request=json.loads((out/'request.json').read_text(encoding='utf-8'))
    first=next(k for k, clip in request['clips'].items() if clip['start'] == 0)
    raw=subprocess.check_output([str(FF),'-v','error','-i',str(case.data/'render-cache'/(first+'.mp4')),
        '-vf',r'select=eq(n\,35),scale=1:1','-frames:v','1','-f','rawvideo','-pix_fmt','rgb24','-'],
        creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),timeout=30)
    assert len(raw)==3 and raw[1]>raw[0]*2
    original_hash=item['sha256']; (out/'master-video.zip').unlink()
    assert r.get('p','product')['status']=='failed'
    r.start('p','product',case.signature); batch_render_worker.main(out/'request.json')
    recovered=r.get('p','product')
    assert recovered['status']=='ready' and recovered['cache_hits']==2
    assert recovered['outputs'][0]['sha256']==original_hash
    (out/item['name']).write_bytes(b'changed')
    with pytest.raises(service.DomainError):r.artifact('p','product',case.signature[:32],item['name'])
    with pytest.raises(service.DomainError):r.artifact('p','product',case.signature[:32],'../request.json')


def test_frozen_tamper_cannot_finish(case):
    r.start('p','product',case.signature);out=r.folder('p',case.signature[:32])
    (out/'zh.srt').write_text('changed',encoding='utf-8')
    with pytest.raises(RuntimeError,match='changed'):batch_render_worker.main(out/'request.json')
    assert r.get('p','product')['status']!='ready'


def test_unchanged_picture_save_reuses_identity(case,monkeypatch):
    m=case.master
    m.update(document_digest='e'*64,policy={'revision':1,'slots':[{'id':'S001','mode':'locked','note':'before'}]},
             picture_plan={'signature':'1'*64})
    monkeypatch.setattr(r.master_workspace,'get',lambda *args:m)
    monkeypatch.setattr(r.master_structure,'enrich',lambda *args:m)
    monkeypatch.setattr(r.master_picture,'enrich',lambda *args:m)
    monkeypatch.setattr(r.master_render_plan,'compile',lambda *args:case.plan)
    first=REAL_CONTEXT('p','product')[3]
    m['policy']['revision']=2; m['policy']['slots'][0]['note']='after'
    m['picture_plan']['signature']='2'*64
    assert REAL_CONTEXT('p','product')[3]==first
    case.plan['segments'][1]['source_start']+=0.1
    assert REAL_CONTEXT('p','product')[3]!=first


def test_range_checks_only_requested_artifact(case,monkeypatch):
    r.start('p','product',case.signature);out=r.folder('p',case.signature[:32])
    (out/'M001-master-check.mp4').write_bytes(b'video')
    expected=service.file_hash(out/'M001-master-check.mp4')
    state=json.loads((out/'status.json').read_text(encoding='utf-8'))
    service.atomic_json(out/'status.json',state|{'status':'ready','outputs':[{'name':'M001-master-check.mp4','sha256':expected}],
        'artifact_hashes':{'M001-master-check.mp4':expected,'master-video.zip':'f'*64}})
    seen=[];original=service.file_hash
    def track(path):
        seen.append(Path(path).name); return original(path)
    monkeypatch.setattr(service,'file_hash',track)
    r.artifact('p','product',case.signature[:32],'M001-master-check.mp4')
    assert seen==['M001-master-check.mp4']


@pytest.mark.parametrize('module',['master','voiced','silent'])
def test_cancel_acquires_production_before_render_lock(case,monkeypatch,module):
    from workbench import voiced_render
    events=[]
    class Lock:
        def __init__(self,name):self.name=name
        def __enter__(self):events.append(self.name)
        def __exit__(self,*args):pass
    target={'master':r,'voiced':voiced_render,'silent':batch_render}[module]
    monkeypatch.setattr(production,'LOCK',Lock('production'))
    monkeypatch.setattr(target,'LOCK',Lock('render'))
    class Stop(Exception):pass
    def stop(*args):raise Stop()
    monkeypatch.setattr(target,'_owned' if module=='master' else 'get',stop)
    with pytest.raises(Stop):target.cancel('p','product','c'*32)
    assert events==['production','render']


def test_master_render_http_guards_and_readiness(case,monkeypatch):
    from fastapi.testclient import TestClient
    from workbench import api
    config={'allowed_hosts':['127.0.0.1','localhost'],'local_no_auth':False,'data':case.data}
    monkeypatch.setattr(api,'settings',lambda:config)
    api.app.dependency_overrides[api.current_user]=lambda:{'id':'test','role':'admin'}
    client=TestClient(api.app,base_url='http://127.0.0.1')
    url='/api/browser/production/p/master/render'; params={'product_id':'product'}
    body={'render_signature':case.signature}
    try:
        assert client.get(url,params=params).json()['readiness']['total_samples']==66240
        assert client.get(url,params={'product_id':'foreign'}).status_code==409
        assert client.post(url,params=params,json=body).status_code==403
        assert client.post(url,params=params,json=body,headers={'X-Workbench':'1','Origin':'https://foreign.test'}).status_code==403
        assert client.post(url,params=params,json=body|{'path':'untrusted'},headers={'X-Workbench':'1'}).status_code==422
        case.plan.update(can_render_review=False,blocking_reasons=['画面缺口'])
        assert client.post(url,params=params,json=body,headers={'X-Workbench':'1'}).status_code==409
        assert not (case.root/'master-renders').exists()
        api.app.dependency_overrides[api.current_user]=lambda:{'id':'reader','role':'reviewer'}
        assert client.get(url,params=params).status_code==200
        assert client.post(url,params=params,json=body,headers={'X-Workbench':'1'}).status_code==403
    finally:
        api.app.dependency_overrides.clear();client.close()



def test_master_prepare_freezes_speed_and_changes_cache_identity(case):
    first, _ = r.prepare(case.master, case.plan)
    case.plan['segments'][0]['playback_rate'] = .8
    second, _ = r.prepare(case.master, case.plan)
    assert next(iter(first)) != next(iter(second))
    assert next(iter(second.values()))['playback_rate'] == .8
    case.plan['segments'][0]['playback_rate'] = .79
    with pytest.raises(service.DomainError, match='倍率'):
        r.prepare(case.master, case.plan)


def test_real_worker_slow_reference_preserves_boundary_and_exact_frames(case):
    first, second = case.plan['segments']
    first.update(end_sample=48000, end_frame=45, playback_rate=.8)
    second.update(start_sample=48000, start_frame=45, source_end=1.77)
    r.start('p', 'product', case.signature)
    out = r.folder('p', case.signature[:32])
    batch_render_worker.main(out / 'request.json')
    assert r.get('p', 'product')['status'] == 'ready'
    request = json.loads((out / 'request.json').read_text(encoding='utf-8'))
    first_key = next(k for k, clip in request['clips'].items() if clip['start'] == 0)
    assert request['clips'][first_key]['frames'] == 45
    raw = subprocess.check_output([str(FF), '-v', 'error', '-i',
        str(case.data / 'render-cache' / (first_key + '.mp4')),
        '-vf', r'select=eq(n\,44),scale=1:1', '-frames:v', '1',
        '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'],
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), timeout=30)
    assert len(raw) == 3 and raw[1] > raw[0] * 2
    assert r.get('p', 'product')['outputs'][0]['frames'] == 63
