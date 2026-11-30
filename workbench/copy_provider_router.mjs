import fs from 'node:fs';
import path from 'node:path';

const DASHSCOPE_BASE_URL='https://dashscope.aliyuncs.com/compatible-mode/v1';
const DEFAULT_OPEN_MS=60000;
const DEFAULT_PROBE_MS=30000;

function clean(value){return String(value||'').trim();}

export function resolveProviderConfig(env=process.env){
  const requested=clean(env.COPY_TRANSLATION_PRIMARY_PROVIDER||'existing').toLowerCase();
  const provider=requested==='auto'?(clean(env.DASHSCOPE_API_KEY)?'dashscope':'existing'):requested;
  if(provider==='dashscope'){
    const apiKey=clean(env.DASHSCOPE_API_KEY);
    if(!apiKey)throw Error('未配置百炼官方 API Key，不能启用官方翻译主线路。');
    return {
      provider,
      apiKey,
      baseUrl:clean(env.DASHSCOPE_BASE_URL||DASHSCOPE_BASE_URL).replace(/\/+$/,''),
      model:clean(env.DASHSCOPE_TRANSLATION_MODEL||'qwen-plus'),
      endpointPreference:'chat',
    };
  }
  if(provider!=='existing')throw Error('翻译主线路配置无效，仅支持 dashscope、existing 或 auto。');
  const apiKey=clean(env.OPENAI_API_KEY);
  if(!apiKey)throw Error('未配置已有翻译服务。');
  return {
    provider,
    apiKey,
    baseUrl:clean(env.OPENAI_BASE_URL||'https://api.openai.com/v1').replace(/\/+$/,''),
    model:clean(env.OPENAI_TRANSLATION_MODEL||'gpt-4.1-mini'),
    endpointPreference:clean(env.OPENAI_ENDPOINT_PREFERENCE||'chat').toLowerCase(),
  };
}

function entry(state,provider){
  return state?.providers?.[provider]||{};
}

function normalized(state){
  return {version:1,providers:{...(state?.providers||{})}};
}

export function claimCircuitAttempt(state,provider,now=Date.now(),{probeMs=DEFAULT_PROBE_MS}={}){
  const next=normalized(state);
  const current={...entry(next,provider)};
  if(Number(current.openUntil||0)>now){
    return {allow:false,status:'open',retryAfterMs:Number(current.openUntil)-now,state:next};
  }
  if(Number(current.probeUntil||0)>now){
    return {allow:false,status:'probe_in_progress',retryAfterMs:Number(current.probeUntil)-now,state:next};
  }
  if(Number(current.openUntil||0)>0||Number(current.probeUntil||0)>0){
    current.openUntil=0;
    current.probeUntil=now+probeMs;
    current.status='half_open';
    next.providers[provider]=current;
    return {allow:true,status:'half_open',retryAfterMs:0,state:next};
  }
  current.status='closed';
  next.providers[provider]=current;
  return {allow:true,status:'closed',retryAfterMs:0,state:next};
}

export function recordCircuitOutcome(state,provider,outcome,now=Date.now(),{threshold=3,openMs=DEFAULT_OPEN_MS,weight=1}={}){
  const next=normalized(state);
  const current={...entry(next,provider)};
  if(outcome==='success'){
    next.providers[provider]={
      consecutiveFailures:0,openUntil:0,probeUntil:0,status:'closed',lastSuccessAt:now,lastFailureAt:Number(current.lastFailureAt||0),lastCategory:'',
    };
    return next;
  }
  current.lastFailureAt=now;
  current.lastCategory=outcome;
  if(outcome==='client_failure'){
    current.status='closed';
    current.openUntil=0;
    current.probeUntil=0;
    next.providers[provider]=current;
    return next;
  }
  if(outcome==='auth_failure'){
    current.consecutiveFailures=threshold;
    current.openUntil=now+openMs;
    current.probeUntil=0;
    current.status='open';
    next.providers[provider]=current;
    return next;
  }
  if(outcome==='transient_failure'){
    const halfOpen=Number(current.probeUntil||0)>0;
    const boundedWeight=Math.max(1,Math.min(threshold,Number.isFinite(Number(weight))?Math.floor(Number(weight)):1));
    current.consecutiveFailures=halfOpen?threshold:Number(current.consecutiveFailures||0)+boundedWeight;
    current.probeUntil=0;
    if(current.consecutiveFailures>=threshold){current.openUntil=now+openMs;current.status='open';}
    else {current.openUntil=0;current.status='closed';}
    next.providers[provider]=current;
    return next;
  }
  throw Error('未知的模型线路结果。');
}

export function sanitizeProviderState(state){
  const safe={version:1,providers:{}};
  for(const [provider,value] of Object.entries(state?.providers||{})){
    safe.providers[provider]={};
    for(const key of ['consecutiveFailures','openUntil','probeUntil','status','lastSuccessAt','lastFailureAt','lastCategory']){
      if(['string','number','boolean'].includes(typeof value?.[key]))safe.providers[provider][key]=value[key];
    }
  }
  return safe;
}

export function readProviderState(file){
  try{return sanitizeProviderState(JSON.parse(fs.readFileSync(file,'utf8')));}
  catch{return {version:1,providers:{}};}
}

export function writeProviderState(file,state){
  const safe=sanitizeProviderState(state);
  fs.mkdirSync(path.dirname(file),{recursive:true});
  const temporary=file+'.pending-'+process.pid;
  try{fs.writeFileSync(temporary,JSON.stringify(safe,null,2),'utf8');fs.renameSync(temporary,file);}
  finally{try{fs.unlinkSync(temporary);}catch{}}
  return safe;
}

export function providerOutcome(error,provider){
  const history=error?.primary_attempt_history||error?.attempt_history||[];
  if(!Array.isArray(history)||!history.length)return 'client_failure';
  if(history.some(item=>item?.status===401))return 'auth_failure';
  if(history.some(item=>item?.status===403&&!(provider==='existing'&&item?.provider_code==='bad_response_status_code')))return 'auth_failure';
  const transient=history.every(item=>{
    if(item?.category==='network')return true;
    if(item?.category!=='http')return false;
    if([408,429,502,503,504].includes(item.status))return true;
    if(item.status===403&&provider==='existing'&&item.provider_code==='bad_response_status_code')return true;
    return item.status===404&&['model_not_found','model_unavailable','unsupported_model'].includes(item.provider_code);
  });
  return transient?'transient_failure':'client_failure';
}
