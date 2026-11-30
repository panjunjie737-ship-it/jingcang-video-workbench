import test from 'node:test';
import assert from 'node:assert/strict';
import {requestWithFallback} from '../workbench/copy_ai.mjs';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {spawnSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';

const primary=[['https://primary.invalid/v1/chat/completions',{}]];
const fallback=[['http://127.0.0.1:8768/v1/chat/completions',{}]];
const ok=()=>new Response(JSON.stringify({choices:[{message:{content:'{"lines":[]}'},finish_reason:'stop'}]}));
const fail=(status,type)=>new Response(JSON.stringify({error:{type,message:'private-token private-body'}}),{status});

test('definitive primary gateway failure uses configured local fallback once',async()=>{
  const calls=[];
  const result=await requestWithFallback(primary,fallback,{
    primary:{wait:async()=>{},fetchFn:async url=>{calls.push(url);return fail(403,'bad_response_status_code');}},
    fallback:{wait:async()=>{},fetchFn:async url=>{calls.push(url);return ok();}},
  });
  assert.equal(result.provider,'fallback');
  assert.deepEqual(calls,[primary[0][0],fallback[0][0]]);
});

test('invalid request does not hide a local code/configuration defect behind fallback',async()=>{
  let fallbackCalls=0;
  await assert.rejects(requestWithFallback(primary,fallback,{
    primary:{wait:async()=>{},fetchFn:async()=>fail(400,'invalid_request_error')},
    fallback:{wait:async()=>{},fetchFn:async()=>{fallbackCalls++;return ok();}},
  }),/invalid_request_error/);
  assert.equal(fallbackCalls,0);
});

test('successful primary result never starts the local fallback',async()=>{
  let fallbackCalls=0;
  const result=await requestWithFallback(primary,fallback,{
    primary:{fetchFn:async()=>ok()},
    fallback:{fetchFn:async()=>{fallbackCalls++;return ok();}},
  });
  assert.equal(result.provider,'primary');
  assert.equal(fallbackCalls,0);
});

test('both failures remain sanitized',async()=>{
  await assert.rejects(requestWithFallback(primary,fallback,{
    primary:{wait:async()=>{},fetchFn:async()=>fail(503,'model_not_found')},
    fallback:{wait:async()=>{},fetchFn:async()=>{throw Error('private-token https://secret.invalid');}},
  }),error=>{
    assert.match(error.message,/本地备用翻译未完成/);
    assert.doesNotMatch(error.message,/private|secret|https|token/);
    return true;
  });
});

test('CLI switches to configured local endpoint and records the actual model',()=>{
  const directory=fs.mkdtempSync(path.join(os.tmpdir(),'copy-local-fallback-'));
  fs.mkdirSync(path.join(directory,'scripts/lib'),{recursive:true});
  fs.writeFileSync(path.join(directory,'scripts/lib/loadLocalEnv.mjs'),'export function loadLocalEnv(){}');
  fs.writeFileSync(path.join(directory,'scripts/openai_fetch_bootstrap.cjs'),String.raw`
global.fetch=async url=>{
  require('node:fs').appendFileSync('calls.txt',url+'\n');
  if(url.startsWith('https://primary.invalid/'))return new Response(JSON.stringify({error:{type:'bad_response_status_code',message:'private'}}),{status:403});
  return new Response(JSON.stringify({choices:[{message:{content:'{"lines":[{"id":"L1","th":"ตัวอย่าง"}]}'},finish_reason:'stop'}]}));
};`);
  const input=path.join(directory,'input.json'),output=path.join(directory,'output.json');
  fs.writeFileSync(input,JSON.stringify({mode:'translate',payload:{lines:[{id:'L1',zh:'示例',speaker_id:'s1'}]}}));
  const result=spawnSync(process.execPath,[fileURLToPath(new URL('../workbench/copy_ai.mjs',import.meta.url)),directory,input,output],{
    encoding:'utf8',timeout:10000,windowsHide:true,
    env:{...process.env,OPENAI_API_KEY:'primary-only',OPENAI_TRANSLATION_MODEL:'primary-model',OPENAI_BASE_URL:'https://primary.invalid/v1',AI_API_CALL_POLICY:'allowed',OPENAI_ENDPOINT_PREFERENCE:'chat',OPENAI_TRANSLATION_FALLBACK_BASE_URL:'http://127.0.0.1:8768/v1',OPENAI_TRANSLATION_FALLBACK_MODEL:'local-model',OPENAI_TRANSLATION_FALLBACK_API_KEY:'local-only'},
  });
  assert.equal(result.status,0,result.stderr);
  const saved=JSON.parse(fs.readFileSync(output,'utf8'));
  assert.equal(saved.provider,'fallback');
  assert.equal(saved.model,'local-model');
  assert.deepEqual(fs.readFileSync(path.join(directory,'calls.txt'),'utf8').trim().split(/\r?\n/),['https://primary.invalid/v1/chat/completions','http://127.0.0.1:8768/v1/chat/completions']);
});
