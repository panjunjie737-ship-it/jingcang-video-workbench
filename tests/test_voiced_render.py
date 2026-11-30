import json, math, shutil, subprocess, wave, zipfile
from pathlib import Path
import pytest
from workbench import service, production, batch_plans, batch_render, audio_timeline, voiced_render as r, batch_render_worker as w

ENGINE=Path(r'F:\视频素材\素材库引擎')
FF=ENGINE/'tools/ffmpeg/bin/ffmpeg.exe'

def runff(*args):
    subprocess.run([str(FF),'-hide_banner','-loglevel','error','-nostdin','-y',*args],check=True,capture_output=True,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),timeout=30)

@pytest.fixture
def fixture(tmp_path,monkeypatch):
    from workbench import voiced_batches
    identifier='production';product='product';batch_id='a'*32
    root=tmp_path/'data';audio=root/'production'/identifier;audio.mkdir(parents=True)
    monkeypatch.setattr(service,'settings',lambda:{'data':root,'engine':ENGINE})
    monkeypatch.setattr(production,'root',lambda:root/'production')
    monkeypatch.setattr(production,'folder',lambda name:root/'production'/name)
    total=34240;frames=math.ceil(total*30/32000)
    for name in ('voiceover.wav','segment.wav'):
        with wave.open(str(audio/name),'wb') as out:
            out.setnchannels(1);out.setsampwidth(2);out.setframerate(32000)
            import struct
            out.writeframes(b''.join(struct.pack('<h',int(8000*math.sin(i*2*math.pi*440/32000))) for i in range(total)))
    for lang,text in [('th','สวัสดีค่ะ ทดสอบภาษาไทย'),('zh','你好，这是泰语测试')]:
        (audio/(lang+'.srt')).write_text(f'1\n00:00:00,000 --> 00:00:01,070\n{text}\n\n',encoding='utf-8')
    slots=[{'id':'S001','speaker':'A','zh':'你好，这是泰语测试','th':'สวัสดีค่ะ ทดสอบภาษาไทย','start':0,'end':total/32000,'start_sample':0,'end_sample':total,'start_frame':0,'end_frame':frames,'voice':'segment.wav','voice_sha256':service.file_hash(audio/'segment.wav')}]
    project={'total_samples':total,'slots':slots,'audio_sha256':service.file_hash(audio/'voiceover.wav'),'subtitle_hashes':{lang:service.file_hash(audio/(lang+'.srt')) for lang in ('zh','th')}}
    service.atomic_json(audio/'production-project.json',project)
    src=root/'source.mp4'
    if FF.is_file():runff('-f','lavfi','-i','color=c=blue:s=160x240:r=30:d=2','-f','lavfi','-i','sine=frequency=1000:duration=2','-c:v','libx264','-preset','ultrafast','-c:a','aac',str(src))
    else:src.write_bytes(b'fixture')
    asset={'id':'asset','sha256':service.file_hash(src),'path':str(src),'actual_duration':2}
    batch={'id':batch_id,'stale':False,'actual_count':2,'variants':[{'id':f'V{i:03}','frames':frames,'clips':[{'slot_id':'S001','asset_id':'asset','start':0,'end':frames/30,'frames':frames,'timeline_start_frame':0,'timeline_end_frame':frames}]} for i in (1,2)],'total_samples':total,'audio_signature':'signature','slots':slots,'pending_assets':1,'warnings':['待审核']}
    def get(i,p,b):
        if p!=product:raise service.DomainError('归属错误',409)
        return batch
    monkeypatch.setattr(voiced_batches,'get',get)
    def read(i,p):
        if p!=product:raise service.DomainError('归属错误',409)
        return {'id':identifier,'product_id':product}
    monkeypatch.setattr(production,'read',read)
    service.atomic_json(voiced_batches.folder(identifier)/(batch_id+'.json'),{'production_id':identifier,'product_id':product})
    monkeypatch.setattr(batch_plans,'inspect',lambda *a:({}, {'asset':asset},None,None,None))
    monkeypatch.setattr(audio_timeline,'load',lambda *a:({},audio,project,'signature'))
    from types import SimpleNamespace
    monkeypatch.setattr(r,'threading',SimpleNamespace(Thread=lambda **kwargs:SimpleNamespace(start=lambda:None)))
    return (identifier,product,batch_id),batch,asset,root,audio

def test_prepare_exact_frames_and_reject_truncated_source(fixture):
    args,batch,asset,*_=fixture
    clips,variants=r.prepare(batch,{'asset':asset})
    assert len(clips)==1 and variants[0]['frames']==33
    assert next(iter(clips))==batch_plans.digest([batch_render.METHOD,asset['sha256'],0,33])
    batch['variants'][0]['clips'][0]['timeline_end_frame']=32
    with pytest.raises(service.DomainError,match='不连续'):r.prepare(batch,{'asset':asset})

def test_start_frozen_audio_stale_ownership_and_shared_activity(fixture):
    args,batch,asset,root,audio=fixture
    font=r.thai_font();assert font['name']=='Leelawadee UI'
    original=(audio/'voiceover.wav').read_bytes()
    started=r.start(*args);assert started['status']=='running' and not started['final_video'] and started['pending_assets']==1
    frozen=r.folder(args[0],args[2]);assert (frozen/'voiceover.wav').read_bytes()==original and (frozen/'segment.wav').is_file()
    assert r.start(*args)['run_id']==started['run_id']
    with pytest.raises(service.DomainError):r.get(args[0],'foreign',args[2])
    assert r.cancel(*args)['status']=='cancelling'
    r.recover();assert r.get(*args)['status']=='failed'
    batch['stale']=True
    with pytest.raises(service.DomainError,match='过期'):r.start(*args)
    batch['stale']=False
    active=root/'production'/'other'/'batch-renders'/('b'*32)/'status.json'
    service.atomic_json(active,{'status':'running'})
    with pytest.raises(service.DomainError,match='已有批次'):r.start(*args)
    assert (audio/'voiceover.wav').read_bytes()==original

def test_worker_real_ffmpeg_audio_captions_retry_and_integrity(fixture):
    if not FF.is_file():pytest.skip('FFmpeg fixture requires local engine')
    args,batch,asset,root,audio=fixture
    r.start(*args);out=r.folder(args[0],args[2]);request=out/'request.json'
    w.main(request)
    result=r.get(*args);assert result['status']=='ready' and result['done']==2
    assert all(item['frames']==33 and item['audio_codec']=='aac' and abs(item['audio_duration']-1.07)<.04 for item in result['outputs'])
    assert len(result['artifact_hashes'])>=9
    with zipfile.ZipFile(r.artifact(*args,'voiced-videos.zip')) as bundle:
        assert {'voiceover.wav','zh.srt','th.srt','production-project.json','segment.wav','manifest.json'}<=set(bundle.namelist())
        assert len([name for name in bundle.namelist() if name.startswith('clips/')])==1
        assert bundle.read('voiceover.wav')==(audio/'voiceover.wav').read_bytes()
        assert bundle.read('th.srt')==(audio/'th.srt').read_bytes()
    manifest=json.loads((out/'manifest.json').read_text(encoding='utf-8'))
    assert manifest['pending_assets']==1 and manifest['audio']['total_samples']==34240 and manifest['subtitles']['burned']=='th'
    assert 'ภาษาไทย' in (out/'captions.ass').read_text(encoding='utf-8')
    # White pixels near the bottom prove captions were burned, not only packaged.
    raw=subprocess.check_output([str(FF),'-hide_banner','-loglevel','error','-ss','0.5','-i',str(out/result['outputs'][0]['name']),'-vf','crop=720:400:0:880,format=gray','-frames:v','1','-f','rawvideo','-'],creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),timeout=30)
    assert sum(value>220 for value in raw)>100
    old=[item['sha256'] for item in result['outputs']]
    (out/'voiced-videos.zip').unlink();assert r.get(*args)['status']=='failed'
    r.start(*args);w.main(request);recovered=r.get(*args)
    assert recovered['status']=='ready' and recovered['cache_hits']==1
    assert [item['sha256'] for item in recovered['outputs']]==old
    (out/recovered['outputs'][0]['name']).write_bytes(b'changed')
    assert r.get(*args)['status']=='failed'
    with pytest.raises(service.DomainError):r.artifact(*args,recovered['outputs'][0]['name'])
    with pytest.raises(service.DomainError):r.artifact(*args,'../state.json')

def test_cancel_and_changed_frozen_audio_never_finish(fixture):
    args,*_=fixture;r.start(*args);out=r.folder(args[0],args[2]);r.cancel(*args)
    w.main(out/'request.json');assert r.get(*args)['status']=='cancelled'
    r.start(*args);(out/'th.srt').write_text('changed',encoding='utf-8')
    with pytest.raises(RuntimeError,match='changed'):w.main(out/'request.json')
    assert r.get(*args)['status']!='ready'


@pytest.mark.parametrize('active_kind',['batch-renders','voiced-renders','master-renders'])
@pytest.mark.parametrize('active_state',['running','cancelling'])
def test_silent_start_observes_all_active_renderers(fixture,monkeypatch,active_kind,active_state):
    args,batch,asset,root,audio=fixture
    monkeypatch.setattr(batch_plans,'get',lambda *unused:batch)
    active=root/'production'/'other'/active_kind/('b'*32)/'status.json'
    service.atomic_json(active,{'status':active_state})
    with pytest.raises(service.DomainError,match='已有批次'):batch_render.start(*args)
    assert not (batch_render.folder(args[0],args[2])/'request.json').exists()
    assert not (r.folder(args[0],args[2])/'request.json').exists()


def test_silent_start_can_resume_after_voiced_render_finishes(fixture,monkeypatch):
    args,batch,asset,root,audio=fixture
    monkeypatch.setattr(batch_plans,'get',lambda *unused:batch)
    from types import SimpleNamespace
    monkeypatch.setattr(batch_render,'threading',SimpleNamespace(Thread=lambda **kwargs:SimpleNamespace(start=lambda:None)))
    active=root/'production'/'other'/'voiced-renders'/('b'*32)/'status.json'
    service.atomic_json(active,{'status':'ready'})
    state=batch_render.start(*args)
    assert state['status']=='running' and state['kind']=='silent_picture_check'
    assert r.LOCK is batch_render.LOCK
