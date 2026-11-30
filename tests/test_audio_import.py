import copy
import io
import json
import wave
import zipfile
import pytest
from test_workbench import context, PASSWORD
from test_production import saved
from workbench import audio_import as a, audio_timeline as t, production, service, minimax_audio

def wave_bytes(frames=4000,rate=16000):
    result=io.BytesIO()
    with wave.open(result,'wb') as w:
        w.setparams((1,2,rate,0,'NONE','not compressed'));w.writeframes(b'\x00\x01'*frames)
    return result.getvalue()

def uploaded(context,monkeypatch,count=3):
    body=saved(monkeypatch,count);args=(body['request_id'],body['product_id'])
    info=a.current(*args);payloads=[wave_bytes(4000+i*1200) for i in range(count)]
    task=a.begin(*args,{'identity':info['identity'],'voice_revision':info['voice_revision'],
        'files':[{'slot_id':f'S{i:03d}','name':f'S{i:03d}.wav','size':len(data)} for i,data in enumerate(payloads,1)]})
    for i,data in enumerate(payloads,1):a.chunk(*args,task['id'],f'S{i:03d}',0,data)
    return body,args,task,payloads

def run_sync(args,task,monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(a.threading.Thread,'start',lambda self:None)
        a.finish(*args,task['id'])
    a.run(*args,task['id'])

def test_import_actual_samples_zip_scripts_and_no_api(context,monkeypatch):
    body,args,task,data=uploaded(context,monkeypatch)
    before=production.read(*args);monkeypatch.setattr(minimax_audio,'request',lambda *a:pytest.fail('paid API'))
    run_sync(args,task,monkeypatch)
    state=production.read(*args);assert state['stage']=='audio_ready'
    assert before['voices']==state['voices'] and before['document']==state['document']
    timeline=t.get(*args);assert timeline['ready'] and timeline['source']=='imported_segments'
    assert timeline['duration']==.25+.325+.4
    assert timeline['slots'][1]['start_sample']==8000 and timeline['slots'][-1]['end_sample']==31200
    root=t.directory(state);assert b'00:00:00,575 --> 00:00:00,975' in (root/'th.srt').read_bytes()
    with zipfile.ZipFile(root/'production-package.zip') as z:
        assert z.testzip() is None and 'shots/S003/' in z.namelist() and 'S001.wav' in z.namelist()
    assert a.public(a.read(*args,task['id']))['status']=='ready'
    assert t.artifact(*args,'voiceover.wav').is_file()
    with pytest.raises(service.DomainError):t.artifact(*args,'../../state.json')
    (root/'S001.wav').write_bytes(wave_bytes())
    assert not t.get(*args)['ready']

def test_missing_duplicate_stale_upload_and_owner_guards(context,monkeypatch):
    body,args,task,data=uploaded(context,monkeypatch)
    assert a.chunk(*args,task['id'],'S001',0,data[0])['uploaded']==len(data[0])
    with pytest.raises(service.DomainError,match='内容不同'):a.chunk(*args,task['id'],'S001',0,b'wrong')
    with pytest.raises(service.DomainError):a.chunk(args[0],'wrong',task['id'],'S001',0,data[0])
    with pytest.raises(service.DomainError):a.chunk(*args,task['id'],'S999',0,data[0])
    info=a.current(*args)
    with pytest.raises(service.DomainError,match='已有'):a.begin(*args,dict(info,files=[]))
    a.cancel(*args,task['id'])
    with pytest.raises(service.DomainError):a.begin(*args,dict(info,files=[{'slot_id':'S001','name':'x.wav','size':100}]))
    info['identity']='a'*64
    with pytest.raises(service.DomainError,match='改变'):a.begin(*args,dict(info,files=[]))

def test_import_failure_and_cancel_preserve_existing_audio(context,monkeypatch):
    body,args,task,data=uploaded(context,monkeypatch)
    before=(production.folder(args[0])/'state.json').read_bytes()
    (a.folder(args[0],task['id'])/'S002.input').write_bytes(b'bad'+data[1][3:])
    run_sync(args,task,monkeypatch)
    assert a.read(*args,task['id'])['status']=='failed'
    assert (production.folder(args[0])/'state.json').read_bytes()==before
    a.cancel(*args,task['id']);a.run(*args,task['id'])
    assert a.read(*args,task['id'])['status']=='cancelled'
    assert (production.folder(args[0])/'state.json').read_bytes()==before

def test_changed_voice_mid_import_and_restart(context,monkeypatch):
    body,args,task,data=uploaded(context,monkeypatch);monkeypatch.setattr(a.threading.Thread,'start',lambda self:None)
    a.finish(*args,task['id']);state=production.read(*args);state['voice_revision']=1;production.write(state)
    a.run(*args,task['id']);assert a.read(*args,task['id'])['status']=='failed'
    task=a.read(*args,task['id']);task['status']='processing';a.write(args[0],task);a.recover()
    assert a.read(*args,task['id'])['status']=='failed'

def test_audio_identity_rejects_script_subtitle_and_voice_edits(context,monkeypatch):
    body,args,task,data=uploaded(context,monkeypatch);run_sync(args,task,monkeypatch)
    state,root,project,signature=t.load(*args)
    subtitle=(root/'th.srt').read_bytes();(root/'th.srt').write_bytes(b'changed')
    assert not t.get(*args)['ready'];(root/'th.srt').write_bytes(subtitle)
    state['voices']['角色0']='changed';production.write(state);assert not t.get(*args)['ready']

def test_api_validation_resume_ready_and_permissions(context,monkeypatch):
    body,args,task,data=uploaded(context,monkeypatch);client=context[0];q={'product_id':args[1]};url='/api/browser/production/'+args[0]+'/audio'
    assert client.get(url+'/timeline',params=q).json()['ready'] is False
    assert client.get(url+'/fit',params=q).json()['audio_ready'] is False
    assert client.get(url+'/timeline',params={'product_id':'wrong'}).status_code==409
    assert client.post(url+'/import',params=q,json={}).status_code==422
    run_sync(args,task,monkeypatch)
    response=client.get('/api/browser/production/'+args[0]+'/files/voiceover.wav',params=q)
    assert response.status_code==200 and response.content.startswith(b'RIFF')
    client.post('/api/users',json={'name':'viewer','password':PASSWORD,'role':'viewer'});client.post('/api/login',json={'name':'viewer','password':PASSWORD})
    assert client.get(url+'/import',params=q).status_code==403

def test_compressed_mp3_decoding_and_replacement_keeps_prior_bundle(context,monkeypatch,tmp_path):
    import subprocess
    body,args,task,data=uploaded(context,monkeypatch,count=1);run_sync(args,task,monkeypatch)
    first=t.directory(production.read(*args));first_hash=service.file_hash(first/'voiceover.wav')
    source=tmp_path/'input.wav';source.write_bytes(wave_bytes(24000));target=tmp_path/'input.mp3'
    subprocess.run([str(service.settings()['engine']/'tools/ffmpeg/bin/ffmpeg.exe'),'-v','error','-i',str(source),str(target)],check=True,capture_output=True,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    raw=target.read_bytes();info=a.current(*args)
    task=a.begin(*args,{'identity':info['identity'],'voice_revision':info['voice_revision'],
        'files':[{'slot_id':'S001','name':'S001.mp3','size':len(raw)}]})
    a.chunk(*args,task['id'],'S001',0,raw);run_sync(args,task,monkeypatch)
    assert t.get(*args)['ready'] and abs(t.get(*args)['duration']-1.5)<.005
    assert first!=t.directory(production.read(*args)) and service.file_hash(first/'voiceover.wav')==first_hash
