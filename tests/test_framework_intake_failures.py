import json
from pathlib import Path
import subprocess
import traceback

import pytest

from workbench import copy_workflow, framework_intake as intake, service


SECRET='not-a-real-test-secret'
SENSITIVE='https://www.tiktok.com/video/1?token='+SECRET


@pytest.fixture
def isolated(tmp_path,monkeypatch):
    monkeypatch.setattr(service,'settings',lambda:{'data':tmp_path/'data','source_roots':[str(tmp_path)]})
    monkeypatch.setattr(intake,'start',lambda identifier:None)
    monkeypatch.setattr(intake.tempfile,'gettempdir',lambda:str(tmp_path))
    legacy=tmp_path/'legacy';(legacy/'models').mkdir(parents=True)
    (legacy/'models/ggml-small.bin').write_bytes(b'not-a-real-model')
    monkeypatch.setattr(intake,'LEGACY',legacy)
    transitions=[]
    monkeypatch.setattr(copy_workflow,'begin',lambda *args:transitions.append(args))
    identifier='a'*32;directory=intake.folder(identifier);directory.mkdir(parents=True)
    state={'id':identifier,'product_id':'product','kind':'url','source_url':SENSITIVE,'source_path':'','status':'queued','revision':0,'history':[],'name':'链接视频'}
    intake.write(state)
    return state,directory,transitions


@pytest.mark.parametrize('output_stream',['stdout','stderr'])
def test_meow_login_failure_is_specific_without_echoing_output(monkeypatch,output_stream):
    output={output_stream:('Not logged in. Please log in via the MeowLoad desktop app. '+SENSITIVE+' C:\\private\\file.mp4').encode()}
    result=subprocess.CompletedProcess([],1,stdout=output.get('stdout',b''),stderr=output.get('stderr',b''))
    monkeypatch.setattr(intake.subprocess,'run',lambda *args,**kw:result)
    with pytest.raises(intake.IntakeCommandError,match='MeowLoad 尚未登录') as raised:
        intake.command([r'G:\MeowLoad\bin\meowload.exe','download',SENSITIVE],stage='download')
    error=raised.value
    assert error.diagnostic=={'stage':'download','tool':'meowload','category':'nonzero_exit','returncode':1,'reason':'login_required'}
    assert SECRET not in str(error) and 'private' not in str(error)


@pytest.mark.parametrize('exception,category',[
    (subprocess.TimeoutExpired(['bad',SENSITIVE],1,output=SECRET.encode(),stderr=SECRET.encode()),'timeout'),
    (FileNotFoundError('C:\\private\\'+SECRET),'tool_missing'),
    (PermissionError('C:\\private\\'+SECRET),'start_failed'),
])
def test_command_exception_chain_and_failure_file_are_safe(isolated,monkeypatch,exception,category):
    state,directory,_=isolated
    def fail(*args,**kwargs):raise exception
    monkeypatch.setattr(intake.subprocess,'run',fail)
    with pytest.raises(intake.IntakeCommandError) as raised:
        intake.command([r'G:\MeowLoad\bin\meowload.exe',SENSITIVE],stage='download')
    assert raised.value.__suppress_context__ is True
    rendered=''.join(traceback.format_exception(raised.value))
    assert SECRET not in rendered and SENSITIVE not in rendered
    intake.run(state['id'])
    failure=(directory/'failure.txt').read_text(encoding='utf-8')
    assert json.loads(failure)['diagnostic']['category']==category
    assert SECRET not in failure and 'private' not in failure and 'G:\\' not in failure
    assert intake.read(state['id'])['status']=='failed'
    assert not (directory/'source.video').exists()


def test_nonzero_media_failure_has_correct_stage_without_raw_details(monkeypatch):
    monkeypatch.setattr(intake.subprocess,'run',lambda *args,**kw:subprocess.CompletedProcess([],7,b'',SENSITIVE.encode()))
    with pytest.raises(intake.IntakeCommandError,match='视频信息读取未完成') as raised:
        intake.command(['ffprobe.exe',SENSITIVE],stage='probe')
    assert raised.value.diagnostic['returncode']==7
    assert SECRET not in str(raised.value)


def test_whisper_model_prefers_engine_medium_and_falls_back_to_legacy_small(tmp_path,monkeypatch):
    engine=tmp_path/'engine';(engine/'models').mkdir(parents=True)
    legacy=tmp_path/'legacy';(legacy/'models').mkdir(parents=True)
    small=legacy/'models/ggml-small.bin';small.write_bytes(b'small')
    monkeypatch.setattr(service,'settings',lambda:{'engine':engine})
    monkeypatch.setattr(intake,'LEGACY',legacy)
    monkeypatch.delenv('MATERIAL_WHISPER_MODEL',raising=False)

    assert intake.whisper_model()==small
    medium=engine/'models/ggml-medium.bin';medium.write_bytes(b'medium')
    assert intake.whisper_model()==medium


def test_explicit_whisper_model_must_exist(tmp_path,monkeypatch):
    missing=tmp_path/'missing-model.bin'
    monkeypatch.setenv('MATERIAL_WHISPER_MODEL',str(missing))

    with pytest.raises(service.DomainError,match='Whisper'):
        intake.whisper_model()


def test_download_attempts_never_reuse_failed_partial_files(isolated,monkeypatch):
    state,directory,_=isolated;attempts=[]
    def download(args,timeout=180,*,stage='media'):
        assert stage=='download'
        target=Path(args[-1]);attempts.append(target)
        (target/'movie.mp4').write_bytes(b'partial' if len(attempts)==1 else b'complete')
        if len(attempts)==1:raise intake.IntakeCommandError('视频链接下载未完成',{'stage':'download','category':'nonzero_exit'})
        return ''
    monkeypatch.setattr(intake,'command',download)
    with pytest.raises(intake.IntakeCommandError):intake._download_source(state,directory)
    result=intake._download_source(state,directory)
    assert len(attempts)==2 and attempts[0]!=attempts[1]
    assert result.read_bytes()==b'complete'
    assert (attempts[0]/'movie.mp4').read_bytes()==b'partial'
    assert not (directory/'source.video').exists()


def asr_cache(directory):
    (directory/'asr.json').write_text(json.dumps({'result':{'language':'zh'},'transcription':[{'text':'完整的测试口播文案','offsets':{'from':0,'to':2000}}]}),encoding='utf-8')


def test_bad_download_probe_never_replaces_old_source_then_retry_commits(isolated,monkeypatch):
    state,directory,transitions=isolated
    old=directory/'source.video';old.write_bytes(b'old-interrupted-copy')
    candidate=directory/'download.mp4';candidate.write_bytes(b'new-complete-copy')
    monkeypatch.setattr(intake,'_download_source',lambda *_:candidate)
    probes=[]
    def probe(args,timeout=180,*,stage='media'):
        probes.append(stage)
        assert stage=='probe'
        assert old.read_bytes()==b'old-interrupted-copy'
        assert Path(args[-1]).name=='source.video.part'
        if len(probes)==1:raise intake.IntakeCommandError('视频信息读取未完成',{'stage':'probe','category':'nonzero_exit'})
        return json.dumps({'format':{'duration':'2'},'streams':[{'codec_type':'audio'},{'codec_type':'video'}]})
    monkeypatch.setattr(intake,'command',probe)
    intake.run(state['id'])
    assert intake.read(state['id'])['status']=='failed'
    assert old.read_bytes()==b'old-interrupted-copy'
    assert not (directory/'source.video.part').exists()
    asr_cache(directory)
    cached=intake.read(state['id']);intake.write(cached,sha256=service.file_hash(candidate),bytes=candidate.stat().st_size)
    intake.retry(state['id'],'product');intake.run(state['id'])
    assert old.read_bytes()==b'new-complete-copy'
    assert intake.read(state['id'])['status']=='ready'
    assert len(transitions)==1
    assert not (directory/'source.video.part').exists()


def test_interrupted_copy_is_never_committed_and_staging_is_cleaned(isolated,monkeypatch):
    state,directory,_=isolated
    candidate=directory/'download.mp4';candidate.write_bytes(b'complete')
    monkeypatch.setattr(intake,'_download_source',lambda *_:candidate)
    def broken_copy(src,dst):
        Path(dst).write_bytes(b'incomplete')
        raise OSError(SECRET)
    monkeypatch.setattr(intake.shutil,'copyfile',broken_copy)
    intake.run(state['id'])
    assert intake.read(state['id'])['status']=='failed'
    assert not (directory/'source.video').exists()
    assert not (directory/'source.video.part').exists()
    assert SECRET not in (directory/'failure.txt').read_text(encoding='utf-8')


def test_valid_source_and_asr_are_reused_after_downstream_failure(isolated,monkeypatch):
    state,directory,transitions=isolated
    source=directory/'source.video';source.write_bytes(b'valid-source')
    asr_cache(directory);asr_before=(directory/'asr.json').read_bytes()
    (intake.LEGACY/'models/ggml-small.bin').unlink()
    intake.write(state,sha256=service.file_hash(source),bytes=source.stat().st_size,status='failed')
    monkeypatch.setattr(intake,'_download_source',lambda *_:pytest.fail('valid source must not download again'))
    stages=[]
    def probe(args,timeout=180,*,stage='media'):
        stages.append(stage)
        assert stage=='probe'
        return json.dumps({'format':{'duration':'2'},'streams':[{'codec_type':'audio'},{'codec_type':'video'}]})
    monkeypatch.setattr(intake,'command',probe)
    intake.retry(state['id'],'product');intake.run(state['id'])
    assert stages==['probe'] and len(transitions)==1
    assert (directory/'asr.json').read_bytes()==asr_before
    assert intake.read(state['id'])['status']=='ready'


def test_changed_download_cannot_reuse_asr_from_previous_source(isolated,monkeypatch):
    state,directory,transitions=isolated
    source=directory/'source.video';source.write_bytes(b'damaged-original')
    candidate=directory/'download.mp4';candidate.write_bytes(b'different-video')
    asr_cache(directory);asr_before=(directory/'asr.json').read_bytes()
    intake.write(state,sha256='b'*64,bytes=source.stat().st_size)
    monkeypatch.setattr(intake,'_download_source',lambda *_:candidate)
    monkeypatch.setattr(intake,'command',lambda *args,**kwargs:json.dumps({'format':{'duration':'2'},'streams':[{'codec_type':'audio'},{'codec_type':'video'}]}))
    intake.run(state['id'])
    saved=intake.read(state['id'])
    assert saved['status']=='failed' and '转写来源不一致' in saved['message']
    assert source.read_bytes()==b'damaged-original'
    assert (directory/'asr.json').read_bytes()==asr_before and transitions==[]


def test_changed_source_cannot_rebind_edited_copy_when_asr_is_missing(isolated,monkeypatch):
    state,directory,transitions=isolated
    source=directory/'source.video';source.write_bytes(b'keep-original')
    candidate=directory/'download.mp4';candidate.write_bytes(b'different-video')
    edited={'rows':[{'original':'人工修改的原文'}]}
    intake.write(state,sha256='b'*64,bytes=source.stat().st_size,copy=edited)
    monkeypatch.setattr(intake,'_download_source',lambda *_:candidate)
    monkeypatch.setattr(intake,'command',lambda *args,**kwargs:json.dumps({'format':{'duration':'2'},'streams':[{'codec_type':'audio'},{'codec_type':'video'}]}))
    intake.run(state['id'])
    saved=intake.read(state['id'])
    assert saved['status']=='failed' and saved['copy']==edited
    assert source.read_bytes()==b'keep-original' and transitions==[]


def test_cleanup_file_lock_does_not_override_original_failure(isolated,monkeypatch):
    state,directory,_=isolated
    original_unlink=Path.unlink
    def locked(path,*args,**kwargs):
        if path.name=='source.video.part':raise PermissionError('temporary test file lock')
        return original_unlink(path,*args,**kwargs)
    monkeypatch.setattr(Path,'unlink',locked)
    def unavailable(*args):
        raise intake.IntakeCommandError('MeowLoad 尚未登录',{'stage':'download','category':'nonzero_exit','reason':'login_required'})
    monkeypatch.setattr(intake,'_download_source',unavailable)
    intake.run(state['id'])
    saved=intake.read(state['id'])
    assert saved['status']=='failed' and saved['message']=='MeowLoad 尚未登录'
    assert json.loads((directory/'failure.txt').read_text(encoding='utf-8'))['diagnostic']['reason']=='login_required'
