import test from 'node:test';
import assert from 'node:assert/strict';
import {pathToFileURL} from 'node:url';
import path from 'node:path';

const modulePath=process.env.FRAMEWORK_PATH_MODULE||path.resolve(import.meta.dirname,'../web/framework-path.js');
const {pathStatus,progressElapsed,progressHeadline}=await import(pathToFileURL(modulePath));

const data={available:false,current:false,status:'current_progress',progress:{stages:{
  source:{status:'complete',message:'原片可读取'},
  voice:{status:'complete',message:'40/40 段口播已就绪'},
  process:{status:'complete',message:'方案已应用'},
  alignment:{status:'complete',message:'40/40 段已确认'},
  project:{status:'acceptance_pending',message:'工程已生成，等待 CapCut 实机验收'},
}}};

test('current production progress overrides missing historical delivery registration',()=>{
  assert.deepEqual(pathStatus(data,'source'),{text:'原片可读取',tone:'ready'});
  assert.deepEqual(pathStatus(data,'alignment'),{text:'40/40 段已确认',tone:'ready'});
  assert.deepEqual(pathStatus(data,'project'),{text:'工程已生成，等待 CapCut 实机验收',tone:'pending'});
});

test('blocked progress remains visible and elapsed time never gets invented',()=>{
  const blocked=structuredClone(data);
  blocked.progress.stages.project={status:'blocked',message:'工程导出受阻'};
  assert.deepEqual(pathStatus(blocked,'project'),{text:'工程导出受阻',tone:'warning'});
  assert.equal(progressElapsed({elapsed_seconds:null}),'未记录');
  assert.equal(progressElapsed({elapsed_seconds:120.120622}),'2分00.12秒');
});

test('measured run shows actual machine, queue and target result',()=>{
  assert.equal(progressHeadline({measured_full_run:false}),'全流程用时尚未形成连续计时');
  assert.equal(progressHeadline({measured_full_run:true,machine_elapsed_seconds:287.5,queue_seconds:12.5,target_met:true}),
    '机器耗时 4分47.50秒 · 排队 12.50秒 · 达标');
});
