import test from 'node:test';
import assert from 'node:assert/strict';
import {requestJson,modelPayload,buildPrompt} from '../workbench/copy_ai.mjs';

const requests=[['https://fixture.invalid/v1/chat/completions',{}],['https://fixture.invalid/v1/responses',{}]];
const ok=()=>new Response(JSON.stringify({choices:[{message:{content:'{"lines":[]}'},finish_reason:'stop'}],usage:{total_tokens:2}}));
function harness(sequence){
  const calls=[],waits=[];
  return {calls,waits,options:{fetchFn:async url=>{calls.push(url);const item=sequence.shift();if(item instanceof Error)throw item;return typeof item==='function'?item():new Response('private body must never escape',{status:item});},wait:async ms=>waits.push(ms)}};
}
test('503 retries only current endpoint and preserves successful output',async()=>{
  const h=harness([503,ok]);const result=await requestJson(requests,h.options);
  assert.equal(result.attempts,2);assert.deepEqual(h.calls,[requests[0][0],requests[0][0]]);assert.deepEqual(h.waits,[5000]);
});
test('429 and network failures have exactly three attempts',async()=>{
  const h=harness([429,new Error('secret token at https://private.test'),503]);
  await assert.rejects(requestJson(requests,h.options),error=>error.message.includes('HTTP 503')&&!/secret|private|token/.test(error.message));
  assert.equal(h.calls.length,3);assert.deepEqual(h.waits,[5000,15000]);
});
for(const status of [401,403])test(`auth ${status} is definitive without retry`,async()=>{
  const h=harness([status]);await assert.rejects(requestJson(requests,h.options),/鉴权失败/);assert.equal(h.calls.length,1);
});
test('unsupported endpoint fallback shares retry budget',async()=>{
  const h=harness([404,503,ok]);const value=await requestJson(requests,h.options);
  assert.equal(value.attempts,3);assert.deepEqual(h.calls,[requests[0][0],requests[1][0],requests[1][0]]);
});
test('other definitive client errors do not repeat requests',async()=>{
  const h=harness([402]);await assert.rejects(requestJson(requests,h.options),/HTTP 402/);assert.equal(h.calls.length,1);
});
test('invalid JSON may retry within same bounded budget',async()=>{
  const invalid=()=>new Response(JSON.stringify({choices:[{message:{content:'not-json'}}]}));
  const h=harness([invalid,ok]);assert.equal((await requestJson(requests,h.options)).attempts,2);
});
test('truncation cannot silently commit partial output or repeatedly charge',async()=>{
  const h=harness([()=>new Response(JSON.stringify({choices:[{message:{content:'{"lines":[]}'},finish_reason:'length'}]}))]);
  await assert.rejects(requestJson(requests,h.options),/响应被截断/);assert.equal(h.calls.length,1);
});

for(const statuses of [[502,503],[503,504],[504,502]])test(`two gateway failures ${statuses} allow only final alternate attempt`,async()=>{
  const h=harness([...statuses,ok]),result=await requestJson(requests,h.options);
  assert.equal(result.attempts,3);assert.deepEqual(h.calls,[requests[0][0],requests[0][0],requests[1][0]]);
  assert.deepEqual(h.waits,[5000,15000]);
  assert.deepEqual(result.attempt_history.map(row=>row.endpoint),['chat_completions','chat_completions','responses']);
});
test('responses preference can fall back once to supported chat endpoint',async()=>{
  const reversed=requests.toReversed(),h=harness([503,503,ok]);
  const result=await requestJson(reversed,h.options);
  assert.deepEqual(h.calls,[reversed[0][0],reversed[0][0],reversed[1][0]]);
  assert.equal(result.attempt_history[2].endpoint,'chat_completions');
});
for(const sequence of [[503,new Error('private secret'),503],[429,429,429],[503,429,503],[500,500,500],[408,408,408]])test(`non-consecutive gateway/rate failures do not switch ${sequence.map(x=>x instanceof Error?'network':x)}`,async()=>{
  const h=harness(sequence);await assert.rejects(requestJson(requests,h.options));
  assert.deepEqual(h.calls,Array(3).fill(requests[0][0]));assert.deepEqual(h.waits,[5000,15000]);
});
for(const status of [400,404,405,422])test(`compatibility fallback ${status} never bounces back`,async()=>{
  const h=harness([status,503,503]);await assert.rejects(requestJson(requests,h.options));
  assert.deepEqual(h.calls,[requests[0][0],requests[1][0],requests[1][0]]);
});
test('single endpoint gateway failure stays within three requests',async()=>{
  const h=harness([503,503,503]);await assert.rejects(requestJson(requests.slice(0,1),h.options));
  assert.equal(h.calls.length,3);assert.deepEqual(h.waits,[5000,15000]);
});
const retryResponse=(header,status=503)=>()=>new Response('secret body',{status,headers:{'Retry-After':header}});
test('Retry-After seconds observes max of default and header with total waits bounded',async()=>{
  const h=harness([retryResponse('12'),retryResponse('2'),ok]);
  await requestJson(requests,h.options);assert.deepEqual(h.waits,[12000,15000]);
});
test('exact 15 seconds allowed and no wait follows last attempt',async()=>{
  const h=harness([retryResponse('15'),retryResponse('15'),retryResponse('15')]);
  await assert.rejects(requestJson(requests,h.options));assert.equal(h.calls.length,3);
  assert.deepEqual(h.waits,[15000,15000]);assert.ok(3*240000+h.waits.reduce((a,b)=>a+b,0)<760000);
});
for(const header of ['16','15.001','999999999999999999999999999999999999999999'])test(`Retry-After ${header} stops without premature retry`,async()=>{
  const h=harness([retryResponse(header)]);
  await assert.rejects(requestJson(requests,h.options),/要求稍后重试/);
  assert.equal(h.calls.length,1);assert.deepEqual(h.waits,[]);
});
test('Retry-After HTTP date uses injected clock',async()=>{
  const now=Date.parse('Thu, 15 Oct 2026 04:00:00 GMT');
  const h=harness([retryResponse(new Date(now+10000).toUTCString()),ok]);h.options.now=()=>now;
  await requestJson(requests,h.options);assert.deepEqual(h.waits,[10000]);
});
test('Retry-After later HTTP date stops immediately',async()=>{
  const now=Date.parse('Thu, 15 Oct 2026 04:00:00 GMT');
  const h=harness([retryResponse(new Date(now+16000).toUTCString())]);h.options.now=()=>now;
  await assert.rejects(requestJson(requests,h.options),/要求稍后重试/);
  assert.equal(h.calls.length,1);assert.deepEqual(h.waits,[]);
});
for(const header of ['Thu, 15 Oct 2026 03:59:00 GMT','invalid private header','-4','NaN'])test(`expired or invalid Retry-After uses default: ${header}`,async()=>{
  const h=harness([retryResponse(header),ok]);h.options.now=()=>Date.parse('Thu, 15 Oct 2026 04:00:00 GMT');
  await requestJson(requests,h.options);assert.deepEqual(h.waits,[5000]);
});
test('long Retry-After also stops compatibility fallback',async()=>{
  const h=harness([retryResponse('20',404)]);await assert.rejects(requestJson(requests,h.options),/稍后/);
  assert.equal(h.calls.length,1);assert.deepEqual(h.waits,[]);
});
test('auth remains definitive even with long Retry-After',async()=>{
  const h=harness([retryResponse('60',401)]);await assert.rejects(requestJson(requests,h.options),/鉴权失败/);
  assert.equal(h.calls.length,1);assert.deepEqual(h.waits,[]);
});
test('network and JSON failures wait five then fifteen seconds and expose only safe history',async()=>{
  const h=harness([new Error('Bearer private-token https://private.test'),()=>new Response('secret-json'),ok]);
  const result=await requestJson(requests,h.options);
  assert.deepEqual(h.waits,[5000,15000]);
  assert.deepEqual(result.attempt_history,[{attempt:1,endpoint:'chat_completions',category:'network'},{attempt:2,endpoint:'chat_completions',category:'json',status:200},{attempt:3,endpoint:'chat_completions',category:'success',status:200}]);
  assert.ok(!/private|secret|https|Bearer|token/.test(JSON.stringify(result.attempt_history)));
});
test('failure details never expose URLs, request headers, exception or response body',async()=>{
  const secrets=[['https://private-secret.test/v1/chat/completions?token=secret',{headers:{Authorization:'Bearer private-token'},body:'private-script'}]];
  const h=harness([new Error('private-secret'),503,503]);
  await assert.rejects(requestJson(secrets,h.options),error=>{
    assert.equal(error.attempts,3);assert.equal(error.attempt_history.length,3);
    assert.ok(!/private|secret|https|Bearer|token|script/.test(error.message+JSON.stringify(error.attempt_history)));
    assert.ok(error.message.length<300);return true;
  });
});

function repairFixture(){
  const lines=['line_20','line_2','line_18','line_1','line_5','line_10','line_3'].map((id,index)=>({id,zh:`理解${index}`,original:`原文${index}`,source_ids:[index+10,index+11],speaker_id:'S3'}));
  return {lines:[lines[1],lines[5]],context:{lines,product:'测试产品'},speakers:{S3:{label:'访谈者',role:'受访者'}},rules:[{source:'品牌','replacement':'GLIT'}],other_constraint:{preserve:true},repair:{attempt:1,feedback_version:1,rejected:[{id:lines[1].id,rejected_output:{id:lines[1].id,th:'พวกคุณยอม坐บนโถส้วมสกปรก BAD_OLD_THAI_SENTENCE'},errors:[{code:'chinese_in_th',characters:['坐'],message:'必须重新译为泰文'}]}]}};
}
test('translate repair prompt omits old bad sentence without mutating audit/cache input',()=>{
  const input=repairFixture(),before=structuredClone(input),prompt=buildPrompt('translate',input),model=modelPayload('translate',input);
  assert.deepEqual(input,before);
  assert.ok(!prompt.includes('BAD_OLD_THAI_SENTENCE'));
  assert.ok(!prompt.includes('พวกคุณยอม坐บนโถส้วมสกปรก'));
  assert.ok(prompt.includes('独立重译')&&prompt.includes('不对旧译文做局部润色'));
  assert.deepEqual(model.repair.rejected[0].errors,before.repair.rejected[0].errors);
  assert.ok(!('rejected_output' in model.repair.rejected[0]));
  assert.deepEqual(model.lines,before.lines);
  assert.deepEqual(model.speakers,before.speakers);
  assert.deepEqual(model.rules,before.rules);
  assert.deepEqual(model.other_constraint,before.other_constraint);
  assert.equal(model.context.product,'测试产品');
});
test('repair neighbors retain original context order and source ID arrays',()=>{
  const input=repairFixture(),model=modelPayload('translate',input);
  assert.deepEqual(model.context.lines.map(row=>row.id),['line_20','line_2','line_18','line_5','line_10','line_3']);
  assert.deepEqual(model.context.lines.map(row=>row.source_ids),[0,1,2,4,5,6].map(index=>input.context.lines[index].source_ids));
  assert.deepEqual(model.lines.map(row=>row.id),['line_2','line_10']);
});
test('normal translation and audit/classify payloads retain their full prior shape',()=>{
  const input=repairFixture();
  for(const mode of ['audit','classify']){
    assert.strictEqual(modelPayload(mode,input),input);
    assert.ok(buildPrompt(mode,input).includes('BAD_OLD_THAI_SENTENCE'));
    assert.equal(input.context.lines.length,7);
  }
  const regular=structuredClone(input);delete regular.repair;
  assert.strictEqual(modelPayload('translate',regular),regular);
  assert.ok(buildPrompt('translate',regular).endsWith(JSON.stringify(regular)));
});
