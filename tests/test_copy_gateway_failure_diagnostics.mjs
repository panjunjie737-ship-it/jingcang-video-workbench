import test from 'node:test';
import assert from 'node:assert/strict';
import {requestJson} from '../workbench/copy_ai.mjs';
import {providerFailure,providerFailureMessage} from '../workbench/copy_transport_errors.mjs';

const requests=[['https://fixture.invalid/v1/chat/completions',{method:'POST',body:'{}'}],['https://fixture.invalid/v1/responses',{method:'POST',body:'{}'}]];
const errorResponse=(status,code)=>new Response(JSON.stringify({error:{code,type:code,message:'private token and gateway body'}}),{status});
const success=()=>new Response(JSON.stringify({choices:[{message:{content:JSON.stringify({lines:[{id:'probe-1',role:'\u75db\u70b9\u5448\u73b0',material:'\u4eba\u7269\u8868\u8fbe\u56f0\u6270'}]})}}]}),{status:200});

test('known 503 gateway error retries within budget and records safe code plus actual endpoint',async()=>{
  const calls=[];
  await assert.rejects(requestJson(requests,{wait:async()=>{},fetchFn:async(url)=>{calls.push(new URL(url).pathname);return errorResponse(503,'new_api_error');}}),error=>{
    assert.match(error.message,/new_api_error.*HTTP 503/);
    assert.match(error.message,/1:chat_completions:http 503 new_api_error/);
    assert.match(error.message,/3:responses:http 503 new_api_error/);
    assert.doesNotMatch(error.message,/private|token|gateway body|fixture\.invalid/);
    assert.equal(error.attempt_history.length,3);return true;
  });
  assert.deepEqual(calls,['/v1/chat/completions','/v1/chat/completions','/v1/responses']);
});

test('404 model_not_found is retained as a model diagnosis and stops retrying',async()=>{
  let calls=0;
  await assert.rejects(requestJson(requests,{fetchFn:async()=>{calls++;return errorResponse(404,'model_not_found');},confirmModelAvailable:async()=>false}),error=>{
    assert.match(error.message,/model_not_found.*HTTP 404/);
    assert.match(error.message,/1:chat_completions:http 404 model_not_found/);
    assert.equal(error.attempt_history.length,1);return true;
  });
  assert.equal(calls,1);
});

test('HTTP 401 remains an immediate authentication failure',async()=>{
  let calls=0;
  await assert.rejects(requestJson(requests,{fetchFn:async()=>{calls++;return errorResponse(401,'invalid_api_key');}}),error=>{assert.match(error.message,/HTTP 401/);assert.match(error.message,/invalid_api_key/);return true;});
  assert.equal(calls,1);
});

test('invalid JSON response retries and never leaks returned text',async()=>{
  let calls=0;
  const bad=()=>new Response(JSON.stringify({choices:[{message:{content:'private token'}}]}),{status:200});
  await assert.rejects(requestJson(requests,{wait:async()=>{},fetchFn:async()=>{calls++;return bad();}}),error=>{
    assert.match(error.message,/响应 JSON 格式异常/);
    assert.match(error.message,/1:chat_completions:json 200/);
    assert.doesNotMatch(error.message,/private|token/);assert.equal(error.attempt_history.length,3);return true;
  });
  assert.equal(calls,3);
});

test('valid classification response parses through the strict JSON transport',async()=>{
  const result=await requestJson(requests,{fetchFn:async()=>success()});
  assert.equal(result.data.lines[0].id,'probe-1');assert.equal(result.data.lines.length,1);
});

test('provider failure parser allowlists the measured gateway code',async()=>{
  const parsed=await providerFailure(errorResponse(503,'new_api_error'));
  assert.deepEqual(parsed,{category:'service_unavailable',code:'new_api_error'});
  assert.match(providerFailureMessage(parsed,503),/new_api_error.*HTTP 503/);
});

test('specific model code wins over a generic gateway envelope type',async()=>{
  const response=new Response(JSON.stringify({error:{type:'new_api_error',code:'model_not_found',message:'private details'}}),{status:503});
  assert.deepEqual(await providerFailure(response),{category:'model_unavailable',code:'model_not_found'});
});
