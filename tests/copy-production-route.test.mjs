import test from 'node:test';
import assert from 'node:assert/strict';
import {directProductionPath} from '../web/copy-editor.js';

test('direct production path stays inside the same product workflow',()=>{
  assert.equal(directProductionPath('rec product','production-id'),'products/source/rec%20product/production/production-id');
  assert.throws(()=>directProductionPath('recProduct',''),/制作任务/);
});
