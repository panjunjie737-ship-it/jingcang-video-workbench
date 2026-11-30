import hashlib,json,threading,wave
import httpx,pytest
from test_workbench import context
from test_production import saved
from workbench import minimax_audio as m,production,service

def fake_crypto(monkeypatch):
    monkeypatch.delenv('MINIMAX_API_KEY',raising=False)
    monkeypatch.setattr(m,'crypt',lambda b,decrypt=False:b[7:] if decrypt else b'SEALED:'+b)

def test_profile_credentials_stay_separate_and_blank_switch_reuses(context,monkeypatch):
    fake_crypto(monkeypatch);client=context[0]
    official='official-secret-fixture-123';gateway='gateway-secret-fixture-456'
    client.post('/api/browser/minimax',json={'provider':'official','key':official})
    old=m.secret_file('official').read_bytes()
    r=client.post('/api/browser/minimax',json={'provider':'hashsight','key':gateway})
    assert r.status_code==200 and r.json()['provider']=='hashsight'
    assert m.key()==gateway and m.secret_file('official').read_bytes()==old
    assert gateway not in r.text and official not in r.text
    client.post('/api/browser/minimax',json={'provider':'official'})
    assert m.key()==official
    assert client.post('/api/browser/minimax',json={'provider':'https://evil.example'}).status_code==400
    assert client.post('/api/browser/minimax',json={'provider':'hashsight','key':'<'+gateway+'>'}).status_code==400

def test_gateway_requests_keep_thai_and_never_call_official_or_follow_redirect(context,monkeypatch):
    fake_crypto(monkeypatch);m.save_connection('hashsight','gateway-fixture-code-123');calls=[];original=httpx.Client
    def send(request):
        calls.append(request)
        assert request.url.host=='ai.hashsight.org'
        assert request.headers['Authorization']=='Bearer '+'gateway-fixture-code-123'
        return httpx.Response(200,json={'base_resp':{'status_code':0},'data':{}})
    monkeypatch.setattr(m.httpx,'Client',lambda **kw:original(transport=httpx.MockTransport(send),**kw))
    m.request('get_voice',{'voice_type':'all'})
    assert len(calls)==1 and m.subscription_status()['status']=='not_applicable'
    assert len(calls)==1
    monkeypatch.setattr(m.httpx,'Client',lambda **kw:original(transport=httpx.MockTransport(lambda r:httpx.Response(302,headers={'Location':'https://api.minimax.io/v1/get_voice'})),**kw))
    with pytest.raises(service.DomainError,match='跳转'):m.request('get_voice',{})

def test_gateway_catalog_only_contains_registered_custom_voices(context,monkeypatch):
    fake_crypto(monkeypatch);m.save_connection('hashsight','gateway-fixture-code-123');m.alias('mine','女1');m.alias('known-not-listed','男2')
    monkeypatch.setattr(m,'request',lambda *a:{'voice_cloning':[{'voice_id':'other','voice_name':'Other account'},{'voice_id':'mine','voice_name':'garbled'}],'system_voice':[{'voice_id':'system','voice_name':'System'}]})
    value=m.voices();assert {v['id'] for v in value['items']}=={'mine','known-not-listed','system'}
    assert next(v for v in value['items'] if v['id']=='mine')['name']=='女1'
    assert value['key_type']=='gateway' and not value['synthesis_verified']

@pytest.mark.parametrize('status,code,word',[(200,2056,'额度'),(200,2042,'音色'),(401,None,'鉴权'),(200,1008,'余额')])
def test_gateway_failures_redacted_and_no_false_official_billing(context,monkeypatch,status,code,word):
    fake_crypto(monkeypatch);m.save_connection('hashsight','gateway-fixture-code-123');original=httpx.Client
    monkeypatch.setattr(m.httpx,'Client',lambda **kw:original(transport=httpx.MockTransport(lambda r:httpx.Response(status,json={'base_resp':{'status_code':code,'status_msg':'gateway-fixture-code-123'}})),**kw))
    with pytest.raises(service.DomainError) as caught:m.request('t2a_v2',{})
    text=str(caught.value);assert word in text and 'gateway-fixture-code' not in text and 'Token Plan' not in text

def test_connection_change_rejected_during_generation_or_preview(context,monkeypatch):
    fake_crypto(monkeypatch);m.save_connection('official','official-fixture-code-123')
    body=saved(monkeypatch);state=production.read(body['request_id'],body['product_id']);state['stage']='generating';production.write(state)
    with pytest.raises(service.DomainError,match='生成'):m.save_connection('hashsight','gateway-fixture-code-123')
    state['stage']='voice_setup';production.write(state)
    held=threading.Event();release=threading.Event()
    def use():
        with m.CONNECTION_LOCK:held.set();release.wait(3)
    thread=threading.Thread(target=use);thread.start();held.wait(2)
    try:
        with pytest.raises(service.DomainError,match='正在使用'):m.save_connection('hashsight','gateway-fixture-code-123')
    finally:release.set();thread.join()
    assert m.provider()=='official'

def test_same_text_voice_cache_isolated_by_provider(context,monkeypatch):
    fake_crypto(monkeypatch);m.save_connection('official','same-secret-code-123456');calls=[]
    def synth(text,voice,path):
        calls.append(m.provider())
        with wave.open(str(path),'wb') as out:out.setparams((1,2,32000,0,'NONE','not compressed'));out.writeframes(b'\0\0'*3200)
    monkeypatch.setattr(m,'synthesize',synth)
    m.preview('ภาษาไทย','mine');m.preview('ภาษาไทย','mine')
    m.save_connection('hashsight','same-secret-code-123456');m.preview('ภาษาไทย','mine')
    assert calls==['official','hashsight']

def test_production_retry_does_not_reuse_other_provider_audio(context,monkeypatch):
    fake_crypto(monkeypatch);m.save_connection('official','official-fixture-code-123')
    body=saved(monkeypatch,1);identifier=body['request_id'];pid=body['product_id'];state=production.read(identifier,pid)
    state.update(voices=dict.fromkeys(state['voices'],'mine'),stage='generating');production.write(state);calls=[]
    def synth(text,voice,path):
        calls.append(m.provider())
        with wave.open(str(path),'wb') as out:out.setparams((1,2,32000,0,'NONE','not compressed'));out.writeframes(b'\0\0'*3200)
    monkeypatch.setattr(m,'synthesize',synth);production.run(identifier,pid)
    m.save_connection('hashsight','gateway-fixture-code-123');production.run(identifier,pid)
    assert calls==['official','hashsight']
    assert production.read(identifier,pid)['stage']=='audio_ready'


@pytest.mark.parametrize('status,code,word',[
    (403,1008,'余额不足'),(403,2042,'音色'),(403,'2042','音色'),
    (401,1004,'鉴权'),(403,None,'服务拒绝访问'),(429,None,'过于频繁'),
    (503,None,'服务暂不可用'),(200,'2056','额度'),
])
def test_gateway_http_and_business_code_have_specific_redacted_errors(context,monkeypatch,status,code,word):
    fake_crypto(monkeypatch);m.save_connection('hashsight','gateway-fixture-code-123');original=httpx.Client
    result={'base_resp':{'status_code':code,'status_msg':'gateway-fixture-code-123'}}
    monkeypatch.setattr(m.httpx,'Client',lambda **kw:original(transport=httpx.MockTransport(lambda r:httpx.Response(status,json=result)),**kw))
    with pytest.raises(service.DomainError) as caught:m.request('t2a_v2',{})
    text=str(caught.value)
    assert caught.value.status==502 and word in text and f'HTTP {status}' in text
    assert 'gateway-fixture-code-123' not in text
    if status==403 and code is None:assert '鉴权失败' not in text

@pytest.mark.parametrize('body',[
    {'error':'gateway-fixture-code-123'},
    {'error':{'message':'gateway-fixture-code-123'}},
    'Access denied gateway-fixture-code-123',
])
def test_gateway_forbidden_without_official_response_is_not_reported_as_invalid_key(context,monkeypatch,body):
    fake_crypto(monkeypatch);m.save_connection('hashsight','gateway-fixture-code-123');original=httpx.Client
    response=lambda r:httpx.Response(403,text=body) if isinstance(body,str) else httpx.Response(403,json=body)
    monkeypatch.setattr(m.httpx,'Client',lambda **kw:original(transport=httpx.MockTransport(response),**kw))
    with pytest.raises(service.DomainError) as caught:m.request('t2a_v2',{})
    text=str(caught.value)
    assert 'HTTP 403' in text and '服务拒绝访问' in text and '鉴权失败' not in text
    assert 'gateway-fixture-code-123' not in text

@pytest.mark.parametrize('code',[False,None,{},[],'not-a-status'])
def test_gateway_malformed_success_code_cannot_be_treated_as_synthesized_audio(context,monkeypatch,code):
    fake_crypto(monkeypatch);m.save_connection('hashsight','gateway-fixture-code-123');original=httpx.Client
    monkeypatch.setattr(m.httpx,'Client',lambda **kw:original(transport=httpx.MockTransport(lambda r:httpx.Response(200,json={'base_resp':{'status_code':code},'data':{'audio':'abcd'}})),**kw))
    with pytest.raises(service.DomainError,match='兼容'):m.request('t2a_v2',{})

def test_gateway_numeric_string_success_is_accepted(context,monkeypatch):
    fake_crypto(monkeypatch);m.save_connection('hashsight','gateway-fixture-code-123');original=httpx.Client
    response={'base_resp':{'status_code':'0'},'data':{}}
    monkeypatch.setattr(m.httpx,'Client',lambda **kw:original(transport=httpx.MockTransport(lambda r:httpx.Response(200,json=response)),**kw))
    assert m.request('t2a_v2',{})==response


def test_gateway_expired_access_code_has_fixed_actionable_message(context,monkeypatch):
    fake_crypto(monkeypatch);m.save_connection('hashsight','gateway-fixture-code-123');original=httpx.Client
    body={'error':'访问码已过期，请联系服务商续费。'}
    monkeypatch.setattr(m.httpx,'Client',lambda **kw:original(transport=httpx.MockTransport(lambda r:httpx.Response(403,json=body)),**kw))
    with pytest.raises(service.DomainError) as caught:m.request('t2a_v2',{})
    text=str(caught.value)
    assert caught.value.status==502 and 'HTTP 403' in text and '访问码已过期' in text
    assert '服务商续期' in text and '更换有效访问码' in text and '未提供可判定' not in text


@pytest.mark.parametrize('detail,expected',[
    ('访问码已过期 gateway-fixture-code-123','访问码已过期'),
    ('Unknown gateway-fixture-code-123','服务拒绝访问'),
    ({'message':'访问码已过期 gateway-fixture-code-123'},'服务拒绝访问'),
])
def test_gateway_top_error_is_allowlisted_without_echoing_secrets(context,monkeypatch,detail,expected):
    fake_crypto(monkeypatch);m.save_connection('hashsight','gateway-fixture-code-123');original=httpx.Client
    monkeypatch.setattr(m.httpx,'Client',lambda **kw:original(transport=httpx.MockTransport(lambda r:httpx.Response(403,json={'error':detail})),**kw))
    with pytest.raises(service.DomainError) as caught:m.request('t2a_v2',{})
    text=str(caught.value)
    assert expected in text and 'gateway-fixture-code-123' not in text and 'Unknown' not in text


def test_gateway_numeric_business_error_keeps_precedence_over_top_error(context,monkeypatch):
    fake_crypto(monkeypatch);m.save_connection('hashsight','gateway-fixture-code-123');original=httpx.Client
    body={'base_resp':{'status_code':'2042'},'error':'访问码已过期 gateway-fixture-code-123'}
    monkeypatch.setattr(m.httpx,'Client',lambda **kw:original(transport=httpx.MockTransport(lambda r:httpx.Response(403,json=body)),**kw))
    with pytest.raises(service.DomainError) as caught:m.request('t2a_v2',{})
    text=str(caught.value)
    assert '无权使用此自建音色' in text and '访问码已过期' not in text and 'gateway-fixture-code-123' not in text


def test_official_does_not_apply_gateway_error_text_mapping(context,monkeypatch):
    fake_crypto(monkeypatch);m.save_connection('official','official-fixture-code-123');original=httpx.Client
    body={'error':'访问码已过期 official-fixture-code-123'}
    monkeypatch.setattr(m.httpx,'Client',lambda **kw:original(transport=httpx.MockTransport(lambda r:httpx.Response(403,json=body)),**kw))
    with pytest.raises(service.DomainError) as caught:m.request('t2a_v2',{})
    text=str(caught.value)
    assert 'MiniMax 官方' in text and '服务拒绝访问' in text
    assert '访问码已过期' not in text and 'official-fixture-code-123' not in text
