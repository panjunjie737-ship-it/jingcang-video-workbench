import copy,json,wave,zipfile,uuid
import pytest
from test_workbench import context,PASSWORD
from test_framework_editor import document
from workbench import production,minimax_audio,framework_editor,service

def saved_job(body):
    return {'status':'saved','request_id':body['request_id'],'result':{'framework_id':'recFrame','product_id':body['product_id'],'revision':'a'*64}}

def saved(monkeypatch,count=7):
    body=document();row=body['segments'][0];body['segments']=[]
    for i in range(count):
        body['segments'].append({**row,'key':'new_'+str(i),'script_th':'ภาษาไทย '+str(i),'edit_notes':'说话人：角色'+str(i%7)+'；保留角色','original_language':'中文'})
    monkeypatch.setattr(framework_editor,'exchange',lambda path,params=None,body=None,actor=None:saved_job(body) if body else copy.deepcopy(saved.body))
    saved.body=body
    production.submit(body,'test');return body

def test_language_codes_normalized():
    for language,label in [('zh','中文'),('zh-CN','中文'),('th','泰语'),('vi','越南语'),('中文','中文'),('','')]:
        body=document();body['segments'][0]['original_language']=language
        assert framework_editor.Document(**body).segments[0].original_language==label

def test_production_saved_discoverable_and_guards(context,monkeypatch):
    body=saved(monkeypatch);identifier=body['request_id'];client=context[0];query={'product_id':body['product_id']}
    result=client.get('/api/browser/production',params=query).json()['items'][0]
    assert result['id']==identifier and result['stage']=='voice_setup' and len(result['voices'])==7
    assert 'document' not in result
    assert client.get('/api/browser/production/'+identifier,params={'product_id':'other'}).status_code==409
    assert client.get('/api/browser/production/'+identifier+'/files/voiceover.wav',params=query).status_code==404
    monkeypatch.setattr(minimax_audio,'configured',lambda:False)
    response=client.post('/api/browser/production/'+identifier+'/start',params=query,json={'voices':dict.fromkeys(result['voices'],'test-voice')})
    assert response.status_code==409 and 'API Key' in response.text
    changed=copy.deepcopy(body);changed['name']='changed'
    with pytest.raises(service.DomainError):production.submit(changed,'test')

def test_unsaved_and_changed_framework_never_generates(context,monkeypatch):
    body=saved(monkeypatch);identifier=body['request_id'];state=production.read(identifier,body['product_id']);voices=dict.fromkeys(state['voices'],'voice')
    monkeypatch.setattr(minimax_audio,'configured',lambda:True)
    original=copy.deepcopy(saved.body);saved.body['segments']=[]
    with pytest.raises(service.DomainError,match='已修改'):production.start(identifier,body['product_id'],voices)
    saved.body=original
    state['saved']=None;production.write(state)
    with pytest.raises(service.DomainError,match='未保存'):production.start(identifier,body['product_id'],voices)

def test_real_wave_timing_cache_srt_package_and_failure(context,monkeypatch):
    body=saved(monkeypatch,22);identifier=body['request_id'];product=body['product_id'];state=production.read(identifier,product)
    state.update(voices=dict.fromkeys(state['voices'],'fixture-voice'),stage='generating');production.write(state);calls=[]
    def synthesize(text,voice,path):
        calls.append((text,voice))
        with wave.open(str(path),'wb') as output:output.setparams((1,2,32000,0,'NONE','not compressed'));output.writeframes(b'\0\0'*8000)
    monkeypatch.setattr(minimax_audio,'synthesize',synthesize)
    production.run(identifier,product)
    assert production.read(identifier,product)['stage']=='audio_ready'
    root=production.folder(identifier);project=json.loads((root/'production-project.json').read_text(encoding='utf-8'))
    assert len(calls)==22 and len(project['slots'])==22 and project['slots'][-1]['end']==5.5
    assert not project['render_ready'] and not project['capcut_project_generated']
    assert b'00:00:05,250 --> 00:00:05,500' in (root/'th.srt').read_bytes()
    with zipfile.ZipFile(root/'production-package.zip') as package:assert 'shots/S022/' in package.namelist()
    production.run(identifier,product);assert len(calls)==22
    state=production.read(identifier,product);state['voices']=dict.fromkeys(state['voices'],'other-voice');production.write(state)
    monkeypatch.setattr(minimax_audio,'synthesize',lambda *a:(_ for _ in ()).throw(service.DomainError('余额不足')))
    production.run(identifier,product);assert production.read(identifier,product)['stage']=='failed'
    assert (root/'voiceover.wav').exists()

def test_key_encrypted_not_echoed_or_exposed_to_viewer(context,monkeypatch):
    monkeypatch.delenv('MINIMAX_API_KEY',raising=False);client=context[0];secret='fixture-secret-do-not-use-123456789'
    response=client.post('/api/browser/minimax',json={'key':secret});assert response.status_code==200,response.text
    assert secret not in response.text and secret.encode() not in minimax_audio.secret_file().read_bytes()
    assert minimax_audio.key()==secret
    assert client.get('/api/browser/minimax').json()['configured'] is True
    assert client.get('/api/browser/minimax').json()['provider']=='official'
    client.post('/api/users',json={'name':'viewer','password':PASSWORD,'role':'viewer'});client.post('/api/login',json={'name':'viewer','password':PASSWORD})
    assert client.get('/api/browser/production',params={'product_id':'recProduct'}).status_code==403
    assert client.post('/api/browser/minimax',json={'key':secret}).status_code==403

def test_minimax_audio_response_decoded_by_ffmpeg(context,monkeypatch,tmp_path):
    source=tmp_path/'source.wav'
    with wave.open(str(source),'wb') as output:
        output.setparams((1,2,16000,0,'NONE','not compressed'));output.writeframes(b'\0\0'*16000)
    def response(endpoint,payload):
        assert endpoint=='t2a_v2' and payload['language_boost']=='Thai' and payload['voice_setting']['voice_id']=='fixture-voice'
        return {'data':{'audio':source.read_bytes().hex()}}
    monkeypatch.setattr(minimax_audio,'request',response)
    target=tmp_path/'normalized.wav';minimax_audio.synthesize('ทดสอบ','fixture-voice',target)
    with wave.open(str(target),'rb') as audio:
        assert audio.getnchannels()==1 and audio.getframerate()==32000 and audio.getnframes()==32000
    assert minimax_audio.combine([target],tmp_path/'combined.wav')==[(0,1)]

def test_failed_save_retry_keeps_identity_and_resumes_polling(context,monkeypatch):
    body=saved(monkeypatch);identifier=body['request_id'];product=body['product_id'];state=production.read(identifier,product)
    state.update(saved=None,stage='save_failed');production.write(state);calls=[]
    def exchange(path,params=None,body=None,actor=None):
        if body:calls.append(body)
        return {'request_id':identifier,'status':'queued'}
    monkeypatch.setattr(framework_editor,'exchange',exchange)
    response=context[0].post('/api/browser/production/'+identifier+'/retry-save',params={'product_id':product},json={})
    assert response.status_code==200 and response.json()['stage']=='saving'
    assert calls==[body]
