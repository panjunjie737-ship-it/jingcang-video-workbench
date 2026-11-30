import assert from 'node:assert/strict';
import {test} from 'node:test';
import {readFile} from 'node:fs/promises';
const source=await readFile(new URL('../web/material-usage.js',import.meta.url),'utf8');
const {usageRequest,usageState,copySlotRequirements}=await import('data:text/javascript;base64,'+Buffer.from(source.replace(/^import .*;\r?\n/gm,'')).toString('base64'));
const view=()=>({writable:true,context_digest:'context',slot_signature:'slots-1',asset_signature:'assets-1',material_revision:3,purposes:[{value:'skin_before',label:'使用前问题'},{value:'unknown',label:'待核对'}],slots:[{id:'S001',start:0,end:3,observation:null},{id:'S002',start:3,end:6,observation:null}],assets:[{id:'asset-a',revision:4,sha256:'asset-hash',available:true,duration:3,observation:null}]});
const observed=()=>({purpose:'skin_before',object:' 眼周 ',action:' 展示问题 ',status:'observed',evidence:' 已完整查看，眼周皱纹特写 '});
test('purpose request carries current concurrency identity, preserves target ownership and trims manual fields',()=>{
  const value=usageRequest(view(),'asset','asset-a',observed(),true);
  assert.deepEqual(value,{target:'asset',id:'asset-a',context_digest:'context',expected_slot_signature:'slots-1',expected_asset_signature:'assets-1',material_revision:3,asset_revision:4,asset_sha256:'asset-hash',observation:{purpose:'skin_before',object:'眼周',action:'展示问题',status:'observed',evidence:'已完整查看，眼周皱纹特写'}});
  assert.equal('asset_revision' in usageRequest(view(),'slot','S001',observed(),true),false);
});
test('viewing and categorization alone cannot authorize an observed purpose',()=>{
  assert.throws(()=>usageRequest(view(),'slot','S001',observed(),false),/查看/);
  assert.throws(()=>usageRequest(view(),'slot','S001',{...observed(),purpose:'unknown'},true),/用途/);
  assert.throws(()=>usageRequest(view(),'slot','S001',{...observed(),evidence:' '},true),/说明/);
  assert.throws(()=>usageRequest(view(),'slot','S001',{...observed(),object:''},true),/对象/);
  assert.throws(()=>usageRequest({...view(),writable:false},'slot','S001',observed(),true),/只读/);
  assert.throws(()=>usageRequest(view(),'asset','absent',observed(),true),/不存在/);
  assert.throws(()=>usageRequest({...view(),assets:[{...view().assets[0],available:false}]},'asset','asset-a',observed(),true),/不可用/);
});
test('unresolved purpose remains a needs-review record without any automatic approval',()=>{
  assert.equal(usageRequest(view(),'slot','S001',{...observed(),purpose:'unknown',status:'needs_review'},false).observation.status,'needs_review');
});
test('reusing original requirements copies vocabulary only, never the prior manual evidence or approval',()=>{
  const data=view();data.slots[0].observation=observed();
  assert.deepEqual(copySlotRequirements(data,'S001'),{purpose:'skin_before',object:' 眼周 ',action:' 展示问题 ',status:'needs_review',evidence:''});
  assert.equal(data.slots[0].observation.status,'observed');
  assert.throws(()=>copySlotRequirements(data,'S002'),/原片用途/);
});
test('save only updates purpose API; other slot drafts survive and fresh signatures are used for the next save',async()=>{
  const writes=[];let current=view();
  const state=usageState(async(url,method,body)=>{if(method==='PUT'){writes.push({url,body});current={...current,slot_signature:'slots-'+(writes.length+1)};}return structuredClone(current);},'/usage');
  await state.load();state.edit('slot','S002',{...observed(),evidence:'第二段尚待复核'});
  state.edit('slot','S001',observed());state.attest('slot','S001',true);await state.save('slot','S001');
  assert.equal(writes.length,1);assert.equal(writes[0].url,'/usage');
  assert.equal(state.draft('slot','S002').value.evidence,'第二段尚待复核');assert.equal(state.isDirty(),true);
  state.attest('slot','S002',true);await state.save('slot','S002');
  assert.equal(writes[1].body.expected_slot_signature,'slots-2');assert.equal(state.isDirty(),false);
});
test('conflict retains edits and prevents retry until explicit reload and new attestation',async()=>{
  let fail=true;const state=usageState(async(url,method)=>{if(method==='PUT'&&fail)throw Object.assign(new Error('记录已经变化'),{status:409});return view();},'/usage');
  await state.load();state.edit('slot','S001',observed());state.attest('slot','S001',true);
  await assert.rejects(state.save('slot','S001'),/变化/);
  assert.equal(state.draft('slot','S001').value.evidence,observed().evidence);assert.equal(state.isDirty(),true);
  await assert.rejects(state.save('slot','S001'),/刷新/);fail=false;
  await state.load();assert.equal(state.draft('slot','S001').value.evidence,observed().evidence);
  await assert.rejects(state.save('slot','S001'),/查看/);
  state.attest('slot','S001',true);await state.save('slot','S001');assert.equal(state.isDirty(),false);
});
test('editing after attestation invalidates it and an in-flight save cannot duplicate or drop a newer edit',async()=>{
  let resolve;const state=usageState(async(url,method)=>method==='PUT'?new Promise(r=>resolve=r):view(),'/usage');
  await state.load();state.edit('slot','S001',observed());state.attest('slot','S001',true);
  state.edit('slot','S001',{evidence:'更正观察说明'});assert.equal(state.draft('slot','S001').confirmed,false);
  state.attest('slot','S001',true);const saving=state.save('slot','S001');await assert.rejects(state.save('slot','S001'),/保存中/);
  state.edit('slot','S001',{evidence:'保存期间新增说明'});resolve(view());await saving;
  assert.equal(state.draft('slot','S001').value.evidence,'保存期间新增说明');assert.equal(state.isDirty(),true);
});
