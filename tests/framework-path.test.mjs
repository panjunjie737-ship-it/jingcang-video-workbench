import test from 'node:test';
import assert from 'node:assert/strict';
import {pathSteps,pathStep,pathStatus,selectedRow,clock} from '../web/framework-path.js';

test('inspection follows original, voice, pauses, alignment, native project order',()=>{
  assert.deepEqual(pathSteps.map(([key])=>key),['source','voice','process','alignment','project']);
  assert.equal(pathStep('alignment'),'alignment');
  assert.equal(pathStep('unknown'),'source');
});
test('generated project never implies native application acceptance',()=>{
  const state=pathStatus({available:true,current:true},'project');
  assert.match(state.text,/待 CapCut 验收/);
  assert.equal(state.tone,'pending');
});
test('another production without a registered delivery stays pending',()=>{
  for(const [key] of pathSteps)assert.equal(pathStatus({available:false,current:false},key).tone,'pending');
});
test('changed inputs mark every stage as historical',()=>{
  for(const [key] of pathSteps){const state=pathStatus({available:true,current:false},key);assert.equal(state.tone,'warning');assert.match(state.text,/历史记录/);}
});
test('missing delivery evidence is a recovery state, not an instruction to remake narration',()=>{
  for(const [key] of pathSteps){const state=pathStatus({available:false,current:false,status:'incomplete'},key);assert.equal(state.tone,'warning');assert.match(state.text,/待恢复/);assert.doesNotMatch(state.text,/尚未接入/);}
});
test('segment selection never crosses record rows and timing preserves subsecond values',()=>{
  const rows=[{id:'S001'},{id:'S002'}];
  assert.equal(selectedRow(rows,'S002'),rows[1]);assert.equal(selectedRow(rows,'other'),rows[0]);assert.equal(selectedRow([],'S001'),null);
  assert.equal(clock(112.466667),'01:52.47');assert.equal(clock(0),'00:00.00');
});
