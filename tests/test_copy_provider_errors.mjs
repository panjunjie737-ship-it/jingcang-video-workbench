import test from 'node:test';
import assert from 'node:assert/strict';
import {providerFailure,providerFailureMessage} from '../workbench/copy_transport_errors.mjs';
import {requestJson} from '../workbench/copy_ai.mjs';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {spawnSync} from 'node:child_process';
const fail=(type,status=500,extra={})=>new Response(JSON.stringify({error:{type,message:'Bearer private-token https://secret.invalid private-script',...extra}}),{status});
const requests=[['https://fixture.invalid/v1/chat/completions',{}],['https://fixture.invalid/v1/responses',{}]];
for(const type of ['model_not_found','invalid_request_error','invalid_api_key','insufficient_quota'])test(`safe category for ${type} with masked 500`,async()=>{
 const result=await providerFailure(fail(type));assert.ok(result);assert.equal(result.code,type);
 const text=providerFailureMessage(result,500);assert.ok(text);assert.doesNotMatch(text+JSON.stringify(result),/Bearer|private|https|secret/);
});
test('unknown error bodies and arbitrary params never escape',async()=>{
 assert.equal(await providerFailure(fail('private-secret')),null);
 assert.deepEqual(await providerFailure(fail('invalid_request_error',500,{param:'Authorization=private-token'})),{category:'invalid_request',code:'invalid_request_error'});
 assert.equal(await providerFailure(new Response('<html>secret</html>',{status:404})),null);
});
test('known parameter can help repair request compatibility',async()=>{
 assert.equal((await providerFailure(fail('unsupported_parameter',400,{param:'max_output_tokens'}))).parameter,'max_output_tokens');
});
test('oversized body discarded without persistence',async()=>{
 assert.equal(await providerFailure(new Response(JSON.stringify({error:{type:'model_not_found',message:'X'.repeat(70000)}}),{status:500})),null);
});
for(const type of ['model_not_found','invalid_request_error','invalid_api_key','insufficient_quota'])test(`definitive ${type} does not blindly retry 500 or switch protocol`,async()=>{
 let count=0;const waits=[];
 await assert.rejects(requestJson(requests,{fetchFn:async()=>{count++;return fail(type);},wait:async ms=>waits.push(ms)}),error=>{
  assert.match(error.message,new RegExp(type));assert.doesNotMatch(error.message,/private|Bearer|https|secret/);assert.equal(error.attempt_history[0].provider_code,type);return true;
});assert.equal(count,1);assert.deepEqual(waits,[]);
});
for(const type of ['model_not_found','invalid_request_error'])test(`CLI preserves safe ${type} diagnosis through stderr boundary`,()=>{
 const directory=fs.mkdtempSync(path.join(os.tmpdir(),'copy-cli-'));
 fs.mkdirSync(path.join(directory,'scripts/lib'),{recursive:true});
 fs.writeFileSync(path.join(directory,'scripts/lib/loadLocalEnv.mjs'),'export function loadLocalEnv(){}');
 fs.writeFileSync(path.join(directory,'scripts/openai_fetch_bootstrap.cjs'),`let calls=0;global.fetch=async()=>{require('node:fs').writeFileSync('calls.txt',String(++calls));return new Response(JSON.stringify({error:{type:${JSON.stringify(type)},message:'private-token private-script'}}),{status:500});};`);
 const input=path.join(directory,'input.json'),output=path.join(directory,'output.json');
 fs.writeFileSync(input,JSON.stringify({mode:'translate',payload:{lines:[{id:'L1',zh:'示例',speaker_id:'s1'}]}}));
 const result=spawnSync(process.execPath,[fileURLToPath(new URL('../workbench/copy_ai.mjs',import.meta.url)),directory,input,output],{encoding:'utf8',timeout:10000,windowsHide:true,env:{...process.env,OPENAI_API_KEY:'fixture-only',OPENAI_TRANSLATION_MODEL:'fixture-model',OPENAI_BASE_URL:'https://fixture.invalid/v1',AI_API_CALL_POLICY:'allowed',OPENAI_ENDPOINT_PREFERENCE:'chat'}});
 assert.equal(result.status,1);assert.match(result.stderr,new RegExp(type));assert.match(result.stderr,/翻译服务连接/);
 assert.doesNotMatch(result.stderr,/private-token|private-script|fixture-only/);assert.equal(fs.readFileSync(path.join(directory,'calls.txt'),'utf8'),type==='model_not_found'?'2':'1');assert.equal(fs.existsSync(output),false);
});

test('CLI preserves the classified transient gateway diagnosis through stderr',()=>{
 const directory=fs.mkdtempSync(path.join(os.tmpdir(),'copy-cli-gateway-'));
 fs.mkdirSync(path.join(directory,'scripts/lib'),{recursive:true});
 fs.writeFileSync(path.join(directory,'scripts/lib/loadLocalEnv.mjs'),'export function loadLocalEnv(){}');
 fs.writeFileSync(path.join(directory,'scripts/openai_fetch_bootstrap.cjs'),"let calls=0;global.fetch=async()=>{require('node:fs').writeFileSync('calls.txt',String(++calls));return new Response(JSON.stringify({error:{type:'new_api_error',message:'private-token private-script'}}),{status:404});};");
 const input=path.join(directory,'input.json'),output=path.join(directory,'output.json');
 fs.writeFileSync(input,JSON.stringify({mode:'classify',payload:{lines:[{id:'L1',zh:'示例',speaker_id:'s1'}]}}));
 const result=spawnSync(process.execPath,[fileURLToPath(new URL('../workbench/copy_ai.mjs',import.meta.url)),directory,input,output],{encoding:'utf8',timeout:10000,windowsHide:true,env:{...process.env,OPENAI_API_KEY:'fixture-only',OPENAI_TRANSLATION_MODEL:'fixture-model',OPENAI_BASE_URL:'https://fixture.invalid/v1',AI_API_CALL_POLICY:'allowed',OPENAI_ENDPOINT_PREFERENCE:'chat'}});
 assert.equal(result.status,1);assert.match(result.stderr,/new_api_error.*HTTP 404/);assert.match(result.stderr,/\u6587\u6848\u6a21\u578b\u7f51\u5173/);
 assert.doesNotMatch(result.stderr,/private-token|private-script|fixture-only/);assert.equal(fs.readFileSync(path.join(directory,'calls.txt'),'utf8'),'2');assert.equal(fs.existsSync(output),false);
});

test('CLI preserves an unclassified content-classification 403 diagnosis through stderr',()=>{
 const directory=fs.mkdtempSync(path.join(os.tmpdir(),'copy-cli-classify-403-'));
 fs.mkdirSync(path.join(directory,'scripts/lib'),{recursive:true});
 fs.writeFileSync(path.join(directory,'scripts/lib/loadLocalEnv.mjs'),'export function loadLocalEnv(){}');
 fs.writeFileSync(path.join(directory,'scripts/openai_fetch_bootstrap.cjs'),"global.fetch=async()=>new Response(JSON.stringify({error:{type:'private-unknown',message:'private-token private-script'}}),{status:403});");
 const input=path.join(directory,'input.json'),output=path.join(directory,'output.json');
 fs.writeFileSync(input,JSON.stringify({mode:'classify',payload:{lines:[{id:'L1',zh:'\u793a\u4f8b',speaker_id:'s1'}]}}));
 const result=spawnSync(process.execPath,[fileURLToPath(new URL('../workbench/copy_ai.mjs',import.meta.url)),directory,input,output],{encoding:'utf8',timeout:10000,windowsHide:true,env:{...process.env,OPENAI_API_KEY:'fixture-only',OPENAI_TRANSLATION_MODEL:'fixture-model',OPENAI_BASE_URL:'https://fixture.invalid/v1',AI_API_CALL_POLICY:'allowed',OPENAI_ENDPOINT_PREFERENCE:'chat'}});
 assert.equal(result.status,1);assert.match(result.stderr,/\u5185\u5bb9\u5206\u7c7b\u6a21\u578b\u8fde\u63a5\u8fd4\u56de HTTP 403/);
 assert.doesNotMatch(result.stderr,/private-token|private-script|fixture-only/);assert.equal(fs.existsSync(output),false);
});
