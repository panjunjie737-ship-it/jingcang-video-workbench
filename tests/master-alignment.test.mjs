import test from 'node:test';
import assert from 'node:assert/strict';
import {pictureAt, masterPictureAt, safeAlignmentPlan, alignmentSlot, speechVisible, pictureGap, alignmentVisualState} from '../web/master-workspace.js';

test('reviewed speed adjustments show confirmed while unresolved gaps still win',()=>{
  assert.equal(alignmentVisualState({status:'yellow',review_status:'confirmed',gap_seconds:0}),'confirmed');
  assert.equal(alignmentVisualState({status:'yellow',review_status:'pending',gap_seconds:0}),'yellow');
  assert.equal(alignmentVisualState({status:'red',review_status:'confirmed',gap_seconds:0}),'red');
  assert.equal(alignmentVisualState({status:'green',review_status:'confirmed',gap_seconds:.5}),'red');
  assert.equal(alignmentVisualState({status:'pending',review_status:'confirmed',gap_seconds:0}),'pending');
});

test('aligned reference playback maps narration time through picture speed', () => {
  const slot={start:10,end:14,duration:4,reference_start:20,reference_end:22,
    master_reference_start:30,master_reference_end:33.2,master_covered_duration:4,
    picture_playback_rate:.8};
  assert.deepEqual(pictureAt(slot,10),{gap:false,sourceTime:30,playbackRate:.8});
  assert.deepEqual(pictureAt(slot,12.5),{gap:false,sourceTime:32,playbackRate:.8});
  const frame=masterPictureAt(slot,12.5,{available:true,url:'/reference.mp4'},{});
  assert.equal(frame.sourceTime,32);
  assert.equal(frame.sourceEnd,33.2);
  assert.equal(frame.playbackRate,.8);
});

test('aligned half-open interval never leaks into the next source segment', () => {
  const slot={start:0,end:3,master_reference_start:4,master_reference_end:6.4,
    master_covered_duration:3,picture_playback_rate:.8};
  assert.equal(pictureAt(slot,2.999).gap,false);
  assert.deepEqual(pictureAt(slot,3),{gap:true,sourceTime:null,playbackRate:.8});
});

test('outdated plans cannot silently replace the live master preview',()=>{
  const plan={version:'anchored-master-alignment-v2',source_signature:'a',document_digest:'d',slots:[{picture_speed:.8,gap_seconds:2}]};
  const data={audio_signature:'a',document_digest:'d',alignment:{plan}};
  assert.equal(safeAlignmentPlan(data),plan);
  for(const change of [{version:'whole-master-alignment-v1'},{source_signature:'old'},{stale:true},{slots:[{picture_speed:.79,gap_seconds:0}]}]) {
    assert.equal(safeAlignmentPlan({...data,alignment:{plan:{...plan,...change}}}),null);
  }
});
test('blocked segment shows real uncovered duration at the .8 picture floor',()=>{
  const slot=alignmentSlot({id:'S008'}, {start:10,end:15,duration:5,source_start:20,source_end:22.4,source_duration:2.4,picture_speed:.8,gap_seconds:2,speech_start:11,speech_end:15});
  assert.ok(Math.abs(slot.master_covered_duration-3)<1e-8);
  assert.equal(slot.master_gap_duration,2);
  assert.equal(pictureAt(slot,13.1).gap,true);
  assert.equal(speechVisible(slot,10.5),false);
  assert.equal(speechVisible(slot,11),true);
  assert.equal(speechVisible(slot,15),false);
});

test('timeline gap badges use audio sample precision, not floating point noise',()=>{
  assert.equal(pictureGap({start:19.2,end:21.08,master_gap_duration:8.881784197001252e-16}),0);
  assert.equal(pictureGap({start:19.2,end:21.08,master_gap_duration:2/32000}),2/32000);
});
