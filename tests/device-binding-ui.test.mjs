import test from 'node:test';
import assert from 'node:assert/strict';
import {deviceBindingForm,deviceBindingPayload} from '../web/device-binding.js';

test('first-use device binding lists active employees without a password field',()=>{
  const html=deviceBindingForm([
    {id:'user-pan',name:'潘俊杰',role:'admin'},
    {id:'user-cg',name:'CG <剪辑>',role:'reviewer'},
  ]);
  assert.match(html,/id="device-binding-form"/);
  assert.match(html,/value="user-pan"/);
  assert.match(html,/潘俊杰/);
  assert.match(html,/CG &lt;剪辑&gt;/);
  assert.match(html,/绑定这台电脑并进入/);
  assert.doesNotMatch(html,/type="password"/);
  assert.deepEqual(deviceBindingPayload('user-pan'),{user_id:'user-pan'});
});

test('first-use device binding blocks submission when no active employee exists',()=>{
  const html=deviceBindingForm([]);
  assert.match(html,/尚未配置可绑定的员工/);
  assert.match(html,/type="submit"[^>]*disabled/);
});
