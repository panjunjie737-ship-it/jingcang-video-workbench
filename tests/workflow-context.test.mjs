import test from 'node:test';
import assert from 'node:assert/strict';
import {workflowNavigation,rememberWorkflowContext,getWorkflowContext,clearWorkflowContext,workflowDestination,activeWorkflowStep,saveWorkflowView,getWorkflowView} from '../web/workflow-context.js';

test('workflow routes include the visible framework path and keep selected production',()=>{
  clearWorkflowContext();
  assert.equal(workflowNavigation.length,8);
  assert.equal(workflowDestination('sound'),'workflow-select/sound');
  rememberWorkflowContext({productId:'product_A',productionId:'job_A',productName:'产品甲',frameworkName:'框架甲'});
  for(const step of ['path','copy','voices','master','sound','captions','batches'])assert.equal(workflowDestination(step),`products/source/product_A/production/job_A/${step}`);
  assert.equal(activeWorkflowStep('products/source/product_A/production/job_A/path?step=alignment'),'path');
  assert.equal(workflowDestination('unknown'),null);
});
test('changing product does not carry another product framework forward',()=>{
  clearWorkflowContext();rememberWorkflowContext({productId:'product_A',productionId:'job_A',frameworkName:'框架甲'});
  rememberWorkflowContext({productId:'product_B',productName:'产品乙'});
  assert.equal(getWorkflowContext().productionId,null);
  assert.equal(getWorkflowContext().frameworkName,'');
  assert.equal(getWorkflowContext('product_A'),null);
  assert.equal(workflowDestination('captions'),'workflow-select/captions');
});
test('view positions survive module switches but remain isolated by product and production',()=>{
  clearWorkflowContext();
  saveWorkflowView('product_A','job_A',{segmentId:'S004',playbackTime:22.5});
  saveWorkflowView('product_A','job_A',{captionTab:'subtitles'});
  assert.deepEqual(getWorkflowView('product_A','job_A'),{segmentId:'S004',playbackTime:22.5,captionTab:'subtitles'});
  assert.deepEqual(getWorkflowView('product_B','job_A'),{});
  assert.deepEqual(getWorkflowView('product_A','job_B'),{});
  saveWorkflowView('product_A','job_A',{playbackTime:NaN});
  assert.equal(getWorkflowView('product_A','job_A').playbackTime,undefined);
});
test('legacy deep links activate one corresponding workflow group',()=>{
  const base='products/source/product_A/production/job_A/';
  for(const [step,active]of [['reference','copy'],['audio','voices'],['policy','master'],['materials','master'],['sound','sound'],['captions','captions'],['batches','batches']])assert.equal(activeWorkflowStep(base+step),active);
  assert.equal(activeWorkflowStep('products/source/product_A/extract/intake_A?production=job_A&step=copy'),'copy');
  assert.equal(activeWorkflowStep('products/source/product_A/framework/framework_A/rev'),'products');
  assert.equal(activeWorkflowStep('library'),null);
});
test('clearing or malformed context cannot generate a fabricated production destination',()=>{
  clearWorkflowContext();
  assert.equal(rememberWorkflowContext({productId:'../escape',productionId:'job_A'}),null);
  assert.equal(workflowDestination('sound',{productId:'product_A',productionId:'bad/id'}),'workflow-select/sound');
  rememberWorkflowContext({productId:'product_A',productionId:'job_A'});
  rememberWorkflowContext({productId:'product_A',productionId:null});
  assert.equal(workflowDestination('master'),'workflow-select/master');
});
