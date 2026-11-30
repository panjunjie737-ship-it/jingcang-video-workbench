import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {spawnSync} from 'node:child_process';
import {requestJson} from '../workbench/copy_ai.mjs';
import {confirmRequestedModelAvailable} from '../workbench/copy_transport_errors.mjs';

const options={method:'POST',headers:{Authorization:'Bearer private-fixture-key'},body:JSON.stringify({model:'fixture-model',messages:[{content:'private-script'}]})};
const requests=[['https://fixture.invalid/sub/v1/chat/completions',options],['https://fixture.invalid/sub/v1/responses',options]];
const fail=(status=500,type='model_not_found',headers={})=>new Response(JSON.stringify({error:{type,message:'private-key private-script https://secret.invalid'}}),{status,headers});
const ok=()=>new Response(JSON.stringify({choices:[{message:{content:'{"lines":[]}'}}]}),{status:200});
const list=(ids=['fixture-model'])=>new Response(JSON.stringify({data:ids.map(id=>({id}))}),{status:200});
const privatePattern=/private-|Bearer|https:\/\/|fixture\.invalid|secret/;

test('one confirmation recovers on the same endpoint and shares the POST budget',async()=>{
 const calls=[],waits=[];let checks=0;
 const result=await requestJson(requests,{fetchFn:async(...r)=>{calls.push(r);return calls.length===1?fail():ok();},wait:async ms=>waits.push(ms),confirmModelAvailable:async request=>{checks++;assert.equal(request,requests[0]);return true;}});
 assert.equal(checks,1);assert.equal(result.attempts,2);assert.equal(calls.length,2);
 assert.deepEqual(calls.map(r=>r[0]),[requests[0][0],requests[0][0]]);assert.deepEqual(waits,[5000]);
 assert.equal(result.attempt_history[0].model_available,true);assert.doesNotMatch(JSON.stringify(result.attempt_history),privatePattern);
});

test('a listed model that stays unavailable stops after three same-endpoint POSTs',async()=>{
 const calls=[],waits=[];let checks=0;
 await assert.rejects(requestJson(requests,{fetchFn:async(...r)=>{calls.push(r);return fail([500,404,503][calls.length-1]);},wait:async ms=>waits.push(ms),confirmModelAvailable:async()=>{checks++;return true;}}),error=>{
  assert.equal(error.attempts,3);assert.doesNotMatch(error.message+JSON.stringify(error.attempt_history),privatePattern);return true;
 });
 assert.equal(checks,1);assert.deepEqual(calls.map(r=>r[0]),Array(3).fill(requests[0][0]));assert.deepEqual(waits,[5000,15000]);
});

for(const answer of [false,'true',null,'throw'])test(`failed or nonboolean confirmation ${answer} never retries`,async()=>{
 let posts=0,checks=0;const waits=[];
 await assert.rejects(requestJson(requests,{fetchFn:async()=>{posts++;return fail();},wait:async ms=>waits.push(ms),confirmModelAvailable:async()=>{checks++;if(answer==='throw')throw Error('private-key https://secret.invalid');return answer;}}),error=>{assert.match(error.message,/model_not_found/);assert.doesNotMatch(error.message,privatePattern);return true;});
 assert.equal(posts,1);assert.equal(checks,1);assert.deepEqual(waits,[]);
});

for(const [status,type] of [[401,'model_not_found'],[403,'model_not_found'],[500,'invalid_api_key'],[500,'insufficient_quota'],[500,'invalid_request_error'],[400,'model_not_found'],[422,'model_not_found']])test(`definitive ${status}/${type} never probes or retries`,async()=>{
 let posts=0;await assert.rejects(requestJson(requests,{fetchFn:async()=>{posts++;return fail(status,type);},wait:async()=>assert.fail('no wait'),confirmModelAvailable:async()=>assert.fail('no model probe')}));assert.equal(posts,1);
});

test('model recovery cannot switch protocols on a later unknown 404',async()=>{
 const calls=[];await assert.rejects(requestJson(requests,{fetchFn:async(...r)=>{calls.push(r);return calls.length===1?fail():new Response('{}',{status:404});},wait:async()=>{},confirmModelAvailable:async()=>true}));
 assert.equal(calls.length,2);assert.ok(calls.every(r=>r[0]===requests[0][0]));
});

test('spent POST budget does not issue an unusable model probe',async()=>{
 let posts=0;await assert.rejects(requestJson(requests,{fetchFn:async()=>{posts++;if(posts<3)throw Error('network');return fail();},wait:async()=>{},confirmModelAvailable:async()=>assert.fail('no retry budget remains')}));assert.equal(posts,3);
});

test('long Retry-After stops before model probing and short value is respected',async()=>{
 let posts=0;await assert.rejects(requestJson(requests,{fetchFn:async()=>{posts++;return fail(500,'model_not_found',{'retry-after':'16'});},wait:async()=>assert.fail('no wait'),confirmModelAvailable:async()=>assert.fail('no probe')}),/Retry-After/);assert.equal(posts,1);
 const waits=[];posts=0;await requestJson(requests,{fetchFn:async()=>++posts===1?fail(500,'model_not_found',{'retry-after':'10'}):ok(),wait:async ms=>waits.push(ms),confirmModelAvailable:async()=>true});assert.deepEqual(waits,[10000]);
});

test('availability GET preserves exact base and auth but never sends the script',async()=>{
 for(const request of requests){
  let calls=0;assert.equal(await confirmRequestedModelAvailable(request,{fetchFn:async(url,init)=>{
   calls++;assert.equal(url,'https://fixture.invalid/sub/v1/models');assert.equal(init.method,'GET');assert.equal(init.headers.Authorization,options.headers.Authorization);
   assert.equal(init.body,undefined);assert.equal(init.redirect,'error');assert.ok(init.signal instanceof AbortSignal);return list();
  }}),true);assert.equal(calls,1);
 }
});

for(const ids of [[],['fixture-model-v2'],['FIXTURE-MODEL'],[' fixture-model']])test(`model list requires exact ID ${JSON.stringify(ids)}`,async()=>{
 assert.equal(await confirmRequestedModelAvailable(requests[0],{fetchFn:async()=>list(ids)}),false);
});

test('invalid, oversized, unauthorized and failed model listings return only false',async()=>{
 for(const response of [new Response('{}'),new Response('broken'),new Response(JSON.stringify({data:[{id:'fixture-model'}]}),{status:401}),new Response(JSON.stringify({data:[{id:'fixture-model',description:'x'.repeat(70000)}]}))]){
  assert.equal(await confirmRequestedModelAvailable(requests[0],{fetchFn:async()=>response}),false);
 }
 assert.equal(await confirmRequestedModelAvailable(requests[0],{fetchFn:async()=>{throw Error('private-key https://secret.invalid');}}),false);
});

test('invalid request locations never send a model probe and supplied data is unchanged',async()=>{
 const before=JSON.stringify(requests);
 for(const address of ['https://user:pass@fixture.invalid/v1/chat/completions','https://fixture.invalid/v1/chat/completions?q=private','https://fixture.invalid/v1/other']){
  assert.equal(await confirmRequestedModelAvailable([address,options],{fetchFn:async()=>assert.fail('invalid destination')}),false);
 }
 assert.equal(await confirmRequestedModelAvailable([requests[0][0],{...options,headers:{}}],{fetchFn:async()=>assert.fail('no auth')}),false);
 assert.equal(JSON.stringify(requests),before);
});

test('model probe has its own bounded timeout signal',async()=>{
 assert.equal(await confirmRequestedModelAvailable(requests[0],{timeoutMs:5,fetchFn:async(url,init)=>new Promise((resolve,reject)=>{
  init.signal.addEventListener('abort',()=>reject(Error('private timeout')),{once:true});setTimeout(()=>resolve(list()),30);
 })}),false);
});

test('model deadline also bounds transports and body readers that ignore abort',async()=>{
 assert.equal(await confirmRequestedModelAvailable(requests[0],{timeoutMs:5,fetchFn:async()=>new Promise(()=>{})}),false);
 assert.equal(await confirmRequestedModelAvailable(requests[0],{timeoutMs:5,fetchFn:async()=>({ok:true,body:{getReader:()=>({read:()=>new Promise(()=>{}),releaseLock(){}})}})}),false);
});

for(const scenario of ['success','exhausted','missing'])test(`CLI model recovery ${scenario} uses one safe GET and saves only real success`,()=>{
 const directory=fs.mkdtempSync(path.join(os.tmpdir(),'copy-model-cli-'));
 fs.mkdirSync(path.join(directory,'scripts/lib'),{recursive:true});
 fs.writeFileSync(path.join(directory,'scripts/lib/loadLocalEnv.mjs'),'export function loadLocalEnv(){}');
 fs.writeFileSync(path.join(directory,'scripts/openai_fetch_bootstrap.cjs'),`
 const fs=require('node:fs'),realTimeout=global.setTimeout;global.setTimeout=(fn,ms,...args)=>realTimeout(fn,Math.min(ms,1),...args);
 let posts=0;const calls=[];global.fetch=async(url,init={})=>{const method=init.method||'GET';calls.push({method,path:new URL(url).pathname,model:method==='POST'?JSON.parse(init.body).model:null});fs.writeFileSync('calls.json',JSON.stringify(calls));
 if(method==='GET')return new Response(JSON.stringify({data:${scenario==='missing'?'[]':'[{id:"fixture-model"}]'}}));
 posts++;if(${JSON.stringify(scenario)}==='success'&&posts===2)return new Response(JSON.stringify({choices:[{message:{content:'{"lines":[{"id":"L1","th":"ข้อความ"}]}'}}]}));
 return new Response(JSON.stringify({error:{type:'model_not_found',message:'private-key private-script https://secret.invalid'}}),{status:500});};`);
 const input=path.join(directory,'input.json'),output=path.join(directory,'output.json');
 fs.writeFileSync(input,JSON.stringify({mode:'translate',payload:{lines:[{id:'L1',zh:'示例',speaker_id:'s1'}]}}));
 const result=spawnSync(process.execPath,[fileURLToPath(new URL('../workbench/copy_ai.mjs',import.meta.url)),directory,input,output],{encoding:'utf8',timeout:10000,windowsHide:true,env:{...process.env,OPENAI_API_KEY:'fixture-only',OPENAI_TRANSLATION_MODEL:'fixture-model',OPENAI_BASE_URL:'https://fixture.invalid/sub/v1',AI_API_CALL_POLICY:'allowed',OPENAI_ENDPOINT_PREFERENCE:'chat'}});
 const calls=JSON.parse(fs.readFileSync(path.join(directory,'calls.json'),'utf8'));
 assert.equal(calls.filter(c=>c.method==='GET').length,1);assert.ok(calls.filter(c=>c.method==='POST').every(c=>c.path==='/sub/v1/chat/completions'&&c.model==='fixture-model'));
 assert.equal(calls.filter(c=>c.method==='POST').length,scenario==='success'?2:scenario==='exhausted'?3:1);
 assert.doesNotMatch(result.stderr+result.stdout,/private-key|private-script|fixture-only|secret\.invalid/);
 assert.equal(result.status,scenario==='success'?0:1);assert.equal(fs.existsSync(output),scenario==='success');
 if(scenario==='success')assert.equal(JSON.parse(fs.readFileSync(output,'utf8')).attempts,2);
});
