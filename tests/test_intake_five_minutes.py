import json
from pathlib import Path

import pytest

from workbench import framework_intake as intake, service
from test_framework_intake_failures import isolated, asr_cache


@pytest.mark.parametrize('duration,success',[(120,True),(192.145011,True),(300,True),(300.001,False)])
def test_five_minute_boundary_and_real_eye_video(isolated,monkeypatch,duration,success):
    state,directory,transitions=isolated
    source=directory/'source.video';source.write_bytes(b'valid-media')
    asr_cache(directory)
    intake.write(state,sha256=service.file_hash(source),bytes=source.stat().st_size)
    monkeypatch.setattr(intake,'command',lambda *a,**kw:json.dumps({'format':{'duration':duration},'streams':[{'codec_type':'audio'},{'codec_type':'video'}]}))
    intake.run(state['id']);saved=intake.read(state['id'])
    if success:assert saved['duration']==duration
    assert saved['status']==('ready' if success else 'failed')
    assert bool(transitions)==success
    if not success:
        assert '300 秒' in saved['message'] and saved['failure_stage']=='probing'
        assert json.loads((directory/'failure.txt').read_text(encoding='utf-8'))['diagnostic']['duration_seconds']==duration


def test_download_receipt_reuses_only_complete_unchanged_file(isolated,monkeypatch):
    state,directory,_=isolated;calls=[]
    def download(args,*a,**kw):
        calls.append(args);target=Path(args[-1])/'movie.mp4';target.write_bytes(b'complete')
        return ''
    monkeypatch.setattr(intake,'command',download)
    first=intake._download_source(state,directory)
    assert intake._download_source(state,directory)==first and len(calls)==1
    first.write_bytes(b'damaged!')
    second=intake._download_source(state,directory)
    assert second!=first and len(calls)==2
    state['source_url']='https://www.tiktok.com/video/2'
    assert intake._download_source(state,directory)!=second and len(calls)==3


def test_download_receipt_cannot_reference_file_outside_task(isolated,monkeypatch,tmp_path):
    state,directory,_=isolated
    outside=tmp_path/'outside.mp4';outside.write_bytes(b'outside')
    downloads=directory/'download';downloads.mkdir()
    service.atomic_json(downloads/'completed.json',{'file':str(outside),'url_hash':intake.hashlib.sha256(state['source_url'].encode()).hexdigest(),'bytes':outside.stat().st_size,'sha256':service.file_hash(outside)})
    calls=[]
    def download(args,*a,**kw):
        calls.append(args);(Path(args[-1])/'new.mp4').write_bytes(b'new')
        return ''
    monkeypatch.setattr(intake,'command',download)
    assert intake._download_source(state,directory)!=outside and len(calls)==1


@pytest.mark.parametrize('invalid_cache',[None,'{broken','{"transcription":[]}'])
def test_long_asr_has_scaled_deadline_and_atomic_validated_checkpoint(isolated,monkeypatch,invalid_cache):
    state,directory,transitions=isolated
    source=directory/'source.video';source.write_bytes(b'valid-media')
    intake.write(state,sha256=service.file_hash(source),bytes=source.stat().st_size)
    if invalid_cache is not None:(directory/'asr.json').write_text(invalid_cache,encoding='utf-8')
    calls=[]
    def command(args,timeout=180,*,stage='media'):
        calls.append((stage,timeout))
        if stage=='probe':return json.dumps({'format':{'duration':'300'},'streams':[{'codec_type':'audio'},{'codec_type':'video'}]})
        if stage=='transcribe':
            target=Path(args[args.index('-of')+1]).parent
            asr_cache(target)
            for ext in ('srt','txt'):(target/('asr.'+ext)).write_text('测试口播',encoding='utf-8')
        return ''
    monkeypatch.setattr(intake,'command',command)
    intake.run(state['id'])
    assert ('transcribe',2250) in calls and len(transitions)==1
    assert intake.read(state['id'])['status']=='ready'
    assert json.loads((directory/'asr.json').read_text(encoding='utf-8'))['transcription']
    if invalid_cache is not None:assert len(list(directory.glob('asr.invalid-*.json')))==1


def test_audio_is_loudness_normalized_before_local_asr(isolated,monkeypatch):
    state,directory,transitions=isolated
    source=directory/'source.video';source.write_bytes(b'valid-media')
    intake.write(state,sha256=service.file_hash(source),bytes=source.stat().st_size)
    calls=[]
    def command(args,timeout=180,*,stage='media'):
        calls.append((stage,[str(value) for value in args]))
        if stage=='probe':
            return json.dumps({'format':{'duration':'5'},'streams':[{'codec_type':'audio'},{'codec_type':'video'}]})
        if stage=='transcribe':
            target=Path(args[args.index('-of')+1]).parent
            asr_cache(target)
            for ext in ('srt','txt'):(target/('asr.'+ext)).write_text('测试口播',encoding='utf-8')
        return ''
    monkeypatch.setattr(intake,'command',command)
    intake.run(state['id'])
    audio=next(args for stage,args in calls if stage=='audio')
    assert '-af' in audio and any('loudnorm=' in value for value in audio)
    assert intake.read(state['id'])['status']=='ready' and len(transitions)==1


def test_transcribe_failure_reports_correct_stage_and_keeps_source(isolated,monkeypatch):
    state,directory,_=isolated
    source=directory/'source.video';source.write_bytes(b'valid-media')
    intake.write(state,sha256=service.file_hash(source),bytes=source.stat().st_size)
    def command(args,timeout=180,*,stage='media'):
        if stage=='probe':return json.dumps({'format':{'duration':'192'},'streams':[{'codec_type':'audio'},{'codec_type':'video'}]})
        if stage=='transcribe':raise intake.IntakeCommandError('口播识别超时',{'stage':'transcribe','category':'timeout'})
        return ''
    monkeypatch.setattr(intake,'command',command)
    intake.run(state['id'])
    assert intake.read(state['id'])['failure_stage']=='transcribing'
    assert source.read_bytes()==b'valid-media' and not (directory/'asr.json').exists()


def test_intake_history_exposes_current_copy_stage_without_mutating_state(isolated):
    state,directory,_=isolated
    intake.write(state,status='ready',copy_operation={'status':'failed','message':'回译服务暂时不可用，请重试'})
    before=(directory/'state.json').read_bytes()
    summary=intake.listing('product')[0]
    assert summary['message']=='回译服务暂时不可用，请重试' and summary['copy_status']=='failed'
    assert (directory/'state.json').read_bytes()==before


def test_changed_source_cannot_overwrite_saved_duration_or_copy(isolated,monkeypatch):
    state,directory,_=isolated
    source=directory/'source.video';source.write_bytes(b'damaged-original')
    candidate=directory/'replacement.mp4';candidate.write_bytes(b'different-video')
    original_copy={'lines':[{'original':'人工已确认'}]}
    intake.write(state,duration=24,sha256='f'*64,bytes=source.stat().st_size,copy=original_copy)
    monkeypatch.setattr(intake,'_download_source',lambda *_:candidate)
    monkeypatch.setattr(intake,'command',lambda *a,**kw:json.dumps({'format':{'duration':192},'streams':[{'codec_type':'video'},{'codec_type':'audio'}]}))
    intake.run(state['id']);saved=intake.read(state['id'])
    assert saved['status']=='failed' and saved['duration']==24 and saved['copy']==original_copy


def test_invalid_asr_language_is_not_a_completed_checkpoint(tmp_path):
    asr_cache(tmp_path)
    raw=json.loads((tmp_path/'asr.json').read_text(encoding='utf-8'))
    raw.pop('result');service.atomic_json(tmp_path/'asr.json',raw)
    with pytest.raises(service.DomainError):intake.read_asr(tmp_path/'asr.json',10)


def test_bad_asr_does_not_overwrite_manually_edited_copy(isolated,monkeypatch):
    state,directory,_=isolated
    source=directory/'source.video';source.write_bytes(b'valid')
    asr_file=directory/'asr.json';asr_file.write_text('{broken',encoding='utf-8')
    copy={'lines':[{'original':'已人工校对'}]}
    intake.write(state,sha256=service.file_hash(source),bytes=source.stat().st_size,copy=copy)
    stages=[]
    def command(*args,**kwargs):
        stages.append(kwargs['stage'])
        return json.dumps({'format':{'duration':'192'},'streams':[{'codec_type':'audio'},{'codec_type':'video'}]})
    monkeypatch.setattr(intake,'command',command)
    intake.run(state['id'])
    assert stages==['probe'] and intake.read(state['id'])['copy']==copy
    assert asr_file.read_text(encoding='utf-8')=='{broken'
