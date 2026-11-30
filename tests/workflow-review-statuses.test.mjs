import test from 'node:test';
import assert from 'node:assert/strict';
import {workflowStatuses} from '../web/workflow-shell.js';

const fixture=()=>{
  const reference={intake_id:'synthetic-intake',sha256:'reference-sha',duration:40};
  const slots=Array.from({length:40},(_,index)=>({id:`S${String(index+1).padStart(3,'0')}`,status:index<14?'red':'green',review_status:'pending',voice_speed:1.5,picture_speed:.8,gap_seconds:index<14?.1:0}));
  return {master:{audio_signature:'audio-sha',document_digest:'document-sha',reference,
    audio:{ready:true},master_audio:{ready:true},master_summary:{gap_slots:35},slots:slots.map(({id})=>({id,mode:'review'})),
    alignment:{applied:false,plan:{version:'anchored-master-alignment-v2',status:'blocked',source_signature:'audio-sha',document_digest:'document-sha',reference:{...reference},slots,summary:{red:14,total:40,confirmed:0}}}}};
};

test('a current unadopted v2 preview shows its review progress instead of formal gaps',()=>{
  const data=fixture(),before=structuredClone(data);
  assert.deepEqual(workflowStatuses(data).master,{label:'对齐预案：14段仍需调整 · 0/40已确认',tone:'pending'});
  assert.deepEqual(data,before);
});

test('green but unconfirmed previews remain pending and count actual row confirmations',()=>{
  const data=fixture(),plan=data.master.alignment.plan;
  plan.slots.forEach(row=>Object.assign(row,{status:'green',gap_seconds:0}));
  plan.status='ready';plan.summary={red:0,total:40,confirmed:40};
  assert.deepEqual(workflowStatuses(data).master,{label:'对齐预案：0段仍需调整 · 0/40已确认',tone:'pending'});
  plan.slots[0].review_status='confirmed';
  assert.equal(workflowStatuses(data).master.label,'对齐预案：0段仍需调整 · 1/40已确认');
});

test('even fully confirmed previews are pending until explicitly adopted',()=>{
  const data=fixture(),plan=data.master.alignment.plan;
  plan.slots.forEach(row=>Object.assign(row,{status:'green',gap_seconds:0,review_status:'confirmed'}));plan.status='ready';
  assert.deepEqual(workflowStatuses(data).master,{label:'对齐预案：0段仍需调整 · 40/40已确认',tone:'pending'});
});

test('stale, unbound, legacy or unusable previews retain the formal master status',()=>{
  const changes=[
    data=>data.master.alignment.plan.stale=true,
    data=>data.master.alignment.plan.status='stale',
    data=>data.master.alignment.plan.version='legacy',
    data=>data.master.audio_signature='changed-audio',
    data=>data.master.document_digest='changed-document',
    data=>data.master.reference.sha256='changed-reference',
    data=>{delete data.master.audio_signature;delete data.master.alignment.plan.source_signature;},
    data=>data.master.alignment.plan.slots=[],
    data=>data.master.alignment.plan.slots[0].picture_speed=.79,
    data=>data.master.alignment.plan.slots[0].gap_seconds=NaN,
  ];
  for(const change of changes){const data=fixture();change(data);assert.deepEqual(workflowStatuses(data).master,{label:'35 段画面覆盖有缺口',tone:'pending'});}
});

test('adopted alignment uses the existing formal coverage and never claims approval',()=>{
  const data=fixture();data.master.alignment.applied=true;
  assert.equal(workflowStatuses(data).master.label,'35 段画面覆盖有缺口');
  data.master.master_summary.gap_slots=0;
  assert.deepEqual(workflowStatuses(data).master,{label:'母版可对照 · 待核对',tone:'pending'});
});

test('formal stale and API errors still override preview progress',()=>{
  const data=fixture();data.master.master_structure={stale:true};
  assert.deepEqual(workflowStatuses(data).master,{label:'母版结构已过期 · 待核对',tone:'error'});
  data.master.master_structure.stale=false;data.errors={master:'unavailable'};
  assert.deepEqual(workflowStatuses(data).master,{label:'读取失败 · 可重试',tone:'error'});
});
