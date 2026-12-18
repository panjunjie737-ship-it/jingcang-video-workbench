import test from 'node:test';
import assert from 'node:assert/strict';
import {syncSummary} from '../web/production-workspace.js';

test('Feishu projection status distinguishes pending, failed and synced',()=>{
  assert.equal(syncSummary({configured:false,counts:{pending:2,failed:0,synced:0}}).label,'飞书尚未配置，本地已保留 2 条');
  assert.equal(syncSummary({counts:{pending:2,failed:0,synced:1}}).label,'飞书待同步 2 条');
  assert.equal(syncSummary({configured:true,counts:{pending:1,failed:0,synced:0},items:[{
    status:'pending',last_error:'飞书桥接等待个人账号完成一次真实框架保存'
  }]}).label,'等待个人账号保存后回流飞书');
  assert.equal(syncSummary({counts:{pending:0,failed:1,synced:2}}).label,'飞书同步失败 1 条');
  assert.equal(syncSummary({counts:{pending:0,failed:0,synced:3}}).label,'飞书已同步 3 条');
  assert.equal(syncSummary(null).label,'飞书回流状态暂不可读');
});
