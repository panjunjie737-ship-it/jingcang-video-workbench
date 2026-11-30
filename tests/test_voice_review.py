import json,wave
import pytest,httpx
from test_workbench import context,PASSWORD
from test_production import saved
from workbench import production,minimax_audio as m,framework_intake,service

def test_custom_catalog_retains_kind_names_and_aliases(context,monkeypatch):
 monkeypatch.setattr(m,'key',lambda:'fixture-standard-key')
 monkeypatch.setattr(m,'request',lambda *a:{'system_voice':[{'voice_id':'system','voice_name':'System'}],'voice_cloning':[{'voice_id':'custom','voice_name':'','created_time':'2026-08-28'}],'voice_generation':[{'voice_id':'design','voice_name':'Design'}]})
 result=m.voices();assert [v['kind'] for v in result['items']]==['voice_cloning','voice_generation','system_voice']
 assert result['counts']=={'voice_cloning':1,'voice_generation':1,'system_voice':1} and not result['synthesis_verified']
 m.alias('custom','女1');assert m.voices()['items'][0]['name']=='女1'
 monkeypatch.setattr(m,'key',lambda:'another-account');assert m.voices()['items'][0]['name']=='custom'

def test_subscription_check_no_active_plan_and_no_secret_echo(context,monkeypatch):
 secret='sk-cp-fixture-private-key';monkeypatch.setattr(m,'key',lambda:secret)
 original=httpx.Client
 def handle(request):
  assert request.url.host=='www.minimax.io' and request.headers['Authorization']=='Bearer '+secret
  return httpx.Response(200,json={'base_resp':{'status_code':2062,'status_msg':secret}})
 monkeypatch.setattr(m.httpx,'Client',lambda **kw:original(transport=httpx.MockTransport(handle),**kw))
 result=m.subscription_status();assert result['status']=='no_active_plan' and secret not in json.dumps(result)

@pytest.mark.parametrize('code,word',[(2056,'用量'),(1008,'余额'),(2049,'无效'),(2042,'无权'),(20132,'音色')])
def test_error_classification_does_not_echo_provider_secrets(context,monkeypatch,code,word):
 secret='fixture-secret-private';monkeypatch.setattr(m,'key',lambda:secret);original=httpx.Client
 monkeypatch.setattr(m.httpx,'Client',lambda **kw:original(transport=httpx.MockTransport(lambda r:httpx.Response(200,json={'base_resp':{'status_code':code,'status_msg':secret}})),**kw))
 with pytest.raises(service.DomainError) as caught:m.request('get_voice',{})
 assert word in str(caught.value) and str(code) in str(caught.value) and secret not in str(caught.value)

def test_arrangements_are_durable_guarded_and_no_generation(context,monkeypatch):
 body=saved(monkeypatch);pid=body['product_id'];identifier=body['request_id'];state=production.get(identifier,pid);voices=dict.fromkeys(state['voices'],'custom-voice')
 monkeypatch.setattr(m,'synthesize',lambda *a:pytest.fail('arranging must not generate'))
 client=context[0];url='/api/browser/production/'+identifier+'/voices';q={'product_id':pid}
 r=client.post(url,params=q,json={'voices':voices,'revision':0});assert r.status_code==200 and r.json()['voice_revision']==1
 assert production.read(identifier,pid)['voices']==voices
 assert client.post(url,params=q,json={'voices':voices,'revision':0}).status_code==409
 assert client.post(url,params={'product_id':'foreign'},json={'voices':voices,'revision':1}).status_code==409
 with pytest.raises(service.DomainError,match='更新'):production.start(identifier,pid,voices,0)
 state=production.read(identifier,pid);state['stage']='generating';production.write(state)
 assert client.post(url,params=q,json={'voices':voices,'revision':1}).status_code==409

def test_preview_file_cache(context,monkeypatch):
 body=saved(monkeypatch);pid=body['product_id'];identifier=body['request_id'];monkeypatch.setattr(m,'key',lambda:'fixture-account');calls=[]
 def synth(text,voice,path):
  calls.append((text,voice))
  with wave.open(str(path),'wb') as out:out.setparams((1,2,32000,0,'NONE','not compressed'));out.writeframes(b'\0\0'*8000)
 monkeypatch.setattr(m,'synthesize',synth);client=context[0];url='/api/browser/production/'+identifier+'/audition';q={'product_id':pid};payload={'speaker':'角色0','voice':'custom'}
 before=production.read(identifier,pid)
 r=client.post(url,params=q,json=payload);assert r.status_code==200,r.text
 assert not r.json()['cached'];audio='/api/browser/minimax/previews/'+r.json()['id']
 assert client.get(audio).content[:4]==b'RIFF'
 assert client.post(url,params=q,json=payload).json()['cached'] and len(calls)==1
 assert production.read(identifier,pid)==before
 assert client.post(url,params={'product_id':'foreign'},json=payload).status_code==409
 assert client.post(url,params=q,json={**payload,'speaker':'unknown'}).status_code==400
 monkeypatch.setattr(m,'key',lambda:'second-account');assert client.get(audio).status_code==404
 client.post('/api/users',json={'name':'viewer','password':PASSWORD,'role':'viewer'});client.post('/api/login',json={'name':'viewer','password':PASSWORD})
 assert client.get(audio).status_code==403 and client.post(url,params=q,json=payload).status_code==403

def test_reference_ownership_and_segment_times(context,monkeypatch):
 body=saved(monkeypatch);identifier=body['request_id'];pid=body['product_id'];state=production.read(identifier,pid);intake='a'*32
 state['document']['source_note']='提取任务 '+intake;state['document']['segments'][0].update(start=1,end=3)
 folder=framework_intake.folder(intake);folder.mkdir(parents=True);(folder/'source.video').write_bytes(b'test')
 monkeypatch.setattr(framework_intake,'read',lambda i,p:{'product_id':p})
 result=production.view(state);assert result['reference']['intake_id']==intake and result['segments'][0]['start']==1 and result['segments'][0]['speaker']=='角色0'
 monkeypatch.setattr(framework_intake,'read',lambda *a:(_ for _ in ()).throw(service.DomainError('不属于此产品',409)))
 assert production.view(state)['reference'] is None

def test_failed_preview_never_creates_playable_file(context,monkeypatch):
 monkeypatch.setattr(m,'key',lambda:'fixture-account')
 monkeypatch.setattr(m,'synthesize',lambda *a:(_ for _ in ()).throw(service.DomainError(m.error_message(2056),502)))
 with pytest.raises(service.DomainError,match='2056'):m.preview('ภาษาไทย','custom')
 assert list(m.voice_directory().glob('previews/*.wav'))==[]

def test_env_key_cannot_be_silently_overridden(context,monkeypatch):
 monkeypatch.setenv('MINIMAX_API_KEY','environment-secret')
 with pytest.raises(service.DomainError,match='环境'):m.save_key('another-valid-length-secret')


def test_changed_voices_do_not_expose_old_audio_as_current(context,monkeypatch):
 body=saved(monkeypatch);identifier=body['request_id'];pid=body['product_id'];state=production.read(identifier,pid)
 state.update(stage='audio_ready',voices=dict.fromkeys(state['voices'],'old'));production.write(state)
 result=production.save_voices(identifier,pid,dict.fromkeys(state['voices'],'new'),0)
 assert result['stage']=='voice_setup' and result['completed_segments']==0
 assert context[0].get('/api/browser/production/'+identifier+'/files/voiceover.wav',params={'product_id':pid}).status_code==404
