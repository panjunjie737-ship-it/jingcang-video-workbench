// Only allowlisted provider categories are exposed. Never persist raw errors,
// URLs, request IDs, credentials, or model/provider supplied message strings.
const types=new Map([
 ['model_not_found','model_unavailable'],['model_not_supported','model_unavailable'],['unsupported_model','model_unavailable'],
 ['invalid_request_error','invalid_request'],['invalid_request','invalid_request'],['unsupported_parameter','invalid_request'],['unsupported_value','invalid_request'],
 ['invalid_api_key','authentication'],['authentication_error','authentication'],['insufficient_quota','quota'],['quota_exceeded','quota'],
 ['rate_limit_exceeded','rate_limit'],['rate_limit_error','rate_limit'],
 ['new_api_error','service_unavailable']
]);
const parameters=new Set(['model','input','messages','response_format','max_tokens','max_completion_tokens','max_output_tokens','temperature','reasoning','reasoning_effort','stream']);
// Read-only availability check. The request supplies the exact base, model and
// authorization; never follow redirects, log a response, or probe another host.
export async function confirmRequestedModelAvailable(request,{fetchFn=globalThis.fetch,timeoutMs=20000}={}){
 const controller=new AbortController();let timer;
 try{return await Promise.race([(async()=>{try{
  if(!Array.isArray(request)||request.length!==2)return false;
  const [address,options]=request,url=new URL(address);
  if(!['http:','https:'].includes(url.protocol)||url.username||url.password||url.search||url.hash)return false;
  if(String(options?.method||'POST').toUpperCase()!=='POST'||!/(?:\/chat\/completions|\/responses)\/?$/.test(url.pathname))return false;
  const model=JSON.parse(options.body)?.model,authorization=new Headers(options.headers).get('authorization');
  if(typeof model!=='string'||!model||!authorization)return false;
  url.pathname=url.pathname.replace(/(?:\/chat\/completions|\/responses)\/?$/,'/models');
  const response=await fetchFn(url.href,{method:'GET',headers:{Authorization:authorization,Accept:'application/json'},redirect:'error',signal:controller.signal});
  if(!response.ok)return false;
  let value;
  if(response.body?.getReader){
   const reader=response.body.getReader(),decoder=new TextDecoder();let raw='',bytes=0;
   try{while(true){const part=await reader.read();if(part.done)break;bytes+=part.value.byteLength;if(bytes>65536){await reader.cancel();return false;}raw+=decoder.decode(part.value,{stream:true});}raw+=decoder.decode();}finally{reader.releaseLock();}
   value=JSON.parse(raw);
  }else{
   value=await response.json();if(JSON.stringify(value).length>65536)return false;
  }
  return Array.isArray(value?.data)&&value.data.some(item=>item&&typeof item==='object'&&item.id===model);
 }catch{return false;}})(),new Promise(resolve=>{timer=setTimeout(()=>{controller.abort();resolve(false);},Math.max(1,Math.min(20000,Number.isFinite(timeoutMs)?timeoutMs:20000)));})]);}
 finally{clearTimeout(timer);controller.abort();}
}
export async function providerFailure(response){
 try{
  let raw='';
  if(response.body?.getReader){
   const reader=response.body.getReader(),decoder=new TextDecoder();let bytes=0;
   try{while(true){const part=await reader.read();if(part.done)break;bytes+=part.value.byteLength;if(bytes>65536){await reader.cancel();return null;}raw+=decoder.decode(part.value,{stream:true});}raw+=decoder.decode();}finally{reader.releaseLock();}
  }else if(response.json){const value=await response.json();raw=JSON.stringify(value);if(raw.length>65536)return null;}
  const value=JSON.parse(raw),error=value?.error&&typeof value.error==='object'?value.error:value;
  // Prefer the specific provider code over its generic envelope type. Some
  // gateways wrap model_not_found in new_api_error; reporting only the outer
  // type hides the actionable model routing failure.
  const fields=[error?.code,error?.type,value?.code];
  const known=fields.find(v=>typeof v==='string'&&types.has(v));
  if(!known)return null;
  return {category:types.get(known),code:known,...(parameters.has(error?.param)?{parameter:error.param}:{})};
 }catch{return null;}
}
export function providerFailureMessage(failure,status){
 const code=`${failure.code}，HTTP ${status}`;
 if(failure.category==='service_unavailable')return '\u6587\u6848\u6a21\u578b\u7f51\u5173\u6682\u65f6\u4e0d\u53ef\u7528\uff08'+code+'\uff09\uff1b\u672c\u6279\u5df2\u505c\u6b62\uff0c\u539f\u6587\u4e0e\u5df2\u5b8c\u6210\u7ed3\u679c\u4fdd\u7559\uff0c\u53ef\u7a0d\u540e\u7eed\u8dd1\u3002';
 if(failure.category==='model_unavailable')return `翻译服务连接暂未完成所选模型的请求（${code}）；当前连接未确认恢复，已有文案与结果已保留。`;
 if(failure.category==='invalid_request')return `翻译服务连接拒绝请求参数（${code}${failure.parameter?'，参数 '+failure.parameter:''}）。需核对接口兼容性；本次已停止重复请求，已有结果已保留。`;
 if(failure.category==='authentication')return `翻译服务鉴权失败（${code}），请核对已有连接；已保存文案不受影响。`;
 if(failure.category==='quota')return `翻译服务返回额度不足（${code}），请核对该连接额度；已有结果已保留。`;
 return null;
}
