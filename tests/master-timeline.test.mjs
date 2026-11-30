import test from 'node:test';
import assert from 'node:assert/strict';
import {slotAt,pictureAt,pictureCovered,pictureGap,hasTiming,waveformForSlot,sourceTimeForPreview,trackOrder,masterSlots,isGroupLocked} from '../web/master-workspace.js';

const slots=[
  {start:0,end:3.5410625,duration:3.5410625,reference_start:0,covered_duration:2.6},
  {start:3.5410625,end:6.78025,duration:3.2391875,reference_start:2.6,covered_duration:1.6},
  {start:6.78025,end:12.0628125,duration:5.2825625,reference_start:4.8,covered_duration:3.4},
  {start:12.0628125,end:18.62246875,duration:6.55965625,reference_start:20.4,covered_duration:5.4}
];
test('audio boundaries choose the next narration segment, never the previous gap',()=>{
  assert.equal(slotAt(slots,3.5410625),1);assert.equal(slotAt(slots,12.0628125),3);
  assert.equal(slotAt(slots,18.62246875),-1);assert.equal(slotAt([],0),-1);
});
test('source exhaustion shows a gap instead of replaying or holding the last source frame',()=>{
  assert.deepEqual(pictureAt(slots[0],2.599),{gap:false,sourceTime:2.599});
  assert.deepEqual(pictureAt(slots[0],2.6),{gap:true,sourceTime:null});
  assert.deepEqual(pictureAt(slots[0],3.4),{gap:true,sourceTime:null});
});
test('source timing jumps across omitted original footage, narration timing stays continuous',()=>{
  assert.deepEqual(pictureAt(slots[3],12.0628125),{gap:false,sourceTime:20.4});
  const p=pictureAt(slots[3],13.0628125);assert.equal(p.gap,false);assert.ok(Math.abs(p.sourceTime-21.4)<1e-8);
});
test('unavailable media and a zero-length reference always remain unfilled',()=>{
  assert.deepEqual(pictureAt(slots[1],4,false),{gap:true,sourceTime:null});
  assert.deepEqual(pictureAt({...slots[1],covered_duration:0},slots[1].start),{gap:true,sourceTime:null});
});
test('source coverage can never run beyond the narration slot',()=>{
  assert.deepEqual(pictureAt({...slots[0],covered_duration:20},slots[0].end),{gap:true,sourceTime:null});
});
test('missing or invalid audio timing cannot become a zero-second valid segment',()=>{
  const missing={start:null,end:null,duration:null,reference_start:0,covered_duration:null};
  assert.equal(hasTiming(missing),false);assert.equal(slotAt([missing],0),-1);
  assert.deepEqual(pictureAt(missing,0),{gap:true,sourceTime:null});
  assert.deepEqual(pictureAt(slots[1],slots[1].start-.1),{gap:true,sourceTime:null});
  assert.deepEqual(pictureAt({...slots[0],reference_start:null},.1),{gap:true,sourceTime:null});
});
test('per-segment waveform retains actual peak order and handles missing audio',()=>{
  const source=[.1,.2,.3,.4,.5,.6,.7,.8];
  assert.deepEqual(waveformForSlot(source,{start:2,end:5},8),[.3,.4,.5]);
  assert.deepEqual(waveformForSlot(source,{start:null,end:null},8),[]);
  assert.deepEqual(waveformForSlot(source,slots[0],null),[]);
  assert.deepEqual(source,[.1,.2,.3,.4,.5,.6,.7,.8]);
});
test('processed preview maps across removed silence without manufacturing word alignment',()=>{
  const map=[{source_start:0,source_end:.75,preview_start:0,preview_end:.625},{source_start:1,source_end:2,preview_start:.625,preview_end:1.4583125}];
  assert.equal(sourceTimeForPreview(map,0,2),0);
  assert.equal(sourceTimeForPreview(map,.625,2),1);
  assert.equal(sourceTimeForPreview(map,1.4583125,2),2);
  assert.equal(sourceTimeForPreview([{source_start:0,source_end:1.8,preview_start:0,preview_end:1.5}],1.5,2),1.8);
  assert.equal(sourceTimeForPreview(map,2,2),null);
  assert.equal(sourceTimeForPreview(map,-.1,2),null);
  assert.equal(sourceTimeForPreview([],0,0),null);
});
test('timeline places subtitles first and background music last',()=>{
  assert.deepEqual(trackOrder,['zh','th','reference','picture','voice','sfx','bgm']);
});
test('inserted non-dialogue shifts display timing but preserves narration source timing',()=>{
  const original={slots:[{...slots[3],id:'S004',master_start:24.2628125,master_end:30.82246875}]};
  const view=masterSlots(original)[0];
  assert.equal(view.voice_start,12.0628125);assert.equal(view.start,24.2628125);
  assert.equal(original.slots[0].start,12.0628125);
  assert.equal(slotAt([view],18),-1);
  assert.deepEqual(pictureAt(view,24.2628125),{gap:false,sourceTime:20.4});
  const insertion={start:12.0628125,end:24.2628125,reference_start:8.2,covered_duration:12.2};
  assert.deepEqual(pictureAt(insertion,12.0628125),{gap:false,sourceTime:8.2});
  assert.equal(pictureAt(insertion,24.2628125).gap,true);
});
test('browser microsecond seek rounding respects 32 kHz segment boundaries',()=>{
  assert.equal(slotAt(slots,12.062812),3);
  assert.deepEqual(pictureAt(slots[3],12.062812),{gap:false,sourceTime:20.4});
  assert.equal(slotAt(slots,12.0628125-1/32000),2);
  const voice=[{...slots[2]},{...slots[3],start:24.2628125,end:30.82246875}];
  const inserts=[{start:12.0628125,end:24.2628125,reference_start:8.2,covered_duration:12.2}];
  assert.equal(slotAt(voice,12.062812),-1);assert.equal(slotAt(inserts,12.062812),0);
  assert.equal(slotAt(inserts,24.262812),-1);assert.equal(slotAt(voice,24.262812),1);
  assert.deepEqual(pictureAt(inserts[0],12.062812),{gap:false,sourceTime:8.2});
  assert.deepEqual(pictureAt(voice[1],24.262812),{gap:false,sourceTime:20.4});
});
test('continuous drama group lets unchanged speech extend over action while preserving original sentence references',()=>{
  const grouped=slots.slice(0,3).map((slot,index)=>({...slot,reference_end:[2.6,4.2,8.2][index],picture_group_id:'G001',master_reference_start:slot.start,master_reference_end:slot.end,master_covered_duration:slot.end-slot.start,master_gap_duration:0}));
  const tail={start:12.0628125,end:20.4,reference_start:12.0628125,reference_end:20.4,covered_duration:8.3371875};
  assert.equal(grouped[1].reference_start,2.6);assert.equal(grouped[1].reference_end,4.2);
  assert.deepEqual(pictureAt(grouped[1],3.541062),{gap:false,sourceTime:3.5410625});
  assert.deepEqual(pictureAt(grouped[2],6.78025),{gap:false,sourceTime:6.78025});
  assert.deepEqual(pictureAt(grouped[2],10),{gap:false,sourceTime:10});
  assert.equal(pictureGap(grouped[0]),0);assert.equal(pictureGap(grouped[1]),0);assert.equal(pictureGap(grouped[2]),0);
  assert.ok(Math.abs(pictureCovered(grouped[1])-3.2391875)<1e-10);
  assert.equal(slotAt(grouped,12.062812),-1);assert.equal(slotAt([tail],12.062812),0);
  assert.deepEqual(pictureAt(tail,12.062812),{gap:false,sourceTime:12.0628125});
  assert.deepEqual(pictureAt(tail,19),{gap:false,sourceTime:19});
  const next={...slots[3],start:20.4,end:26.95965625,master_reference_start:20.4,master_reference_end:25.8,master_covered_duration:5.4};
  assert.equal(slotAt([tail],20.4),-1);assert.equal(slotAt([next],20.4),0);
  assert.deepEqual(pictureAt(next,20.4),{gap:false,sourceTime:20.4});
});
test('group lock remains a picture decision without overwriting content review or original policy metadata',()=>{
  const input={slots:[{...slots[1],master_start:3.5410625,master_end:6.78025,master_group_id:'G001',mode:'locked',policy_mode:'review',confirmed:false,note:'需核对口型'}]};
  const normalized=masterSlots(input)[0];
  assert.equal(isGroupLocked(normalized),true);assert.equal(normalized.mode,'locked');
  assert.equal(normalized.policy_mode,'review');assert.equal(normalized.confirmed,false);
  assert.equal(normalized.note,'需核对口型');assert.equal(normalized.start,3.5410625);
  assert.equal(isGroupLocked({master_group_id:null,picture_group_id:null}),false);
  assert.equal(masterSlots({slots:[{...slots[0],picture_group_id:'G001',mode:'replaceable'}]})[0].mode,'locked');
});
