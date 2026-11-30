import test from 'node:test';
import assert from 'node:assert/strict';
import {providerHealthSummary} from '../web/provider-health.js';

test('provider health summary renders an open official circuit with a recovery countdown',()=>{
  const result=providerHealthSummary({version:1,providers:{dashscope:{status:'open',openUntil:70000,lastSuccessAt:10000,lastFailureAt:20000,lastCategory:'transient_failure'}}},40000);
  assert.deepEqual(result,{
    provider:'百炼官方 Qwen',status:'熔断中',tone:'warning',retrySeconds:30,lastSuccessAt:10000,lastFailureAt:20000,lastCategory:'瞬时服务故障',
  });
});

test('provider health summary is honest before the first recorded request',()=>{
  assert.deepEqual(providerHealthSummary({version:1,providers:{}},40000),{
    provider:'尚无调用记录',status:'等待首次请求',tone:'muted',retrySeconds:0,lastSuccessAt:0,lastFailureAt:0,lastCategory:'',
  });
});

test('provider health summary never carries unknown provider fields into the view model',()=>{
  const result=providerHealthSummary({providers:{existing:{status:'closed',lastSuccessAt:30000,secret:'private',url:'https://private.invalid'}}},40000);
  assert.equal(result.provider,'现有兼容连接');
  assert.equal(result.status,'正常');
  assert.doesNotMatch(JSON.stringify(result),/private|https/);
});
