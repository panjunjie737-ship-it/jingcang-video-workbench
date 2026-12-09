"""MiniMax HTTP + FFmpeg pipeline reused from the existing framework project's TTS flow."""
import ctypes,os,json,subprocess,wave,hashlib,threading,uuid,re
from pathlib import Path
import httpx
from . import service,framework_intake

PROVIDERS={
    'official':{'name':'MiniMax 官方','base_url':'https://api.minimax.io/v1','format':'wav'},
    'hashsight':{'name':'HashSight 网关','base_url':'https://ai.hashsight.org/v1','format':'mp3'},
}
CONNECTION_LOCK=threading.RLock()

def provider():
    if os.environ.get('MINIMAX_API_KEY'):return 'official'
    path=service.settings()['data']/'private/minimax-connection.json'
    name=json.loads(path.read_text(encoding='utf-8')).get('provider') if path.exists() else 'official'
    if name not in PROVIDERS:raise service.DomainError('语音连接配置无效，请重新选择连接方式',409)
    return name

def secret_file(name=None):
    name=name or provider()
    if name not in PROVIDERS:raise service.DomainError('不支持的语音连接方式')
    return service.settings()['data']/('private/minimax.dpapi' if name=='official' else 'private/minimax-hashsight.dpapi')

def connection():
    name=provider()
    return {'configured':configured(),'provider':name,'name':PROVIDERS[name]['name'],'base_url':PROVIDERS[name]['base_url'],
            'language':'Thai','model':'speech-2.8-hd'}

def save_connection(name,value=None):
    if name not in PROVIDERS:raise service.DomainError('不支持的语音连接方式')
    if os.environ.get('MINIMAX_API_KEY'):raise service.DomainError('当前使用服务环境中的 API Key，请由管理员更新环境配置并重启；本机输入不会覆盖环境配置。',409)
    if not CONNECTION_LOCK.acquire(blocking=False):raise service.DomainError('正在使用语音连接，请完成后再切换',409)
    try:
        for path in (service.settings()['data']/'framework-production').glob('*/state.json'):
            if json.loads(path.read_text(encoding='utf-8')).get('stage')=='generating':
                raise service.DomainError('正在生成整条口播，请完成后再切换连接',409)
        if value:
            value=value.strip()
            if not 20<=len(value)<=8192 or any(c.isspace() for c in value) or '<' in value or '>' in value:
                raise service.DomainError('请填写完整密钥或访问码，不要包含尖括号、空格或 Bearer 前缀')
            path=secret_file(name);path.parent.mkdir(parents=True,exist_ok=True)
            temporary=path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
            temporary.write_bytes(crypt(value.encode()));temporary.replace(path)
        elif not secret_file(name).is_file():raise service.DomainError('此连接尚未保存密钥或访问码')
        service.atomic_json(service.settings()['data']/'private/minimax-connection.json',{'provider':name})
        return connection()
    finally:CONNECTION_LOCK.release()

def crypt(data,decrypt=False):
    class Blob(ctypes.Structure):_fields_=[('size',ctypes.c_ulong),('data',ctypes.POINTER(ctypes.c_ubyte))]
    buffer=ctypes.create_string_buffer(data);source=Blob(len(data),ctypes.cast(buffer,ctypes.POINTER(ctypes.c_ubyte)));target=Blob()
    library=ctypes.WinDLL('crypt32',use_last_error=True);kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.LocalFree.argtypes=[ctypes.c_void_p];kernel.LocalFree.restype=ctypes.c_void_p
    fn=library.CryptUnprotectData if decrypt else library.CryptProtectData
    if not fn(ctypes.byref(source),None,None,None,None,1,ctypes.byref(target)):raise service.DomainError('本机凭据加密存储不可用',503)
    try:return ctypes.string_at(target.data,target.size)
    finally:kernel.LocalFree(target.data)

def configured():return bool(os.environ.get('MINIMAX_API_KEY')) or secret_file().is_file()

def key():
    if os.environ.get('MINIMAX_API_KEY'):return os.environ['MINIMAX_API_KEY']
    if secret_file().exists():return crypt(secret_file().read_bytes(),True).decode()
    raise service.DomainError('尚未配置 MiniMax API Key',409)

def save_key(value):
    if not isinstance(value,str) or not value.strip():raise service.DomainError('API Key 格式不正确')
    return save_connection(provider(),value)

def error_message(code,http_status=200):
    hints={2056:'当前 API 用量已达上限。请检查开放平台的 Token Plan / Credits 可用额度；若已用满有效套餐，等待额度窗口恢复。Audio 网页积分不能据此认定为 API 可用额度。',
        1008:'当前 API 可用余额不足，请核对开放平台的余额或语音资源包。',
        1004:'API 鉴权失败，请核对完整密钥、所属账号及国际站配置。',
        2049:'API Key 无效，请在开放平台重新复制完整有效密钥。',
        2042:'当前 API 账号无权使用这个音色，请核对音色所属账号。',
        20132:'音色 ID 无效或不可用，请从我的音色重新选择或核对 Voice ID。',
        2013:'语音请求参数不被接受，请核对音色 ID 和当前模型。',
        1002:'请求过于频繁，请稍后重试。',1001:'MiniMax 请求超时，请稍后重试。'}
    try:code=int(code)
    except (TypeError,ValueError):code='unknown'
    return f'MiniMax（HTTP {http_status}，状态 {code}）：'+hints.get(code,'请求未成功，请核对接口配置或稍后重试。')

def response_code(result):
    base=result.get('base_resp') if isinstance(result,dict) else None
    value=base.get('status_code') if isinstance(base,dict) else None
    if isinstance(value,bool):return None
    if isinstance(value,int):return value
    if isinstance(value,str) and re.fullmatch(r'[0-9]{1,6}',value):return int(value)
    return None

def request_error(name,status,code=None,result=None):
    # Only fixed messages and numeric codes are exposed; gateway responses may echo credentials.
    label=PROVIDERS[name]['name'];prefix=f'{label}（HTTP {status}，状态 {code if code is not None else "unknown"}）：'
    if name=='hashsight':
        hints={2056:'网关或上游可用额度已达上限，请向网关核对访问码额度。',1008:'网关或上游余额不足，请核对购买的网关额度。',
            1004:'访问码鉴权失败，请更新此网关的有效访问码。',2049:'访问码无效，请更新此网关的有效访问码。',
            2042:'网关无权使用此自建音色，请向网关核对该音色的调用权限。',20132:'此音色 ID 在网关不可用。',
            2013:'网关或上游不接受当前模型、语言或音色参数。',1002:'网关请求过于频繁，请稍后重试。',1001:'网关或上游请求超时，请稍后重试。'}
        if code in hints:return prefix+hints[code]
        detail=result.get('error') if isinstance(result,dict) else None
        if isinstance(detail,str) and '访问码已过期' in detail:
            return prefix+'访问码已过期，请向购买访问码的服务商续期，或在语音连接中更换有效访问码后重试。'
    elif code not in {None,0}:return error_message(code,status)
    if status==401:return prefix+'鉴权未通过，请核对该连接的有效密钥或访问码。'
    if status==403:return prefix+'服务拒绝访问，未提供可判定的业务错误码。请向服务方核对访问码状态、接口权限或访问限制；不能据此认定为余额不足或音色无效。'
    if status==429:return prefix+'请求过于频繁，请稍后重试。'
    if status>=500:return prefix+'服务暂不可用，请稍后重试；已有音频已保留。'
    return prefix+'请求未成功，请核对接口配置或联系服务方。'

def request(endpoint,payload):
    if endpoint not in {'t2a_v2','get_voice'}:raise service.DomainError('不支持的语音接口')
    name=provider()
    try:
        with httpx.Client(timeout=120,trust_env=False,follow_redirects=False) as client:
            response=client.post(PROVIDERS[name]['base_url']+'/'+endpoint,headers={'Authorization':'Bearer '+key()},json=payload)
        if 300<=response.status_code<400:raise service.DomainError('语音接口返回跳转，已停止请求，请核对服务地址。',502)
        try:result=response.json()
        except ValueError:result=None
        code=response_code(result)
        if response.status_code!=200:
            raise service.DomainError(request_error(name,response.status_code,code,result),502)
        if not isinstance(result,dict) or not isinstance(result.get('base_resp'),dict) or code is None:
            raise service.DomainError('语音接口未返回兼容的状态信息，请核对网关支持情况。',502)
        if code!=0:raise service.DomainError(request_error(name,response.status_code,code),502)
        return result
    except httpx.HTTPError:raise service.DomainError(PROVIDERS[name]['name']+'连接异常，已生成的音频已保留，可重试。',503)

def voices():
    with CONNECTION_LOCK:return _voices()

def _voices():
    value=request('get_voice',{'voice_type':'all'})
    aliases=read_aliases();items=[];gateway=provider()=='hashsight'
    for kind in ('voice_cloning','voice_generation','system_voice'):
        for v in value.get(kind,[]) or []:
            if not isinstance(v.get('voice_id'),str):continue
            identifier=v['voice_id']
            if gateway and kind!='system_voice' and identifier not in aliases:continue
            items.append({'id':identifier,'name':aliases.get(identifier) or v.get('voice_name') or identifier,'provider_name':v.get('voice_name') or '', 'kind':kind,'created_time':v.get('created_time','')})
    if gateway:
        listed={v['id'] for v in items}
        for identifier,name in aliases.items():
            if identifier not in listed:items.append({'id':identifier,'name':name,'provider_name':'','kind':'voice_cloning','created_time':'','listed_by_provider':False})
        return {'items':items,'key_type':'gateway','connection':'voice_list_ok','synthesis_verified':False,
            'entitlement':{'status':'not_checked','message':'已连接网关；自建音色仅显示你已登记的名称与 ID，是否可调用及音色听感以试听为准。网关余额不会从官方订阅页读取。'},
            'counts':{k:sum(v['kind']==k for v in items) for k in ('voice_cloning','voice_generation','system_voice')}}
    subscription=key().startswith('sk-cp-')
    return {'items':items,'key_type':'subscription' if subscription else 'standard_or_legacy','connection':'voice_list_ok','synthesis_verified':False,'entitlement':subscription_status() if subscription else {'status':'not_checked','message':'已读取音色；语音余额及合成权限仍需短句试听验证。'},'counts':{k:sum(v['kind']==k for v in items) for k in ('voice_cloning','voice_generation','system_voice')}}

def subscription_status():
    if provider()!='official':return {'status':'not_applicable','message':'网关使用独立访问码额度。'}
    try:
        with httpx.Client(timeout=15,trust_env=False) as client:
            response=client.get('https://www.minimax.io/v1/token_plan/remains',headers={'Authorization':'Bearer '+key()})
        result=response.json();code=result.get('base_resp',{}).get('status_code')
        if code==2062:return {'status':'no_active_plan','code':2062,'message':'当前是订阅密钥 sk-cp，额度接口确认没有有效 Token Plan。结合配音返回2056，请核对订阅/平台 Credits；若使用现有按量余额或语音资源包，请改填 Access 页的普通 API Key。Audio 网页积分是否可用以 API 实测为准。'}
        if response.status_code==200 and code==0:return {'status':'queried','code':0,'message':'订阅额度接口可访问；音色列表成功不代表语音合成额度充足，请先试听短句。'}
    except (httpx.HTTPError,ValueError,AttributeError):pass
    return {'status':'unknown','message':'音色列表已读取，订阅额度状态暂未查明，请在开放平台核对。'}

VOICE_LOCK=threading.RLock()
def account_scope():
    value=key()
    if provider()!='official':value=provider()+':'+value
    return hashlib.sha256(value.encode()).hexdigest()

def cache_scope():
    return account_scope() if configured() else provider()+':unconfigured'
def voice_directory():
    root=service.settings()['data']/'minimax-voices';scope=account_scope()
    legacy=root/scope
    # Preserve existing profiles, while keeping fresh Windows installations
    # below MAX_PATH. The 96-bit directory prefix still isolates providers and
    # accounts; the complete hash remains the cache identity returned by APIs.
    return legacy if legacy.exists() else root/scope[:24]
def read_aliases():
    with VOICE_LOCK:
        path=voice_directory()/'aliases.json'
        return json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}

def registered_voices():
    if not configured():return []
    try:return [{'id':identifier,'name':name,'kind':'voice_cloning','created_time':''} for identifier,name in read_aliases().items()]
    except service.DomainError:return []

def samples():
    if not configured():return []
    try:
        directory=voice_directory();path=directory/'samples.json'
        entries=json.loads(path.read_text(encoding='utf-8')) if path.exists() else []
        names=read_aliases();result=[]
        for entry in entries:
            identifier=entry.get('preview_id','');voice=entry.get('voice_id','')
            if voice in names and re.fullmatch('[a-f0-9]{64}',identifier) and (directory/'previews'/(identifier+'.wav')).is_file():
                result.append({'id':identifier,'voice_id':voice,'name':names[voice],'text':entry.get('text',''),'duration':entry.get('duration')})
        return result
    except service.DomainError:return []
def alias(identifier,name):
    if not identifier.strip() or len(identifier)>200 or len(name)>80:raise service.DomainError('请填写有效音色 ID 和不超过80字的名称')
    with VOICE_LOCK:
        values=read_aliases();values[identifier]=name.strip();service.atomic_json(voice_directory()/'aliases.json',values)
    return {'id':identifier,'name':name.strip()}

PREVIEW_LOCK=threading.Lock()
def preview(text,voice):
    if not voice.strip() or len(voice)>200 or not text.strip() or len(text)>180:raise service.DomainError('试听需要音色 ID 和1–180字的泰文短句')
    if not PREVIEW_LOCK.acquire(blocking=False):raise service.DomainError('已有试听正在生成，请等待完成后再试。',409)
    CONNECTION_LOCK.acquire()
    try:
        directory=voice_directory()/'previews';directory.mkdir(parents=True,exist_ok=True)
        identifier=hashlib.sha256(json.dumps([text,voice,'speech-2.8-hd'],ensure_ascii=False).encode()).hexdigest();path=directory/(identifier+'.wav');cached=path.is_file()
        if not cached:
            # Reassert the final provider-scoped parent immediately before the
            # writer opens the file. This also protects tests/custom synthesis
            # implementations that write directly rather than via a temp file.
            path.parent.mkdir(parents=True,exist_ok=True)
            synthesize(text,voice,path)
        usage_path=path.parent/'usage.json';usage=json.loads(usage_path.read_text(encoding='utf-8')).get(path.name,{}) if usage_path.exists() else {}
        return {'id':identifier,'cached':cached,'text':text,'provider':provider(),'usage_characters':usage.get('usage_characters')}
    finally:CONNECTION_LOCK.release();PREVIEW_LOCK.release()

def preview_file(identifier):
    import re
    if not re.fullmatch('[a-f0-9]{64}',identifier):raise service.DomainError('试听编号无效',404)
    path=voice_directory()/'previews'/(identifier+'.wav')
    if not path.is_file():raise service.DomainError('试听尚未生成或已切换 API 账号',404)
    return path

def synthesize(text,voice,path):
    audio_format=PROVIDERS[provider()]['format']
    result=request('t2a_v2',{'model':'speech-2.8-hd','text':text,'stream':False,'language_boost':'Thai','output_format':'hex','voice_setting':{'voice_id':voice,'speed':1,'vol':1,'pitch':0},'audio_setting':{'sample_rate':32000,'bitrate':128000,'format':audio_format,'channel':1}})
    try:raw=bytes.fromhex(result['data']['audio'])
    except (KeyError,TypeError,ValueError):raise service.DomainError('MiniMax 未返回有效音频',502)
    if not 44<len(raw)<40*1024*1024:raise service.DomainError('MiniMax 音频大小异常',502)
    temporary=path.with_suffix('.input.'+audio_format);temporary.write_bytes(raw);rendered=path.with_suffix('.render.wav')
    outcome=subprocess.run([str(framework_intake.FFMPEG),'-v','error','-nostdin','-y','-protocol_whitelist','file,pipe','-f',audio_format,'-i',str(temporary),'-ar','32000','-ac','1','-c:a','pcm_s16le',str(rendered)],capture_output=True,timeout=60,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if outcome.returncode:raise service.DomainError('音频解码失败，请重试当前段')
    with wave.open(str(rendered),'rb') as audio:
        if audio.getnframes()==0:raise service.DomainError('返回的音频为空')
    rendered.replace(path)
    usage=result.get('extra_info',{}).get('usage_characters',len(text))
    usage_path=path.parent/'usage.json'
    records=json.loads(usage_path.read_text(encoding='utf-8')) if usage_path.exists() else {}
    records[path.name]={'provider':provider(),'model':'speech-2.8-hd','language':'Thai','voice_id':voice,'usage_characters':usage}
    service.atomic_json(usage_path,records)
    return usage

def combine(paths,target):
    times=[];frames=0
    with wave.open(str(target),'wb') as output:
        output.setparams((1,2,32000,0,'NONE','not compressed'))
        for p in paths:
            with wave.open(str(p),'rb') as audio:
                if (audio.getnchannels(),audio.getsampwidth(),audio.getframerate())!=(1,2,32000) or audio.getnframes()==0:raise service.DomainError('音轨格式不一致')
                count=audio.getnframes();output.writeframes(audio.readframes(count));times.append((frames/32000,(frames+count)/32000));frames+=count
    return times
