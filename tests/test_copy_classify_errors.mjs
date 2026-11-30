import test from 'node:test';
import assert from 'node:assert/strict';
import {requestJson} from '../workbench/copy_ai.mjs';
const requests=[['https://fixture.invalid/v1/chat/completions',{}],['https://fixture.invalid/v1/responses',{}]];
const rejected=(type='access_denied')=>new Response(JSON.stringify({error:{type,message:'private token and gateway details'}}),{status:403});
test('classification 403 without a recognized provider code stays diagnostically ambiguous and makes one request',async()=>{
  let calls=0;
  await assert.rejects(requestJson(requests,{classification:true,fetchFn:async()=>{calls++;return rejected();}}),error=>{
    assert.match(error.message,/HTTP 403/);assert.match(error.message,/无法区分密钥鉴权、模型权限或网关访问策略/);
    assert.doesNotMatch(error.message,/private|token|gateway|https/);assert.equal(error.attempt_history.length,1);return true;
  });
  assert.equal(calls,1);
});
test('classification 403 with a known invalid key keeps the specific authentication diagnosis',async()=>{
  await assert.rejects(requestJson(requests,{classification:true,fetchFn:async()=>rejected('invalid_api_key')}),/鉴权失败.*invalid_api_key/);
});
test('classification 403 with model_not_found reports the model error, not authentication',async()=>{
  await assert.rejects(requestJson(requests,{classification:true,fetchFn:async()=>rejected('model_not_found')}),/所选模型.*model_not_found/);
});