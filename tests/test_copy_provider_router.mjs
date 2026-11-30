import test from 'node:test';
import assert from 'node:assert/strict';
import {
  claimCircuitAttempt,
  recordCircuitOutcome,
  resolveProviderConfig,
  sanitizeProviderState,
} from '../workbench/copy_provider_router.mjs';

test('explicit DashScope primary uses only its dedicated credential and official defaults',()=>{
  const config=resolveProviderConfig({
    COPY_TRANSLATION_PRIMARY_PROVIDER:'dashscope',
    DASHSCOPE_API_KEY:'dashscope-secret',
    OPENAI_API_KEY:'legacy-gateway-secret',
    OPENAI_BASE_URL:'https://legacy.invalid/v1',
    OPENAI_TRANSLATION_MODEL:'legacy-model',
  });
  assert.deepEqual(config,{
    provider:'dashscope',
    apiKey:'dashscope-secret',
    baseUrl:'https://dashscope.aliyuncs.com/compatible-mode/v1',
    model:'qwen-plus',
    endpointPreference:'chat',
  });
});

test('explicit DashScope primary fails closed when its credential is missing',()=>{
  assert.throws(()=>resolveProviderConfig({
    COPY_TRANSLATION_PRIMARY_PROVIDER:'dashscope',
    OPENAI_API_KEY:'must-not-be-reused',
  }),/百炼.*API Key/);
});

test('automatic selection prefers DashScope when configured and preserves existing connection otherwise',()=>{
  assert.equal(resolveProviderConfig({COPY_TRANSLATION_PRIMARY_PROVIDER:'auto',DASHSCOPE_API_KEY:'configured'}).provider,'dashscope');
  assert.deepEqual(resolveProviderConfig({
    COPY_TRANSLATION_PRIMARY_PROVIDER:'auto',
    OPENAI_API_KEY:'existing-key',
    OPENAI_BASE_URL:'https://existing.invalid/v1',
    OPENAI_TRANSLATION_MODEL:'existing-model',
    OPENAI_ENDPOINT_PREFERENCE:'responses',
  }),{
    provider:'existing',apiKey:'existing-key',baseUrl:'https://existing.invalid/v1',model:'existing-model',endpointPreference:'responses',
  });
});

test('three transient failures open the provider circuit for sixty seconds',()=>{
  let state={version:1,providers:{}};
  for(const now of [1000,2000,3000])state=recordCircuitOutcome(state,'dashscope','transient_failure',now);
  const decision=claimCircuitAttempt(state,'dashscope',4000);
  assert.equal(decision.allow,false);
  assert.equal(decision.status,'open');
  assert.equal(decision.retryAfterMs,59000);
});

test('three transient attempts in one bounded request open the circuit immediately',()=>{
  const state=recordCircuitOutcome({version:1,providers:{}},'dashscope','transient_failure',3000,{weight:3});
  const decision=claimCircuitAttempt(state,'dashscope',4000);
  assert.equal(decision.allow,false);
  assert.equal(decision.status,'open');
  assert.equal(decision.retryAfterMs,59000);
});

test('expired circuit admits only one half-open probe and success resets it',()=>{
  let state={version:1,providers:{}};
  for(const now of [1000,2000,3000])state=recordCircuitOutcome(state,'dashscope','transient_failure',now);
  const first=claimCircuitAttempt(state,'dashscope',63000);
  assert.equal(first.allow,true);
  assert.equal(first.status,'half_open');
  const second=claimCircuitAttempt(first.state,'dashscope',63001);
  assert.equal(second.allow,false);
  assert.equal(second.status,'probe_in_progress');
  state=recordCircuitOutcome(first.state,'dashscope','success',64000);
  const restored=claimCircuitAttempt(state,'dashscope',64001);
  assert.equal(restored.allow,true);
  assert.equal(restored.status,'closed');
});

test('client defects do not open the provider circuit and exported state is sanitized',()=>{
  let state={version:1,providers:{}};
  for(let index=0;index<5;index++)state=recordCircuitOutcome(state,'dashscope','client_failure',1000+index);
  assert.equal(claimCircuitAttempt(state,'dashscope',2000).status,'closed');
  state.providers.dashscope.secret='must-never-survive';
  state.providers.dashscope.url='https://private.invalid/token';
  const safe=sanitizeProviderState(state);
  assert.equal(safe.providers.dashscope.secret,undefined);
  assert.equal(safe.providers.dashscope.url,undefined);
  assert.doesNotMatch(JSON.stringify(safe),/must-never-survive|private\.invalid/);
});
