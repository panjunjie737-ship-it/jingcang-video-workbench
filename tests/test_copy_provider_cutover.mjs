import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {spawnSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';

const worker=fileURLToPath(new URL('../workbench/copy_ai.mjs',import.meta.url));

function fixture(){
  const directory=fs.mkdtempSync(path.join(os.tmpdir(),'copy-provider-cutover-'));
  fs.mkdirSync(path.join(directory,'scripts/lib'),{recursive:true});
  fs.writeFileSync(path.join(directory,'scripts/lib/loadLocalEnv.mjs'),'export function loadLocalEnv(){}');
  fs.writeFileSync(path.join(directory,'scripts/openai_fetch_bootstrap.cjs'),String.raw`
global.fetch=async (url,options={})=>{
  const body=JSON.parse(options.body||'{}');
  require('node:fs').appendFileSync('calls.jsonl',JSON.stringify({url,authorization:new Headers(options.headers||{}).get('authorization'),body})+'\n');
  const content=body.model==='qwen-mt-fixture'?'ตัวอย่าง':'{"lines":[{"id":"L1","th":"ตัวอย่าง"}]}';
  return new Response(JSON.stringify({choices:[{message:{content},finish_reason:'stop'}]}));
};`);
  const input=path.join(directory,'input.json'),output=path.join(directory,'output.json'),state=path.join(directory,'provider-health.json');
  fs.writeFileSync(input,JSON.stringify({mode:'translate',payload:{lines:[{id:'L1',zh:'这么好用的眼膜',speaker_id:'s1'}]}}));
  return {directory,input,output,state};
}

function run(f,extra={}){
  return spawnSync(process.execPath,[worker,f.directory,f.input,f.output],{
    encoding:'utf8',timeout:10000,windowsHide:true,
    env:{...process.env,AI_API_CALL_POLICY:'allowed',COPY_PROVIDER_STATE_FILE:f.state,...extra},
  });
}

test('CLI sends official mode only to DashScope and records the selected provider',()=>{
  const f=fixture();
  const result=run(f,{
    COPY_TRANSLATION_PRIMARY_PROVIDER:'dashscope',
    DASHSCOPE_API_KEY:'dashscope-fixture-key',
    DASHSCOPE_BASE_URL:'https://dashscope.fixture/compatible-mode/v1',
    DASHSCOPE_TRANSLATION_MODEL:'qwen-plus-fixture',
    DASHSCOPE_MT_MODEL:'qwen-mt-fixture',
    OPENAI_API_KEY:'legacy-fixture-key',OPENAI_BASE_URL:'https://legacy.fixture/v1',OPENAI_TRANSLATION_MODEL:'legacy-model',
  });
  assert.equal(result.status,0,result.stderr);
  const calls=fs.readFileSync(path.join(f.directory,'calls.jsonl'),'utf8').trim().split(/\r?\n/).map(JSON.parse);
  assert.deepEqual(calls.map(({url,authorization})=>({url,authorization})),[{url:'https://dashscope.fixture/compatible-mode/v1/chat/completions',authorization:'Bearer dashscope-fixture-key'}]);
  assert.equal(calls[0].body.max_tokens,undefined);
  assert.equal(calls[0].body.max_completion_tokens,undefined);
  assert.equal(calls[0].body.model,'qwen-mt-fixture');
  assert.deepEqual(calls[0].body.messages,[{role:'user',content:'这么好用的眼膜'}]);
  assert.deepEqual(calls[0].body.translation_options,{source_lang:'Chinese',target_lang:'Thai',domains:'Spoken ecommerce video dialogue. Preserve confirmed meaning, numbers, product claims and Latin brand names. Use natural Thai.',terms:[{source:'眼膜',target:'แผ่นมาสก์ใต้ตา'}]});
  assert.equal(calls[0].body.enable_thinking,undefined);
  assert.equal(calls[0].body.response_format,undefined);
  const saved=JSON.parse(fs.readFileSync(f.output,'utf8'));
  assert.equal(saved.provider,'primary');
  assert.equal(saved.primary_provider,'dashscope');
  assert.equal(saved.model,'qwen-mt-fixture');
  assert.equal(JSON.parse(fs.readFileSync(f.state,'utf8')).providers.dashscope.status,'closed');
});

test('semantic Thai repair uses the instruction-following model instead of repeating deterministic MT',()=>{
  const f=fixture();
  fs.writeFileSync(f.input,JSON.stringify({mode:'repair_translation',payload:{
    lines:[{id:'L1',zh:'直接秒杀那些四位数的大牌香水。',th:'น้ำหอมแบรนด์เนมกำลังลดราคา',speaker_id:'s1',issues:[{kind:'meaning',quote:'直接秒杀',reason:'泰文误写成降价，遗漏竞争优势。',suggestion:''}],meaning_decisions:[]}],
    context:{lines:[{id:'L1',zh:'直接秒杀那些四位数的大牌香水。',speaker_id:'s1'}]},speakers:{s1:{label:'旁白',role:'带货旁白'}},rules:[],
  }}));
  const result=run(f,{
    COPY_TRANSLATION_PRIMARY_PROVIDER:'dashscope',DASHSCOPE_API_KEY:'dashscope-fixture-key',
    DASHSCOPE_BASE_URL:'https://dashscope.fixture/compatible-mode/v1',
    DASHSCOPE_TRANSLATION_MODEL:'qwen-plus-fixture',DASHSCOPE_MT_MODEL:'qwen-mt-fixture',
  });
  assert.equal(result.status,0,result.stderr);
  const call=JSON.parse(fs.readFileSync(path.join(f.directory,'calls.jsonl'),'utf8').trim().split(/\r?\n/)[0]);
  assert.equal(call.body.model,'qwen-plus-fixture');
  assert.equal(call.body.translation_options,undefined);
  assert.match(call.body.messages[1].content,/只修改泰文/);
  assert.match(call.body.messages[1].content,/遗漏竞争优势/);
});

test('CLI never borrows the legacy gateway key when explicit official mode has no key',()=>{
  const f=fixture();
  const result=run(f,{
    COPY_TRANSLATION_PRIMARY_PROVIDER:'dashscope',
    DASHSCOPE_API_KEY:'',
    OPENAI_API_KEY:'legacy-fixture-key',OPENAI_BASE_URL:'https://legacy.fixture/v1',
  });
  assert.notEqual(result.status,0);
  assert.match(result.stderr,/百炼.*API Key/);
  assert.equal(fs.existsSync(path.join(f.directory,'calls.jsonl')),false);
});

test('an open online circuit skips the online request and uses only the local sentence fallback',()=>{
  const f=fixture();
  fs.writeFileSync(f.state,JSON.stringify({version:1,providers:{dashscope:{consecutiveFailures:3,openUntil:Date.now()+60000,probeUntil:0,status:'open'}}}));
  const result=run(f,{
    COPY_TRANSLATION_PRIMARY_PROVIDER:'dashscope',DASHSCOPE_API_KEY:'dashscope-fixture-key',
    DASHSCOPE_BASE_URL:'https://dashscope.fixture/compatible-mode/v1',
    OPENAI_TRANSLATION_FALLBACK_BASE_URL:'http://127.0.0.1:8768/v1',OPENAI_TRANSLATION_FALLBACK_MODEL:'local-fixture',OPENAI_TRANSLATION_FALLBACK_API_KEY:'local-fixture-key',
  });
  assert.equal(result.status,0,result.stderr);
  const calls=fs.readFileSync(path.join(f.directory,'calls.jsonl'),'utf8').trim().split(/\r?\n/).map(JSON.parse);
  assert.deepEqual(calls.map(({url,authorization})=>({url,authorization})),[{url:'http://127.0.0.1:8768/v1/chat/completions',authorization:'Bearer local-fixture-key'}]);
  const saved=JSON.parse(fs.readFileSync(f.output,'utf8'));
  assert.equal(saved.provider,'fallback');
  assert.equal(saved.primary_provider,'dashscope');
  assert.equal(saved.primary_skipped_circuit,true);
});

test('existing provider keeps its established chat request parameter contract',()=>{
  const f=fixture();
  const result=run(f,{
    COPY_TRANSLATION_PRIMARY_PROVIDER:'existing',
    OPENAI_API_KEY:'legacy-fixture-key',OPENAI_BASE_URL:'https://legacy.fixture/v1',OPENAI_TRANSLATION_MODEL:'legacy-non-gpt-model',OPENAI_ENDPOINT_PREFERENCE:'chat',
  });
  assert.equal(result.status,0,result.stderr);
  const call=JSON.parse(fs.readFileSync(path.join(f.directory,'calls.jsonl'),'utf8').trim().split(/\r?\n/)[0]);
  assert.equal(call.body.max_completion_tokens,10000);
  assert.equal(call.body.max_tokens,undefined);
});

test('copy-specific policy enables translation while the global AI policy stays off',()=>{
  const f=fixture();
  const result=run(f,{
    AI_API_CALL_POLICY:'off',MATERIAL_COPY_AI_POLICY:'allowed',
    COPY_TRANSLATION_PRIMARY_PROVIDER:'dashscope',
    DASHSCOPE_API_KEY:'dashscope-fixture-key',
    DASHSCOPE_BASE_URL:'https://dashscope.fixture/compatible-mode/v1',
    DASHSCOPE_TRANSLATION_MODEL:'qwen-plus-fixture',
    DASHSCOPE_MT_MODEL:'qwen-mt-fixture',
  });
  assert.equal(result.status,0,result.stderr);
  assert.equal(fs.existsSync(path.join(f.directory,'calls.jsonl')),true);
});
