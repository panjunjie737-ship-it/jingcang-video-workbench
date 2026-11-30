from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import threading
import time

import pytest

from workbench import framework_intake as intake, intake_preview as preview, service
from test_workbench import context


@pytest.fixture
def source(tmp_path,monkeypatch):
    monkeypatch.setattr(service,'settings',lambda:{'data':tmp_path/'d','engine':Path('unused-test-engine')})
    identifier='a'*32;directory=intake.folder(identifier);directory.mkdir(parents=True)
    path=directory/'source.video';path.write_bytes(b'hevc-original-fixture')
    state={'id':identifier,'product_id':'product','status':'ready','sha256':service.file_hash(path),'copy':{'revision':2}}
    intake.write(state)
    monkeypatch.setattr(preview,'_probe',lambda path:{'video':{'codec_name':'hevc'},'audio':{'codec_name':'aac'},'duration':2})
    calls=[]
    def transcode(original,target,info):
        calls.append(str(target));target.write_bytes(b'h264-compatible-fixture')
    monkeypatch.setattr(preview,'_transcode',transcode)
    return identifier,directory,path,calls


def test_preview_cache_is_read_only_to_source_and_copy(source):
    identifier,directory,original,calls=source
    source_before=original.read_bytes();state_before=(directory/'state.json').read_bytes()
    output=preview.media(identifier,'product')
    assert output.name=='preview.mp4' and output!=original
    assert preview.media(identifier,'product')==output and len(calls)==1
    assert original.read_bytes()==source_before and (directory/'state.json').read_bytes()==state_before
    assert not list(output.parent.glob('*.partial.mp4'))


def test_invalid_ownership_and_identifier_cannot_trigger_transcode(source):
    identifier,directory,original,calls=source
    with pytest.raises(service.DomainError) as error:preview.media(identifier,'other-product')
    assert error.value.status==409
    with pytest.raises(service.DomainError):preview.media('../../outside','product')
    assert calls==[] and not (directory/'browser-preview').exists()


def test_damaged_or_unfinished_cache_is_rebuilt(source):
    identifier,directory,original,calls=source
    output=preview.media(identifier,'product')
    output.write_bytes(b'damaged-compatible-fixture')
    assert preview.media(identifier,'product').read_bytes()==b'h264-compatible-fixture'
    (output.parent/'preview.json').unlink()
    assert preview.media(identifier,'product')==output and len(calls)==3


@pytest.mark.parametrize('invalid',[[],None,'invalid',42])
def test_non_object_cache_metadata_is_rebuilt(source,invalid):
    identifier,directory,original,calls=source
    output=preview.media(identifier,'product')
    (output.parent/'preview.json').write_text(json.dumps(invalid),encoding='utf-8')
    assert preview.media(identifier,'product')==output and len(calls)==2


def test_new_method_or_source_sha_uses_a_new_cache(source,monkeypatch):
    identifier,directory,original,calls=source
    first=preview.media(identifier,'product')
    monkeypatch.setattr(preview,'METHOD',preview.METHOD+'-test')
    second=preview.media(identifier,'product')
    assert first!=second
    original.write_bytes(b'new-original-fixture')
    with pytest.raises(service.DomainError) as error:preview.media(identifier,'product')
    assert error.value.status==409 and len(calls)==2
    state=intake.read(identifier);intake.write(state,sha256=service.file_hash(original))
    third=preview.media(identifier,'product')
    assert third not in {first,second} and len(calls)==3
    assert first.exists() and second.exists()


def test_failed_transcode_cannot_publish_partial_or_fallback_to_original(source,monkeypatch):
    identifier,directory,original,calls=source
    def fail(original,target,info):
        target.write_bytes(b'incomplete')
        raise intake.IntakeCommandError('unsafe-tool-detail',{'category':'nonzero_exit'})
    monkeypatch.setattr(preview,'_transcode',fail)
    with pytest.raises(service.DomainError,match='兼容预览生成失败') as error:preview.media(identifier,'product')
    assert error.value.status==503
    assert not list((directory/'browser-preview').rglob('*.mp4'))
    assert original.read_bytes()==b'hevc-original-fixture'
    assert intake.read(identifier)['status']=='ready'


def test_source_changed_during_transcode_cannot_publish(source,monkeypatch):
    identifier,directory,original,calls=source
    def changed(source,target,info):
        target.write_bytes(b'valid-but-stale-preview');source.write_bytes(b'replaced-source')
    monkeypatch.setattr(preview,'_transcode',changed)
    with pytest.raises(service.DomainError,match='生成期间发生变化') as error:preview.media(identifier,'product')
    assert error.value.status==409 and not list((directory/'browser-preview').rglob('*.mp4'))


def test_same_task_concurrent_requests_transcode_only_once(source,monkeypatch):
    identifier,directory,original,calls=source
    started=threading.Event()
    def slow(source,target,info):
        calls.append(1);started.set();time.sleep(.1);target.write_bytes(b'valid-preview')
    monkeypatch.setattr(preview,'_transcode',slow)
    with ThreadPoolExecutor(max_workers=2) as workers:
        a=workers.submit(preview.media,identifier,'product');assert started.wait(2)
        b=workers.submit(preview.media,identifier,'product')
        assert a.result()==b.result()
    assert len(calls)==1


def test_media_route_preserves_range_and_prevents_old_hevc_cache(context,monkeypatch):
    client,config,actor,product=context
    identifier='b'*32;directory=intake.folder(identifier);directory.mkdir(parents=True)
    (directory/'source.video').write_bytes(b'original-hevc')
    intake.write({'id':identifier,'product_id':product,'status':'ready'})
    compatible=directory/'ready.mp4';compatible.write_bytes(b'0123456789compatible')
    def artifact(i,p):
        intake.read(i,p)
        return compatible
    monkeypatch.setattr(preview,'media',artifact)
    route=f'/api/browser/intake/{identifier}/media?product_id={product}'
    response=client.get(route,headers={'Range':'bytes=2-5'})
    assert response.status_code==206 and response.content==b'2345'
    assert response.headers['content-type']=='video/mp4'
    assert response.headers['cache-control']=='no-store'
    assert response.headers['content-range']=='bytes 2-5/20'
    assert client.get(route,headers={'Range':'bytes=999-'}).status_code==416
    assert client.get(route.replace(product,'other-product')).status_code==409
    client.cookies.clear();assert client.get(route).status_code==401


def test_encoder_contract_copies_compatible_audio_without_trimming(monkeypatch,tmp_path):
    monkeypatch.setattr(service,'settings',lambda:{'engine':tmp_path})
    commands=[]
    monkeypatch.setattr(intake,'command',lambda args,*a,**kw:commands.append([str(x) for x in args]))
    expected={'video':{'codec_name':'h264','pix_fmt':'yuv420p'},'audio':{'codec_name':'aac'},'duration':2}
    monkeypatch.setattr(preview,'_probe',lambda path:expected)
    preview._transcode(tmp_path/'source.video',tmp_path/'out.mp4',{'video':{},'audio':{'codec_name':'aac','profile':'LC'},'duration':2})
    encode,decode=commands
    assert encode[encode.index('-c:a')+1]=='copy'
    assert '-shortest' not in encode and '-t' not in encode and '-r' not in encode and '-ar' not in encode
    assert encode[encode.index('-pix_fmt')+1]=='yuv420p'
    assert encode[encode.index('-movflags')+1]=='+faststart'
    assert '-xerror' in decode


def test_encoder_rejects_wrong_codec_or_duration(monkeypatch,tmp_path):
    monkeypatch.setattr(service,'settings',lambda:{'engine':tmp_path})
    monkeypatch.setattr(intake,'command',lambda *a,**kw:'')
    monkeypatch.setattr(preview,'_probe',lambda path:{'video':{'codec_name':'hevc','pix_fmt':'yuv420p10le'},'audio':{'codec_name':'aac'},'duration':1})
    with pytest.raises(service.DomainError,match='校验未通过'):
        preview._transcode(tmp_path/'source.video',tmp_path/'out.mp4',{'audio':{'codec_name':'aac','profile':'LC'},'duration':2})


@pytest.mark.parametrize('change,expected',[
    ({'video':{'nb_frames':'59'}},'帧数'),
    ({'audio':{'duration':'1.5'}},'原声时长'),
    ({'audio':{'start_time':'0.4'}},'音画时间'),
])
def test_encoder_rejects_dropped_frames_audio_truncation_or_drift(monkeypatch,tmp_path,change,expected):
    monkeypatch.setattr(service,'settings',lambda:{'engine':tmp_path})
    monkeypatch.setattr(intake,'command',lambda *args,**kw:'')
    original={'video':{'codec_name':'hevc','nb_frames':'60','start_time':'0'},
              'audio':{'codec_name':'aac','profile':'LC','duration':'2','start_time':'0'},'duration':2}
    result={'video':original['video']|{'codec_name':'h264','pix_fmt':'yuv420p'},'audio':dict(original['audio']),'duration':2}
    for key,value in change.items():result[key].update(value)
    monkeypatch.setattr(preview,'_probe',lambda path:result)
    with pytest.raises(service.DomainError,match=expected):preview._transcode(tmp_path/'source.video',tmp_path/'output.mp4',original)


def test_real_ffmpeg_derivative_keeps_aac_packets_timing_and_frames(tmp_path,monkeypatch):
    engine=Path(r'F:\视频素材\素材库引擎');ff=engine/'tools/ffmpeg/bin/ffmpeg.exe';probe=ff.with_name('ffprobe.exe')
    if not ff.is_file():pytest.skip('Local FFmpeg unavailable')
    monkeypatch.setattr(service,'settings',lambda:{'data':tmp_path/'d','engine':engine})
    identifier='c'*32;directory=intake.folder(identifier);directory.mkdir(parents=True)
    source=directory/'source.video'
    subprocess.run([str(ff),'-v','error','-nostdin','-y','-f','lavfi','-i','testsrc2=size=108x192:rate=30',
                    '-f','lavfi','-i','sine=frequency=440:sample_rate=44100','-t','1.2',
                    '-c:v','libx265','-x265-params','pools=1:frame-threads=1:log-level=error','-pix_fmt','yuv420p10le',
                    '-c:a','aac','-b:a','96k','-f','mp4',str(source)],check=True,capture_output=True,timeout=60)
    original=source.read_bytes();intake.write({'id':identifier,'product_id':'product','status':'ready','sha256':service.file_hash(source)})
    before=(directory/'state.json').read_bytes()
    output=preview.media(identifier,'product')
    def info(path):
        return json.loads(subprocess.check_output([str(probe),'-v','error','-show_streams','-of','json',str(path)],timeout=20))
    old=info(source);new=info(output)
    assert new['streams'][0]['codec_name']=='h264' and new['streams'][0]['pix_fmt']=='yuv420p'
    assert old['streams'][0]['nb_frames']==new['streams'][0]['nb_frames']=='36'
    assert abs(float(new['streams'][0]['duration'])-float(old['streams'][0]['duration']))<.001
    def packets(path):
        data=subprocess.check_output([str(probe),'-v','error','-select_streams','a:0','-show_packets',
            '-show_entries','packet=pts,dts,duration,data_hash','-show_data_hash','sha256','-of','json',str(path)],timeout=20)
        return json.loads(data)['packets']
    assert packets(source)==packets(output)
    assert source.read_bytes()==original and (directory/'state.json').read_bytes()==before
    content=output.read_bytes();assert content.index(b'moov')<content.index(b'mdat')
    assert preview.media(identifier,'product')==output
