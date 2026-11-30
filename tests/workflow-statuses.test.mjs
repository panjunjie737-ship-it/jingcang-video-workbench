import test from 'node:test';
import assert from 'node:assert/strict';
import {workflowStatuses} from '../web/workflow-shell.js';

const current=()=>({
  master:{
    audio:{ready:true,duration:117.29725},master_audio:{ready:true,duration:125.6344375},
    summary:{gap_slots:22,gap_seconds:36.363917,locked:0,replaceable:0},
    master_summary:{gap_slots:19,gap_seconds:32.499104,picture_groups:1},
    master_structure:{saved:true,stale:false},policy:{saved:false,stale:false},
    slots:[...Array.from({length:3},()=>({mode:'locked',policy_mode:'review',master_group_id:'G001'})),...Array.from({length:19},()=>({mode:'review'}))]
  }
});

test('workflow counts actual master coverage and effective group locks instead of ASR summary',()=>{
  const status=workflowStatuses(current());
  assert.equal(status.master.label,'19 段画面覆盖有缺口');
  assert.equal(status.policy.label,'3 段锁定 · 0 段替换 · 19 段待确认');
  assert.equal(status.policy.tone,'pending');
});
test('zero master gaps do not fall back to old ASR gaps or claim content approval',()=>{
  const data=current();data.master.master_summary.gap_slots=0;
  const status=workflowStatuses(data);
  assert.equal(status.master.label,'母版可对照 · 待核对');assert.equal(status.master.tone,'pending');
});
test('stale structure wins over ready original narration and saved policy',()=>{
  const data=current();data.master.master_structure.stale=true;data.master.master_audio.ready=false;data.master.policy.saved=true;
  const status=workflowStatuses(data);
  assert.equal(status.master.label,'母版结构已过期 · 待核对');assert.equal(status.master.tone,'error');
  assert.equal(status.policy.label,'母版结构已过期 · 保留范围待核对');assert.equal(status.policy.tone,'error');
});
test('unavailable derived master audio cannot fall back to a playable original axis',()=>{
  const data=current();data.master.master_audio.ready=false;
  assert.equal(workflowStatuses(data).master.label,'母版时轴待重建');
});
test('saved policy count uses enriched slot modes while stale policy remains explicit',()=>{
  const data=current();data.master.policy.saved=true;data.master.slots=data.master.slots.slice(0,3).concat([{mode:'replaceable'}]);
  let status=workflowStatuses(data);
  assert.equal(status.policy.label,'3 段锁定 · 1 段替换');assert.equal(status.policy.tone,'available');
  data.master.policy.stale=true;status=workflowStatuses(data);
  assert.equal(status.policy.label,'策略已过期 · 待核对');assert.equal(status.policy.tone,'error');
});
test('legacy master payload retains fallback and API error supersedes any cached ready state',()=>{
  const data={master:{audio:{ready:true},summary:{gap_slots:2,locked:1,replaceable:2},policy:{saved:true}}};
  assert.equal(workflowStatuses(data).master.label,'2 段画面覆盖有缺口');
  assert.equal(workflowStatuses(data).policy.label,'1 段锁定 · 2 段替换');
  data.errors={master:'unavailable'};const state=workflowStatuses(data);
  assert.equal(state.master.tone,'error');assert.equal(state.policy.label,'读取失败 · 可重试');
});

function assignedPictures(){
  const data=current();
  data.master.picture_plan={saved:true,stale:false,ready:false,render_ready:false};
  data.master.slots.forEach((slot,index)=>Object.assign(slot,{master_start_sample:index*32000,master_end_sample:(index+1)*32000,master_gap_duration:index<3?0:.4}));
  for(const index of [9,17,19]){
    const slot=data.master.slots[index];
    slot.picture_plan={status:'assigned',applied:true,stale:false,reviewed:false,segments:[
      {kind:'asset',start_sample:slot.master_start_sample,end_sample:slot.master_end_sample,pending_review:true}
    ]};
  }
  return data;
}

test('three pending but playable picture choices reduce 19 coverage gaps to 16 without approval',()=>{
  const data=assignedPictures(),status=workflowStatuses(data);
  assert.equal(status.master.label,'16 段画面覆盖有缺口');
  assert.equal(status.master.tone,'pending');
  assert.equal(status.policy.label,'3 段锁定 · 0 段替换 · 19 段待确认');
  assert.equal(data.master.master_summary.gap_slots,19);
  assert.equal(data.master.picture_plan.ready,false);
});

test('a partial selected picture with an explicit gap does not erase that slot from the count',()=>{
  const data=assignedPictures(),slot=data.master.slots[9];
  slot.picture_plan.segments[0].end_sample=slot.master_end_sample-1;
  slot.picture_plan.segments.push({kind:'gap',start_sample:slot.master_end_sample-1,end_sample:slot.master_end_sample});
  assert.equal(workflowStatuses(data).master.label,'17 段画面覆盖有缺口');
});

test('stale picture choices cannot reduce gaps or appear successfully applied',()=>{
  const data=assignedPictures();data.master.picture_plan.stale=true;
  let status=workflowStatuses(data);
  assert.equal(status.master.label,'母版画面计划已过期 · 待核对');assert.equal(status.master.tone,'error');
  data.master.picture_plan.stale=false;data.master.slots[9].picture_plan={status:'stale',stale:true,applied:false,segments:[]};
  status=workflowStatuses(data);
  assert.equal(status.master.label,'母版画面计划已过期 · 待核对');assert.equal(status.policy.tone,'pending');
});

test('unapplied, incomplete or empty assigned timelines are never counted as complete pictures',()=>{
  for(const change of [{applied:false},{segments:[]},{segments:[{kind:'asset',start_sample:288000,end_sample:300000}]}]){
    const data=assignedPictures();Object.assign(data.master.slots[9].picture_plan,change);
    assert.equal(workflowStatuses(data).master.label,'母版画面计划不可用 · 待核对');
  }
});

test('replacing originally covered footage with a shorter selection adds a real gap',()=>{
  const data=assignedPictures(),slot=data.master.slots[9];
  data.master.master_summary.gap_slots=18;slot.master_gap_duration=0;
  slot.picture_plan.segments[0].end_sample=slot.master_end_sample-16000;
  slot.picture_plan.segments.push({kind:'gap',start_sample:slot.master_end_sample-16000,end_sample:slot.master_end_sample});
  assert.equal(workflowStatuses(data).master.label,'17 段画面覆盖有缺口');
});
