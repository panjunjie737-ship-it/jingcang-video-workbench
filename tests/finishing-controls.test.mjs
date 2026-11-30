import test from 'node:test';
import assert from 'node:assert/strict';
import {selectedRange,bindMusicToCurrent,editMusicTime,editableMusicSegments,adoptEffectSuggestion,changeAudioAsset,packagingActive,imageUploadIssue,editablePackaging,samePackaging,selectProductImage} from '../web/finishing-controls.js';

test('current-segment action explicitly requests a binding without copying another framework identity',()=>{
  const source={id:'B1',asset_id:'a',timing_binding:{production_id:'old'},gain_db:-15};
  const bound=bindMusicToCurrent(source,[{id:'S004',start:20.2333125,end:27}],{slot_id:'S004'},124);
  assert.deepEqual(bound.timing_binding,{start_slot_id:'S004',end_slot_id:'S004'});
  assert.equal(bound.start,20.2333125);assert.equal(bound.gain_db,-15);
  assert.equal(source.timing_binding.production_id,'old');
  assert.throws(()=>bindMusicToCurrent(source,[],{slot_id:'S004'},124));
});
test('manual seconds detach boundaries while gain and asset edits retain them',()=>{
  const saved={id:'B1',start:1,end:3,timing_binding:{start_slot_id:'S001',end_slot_id:'S001'}};
  const manual=editMusicTime(saved,'start',1.25);
  assert.equal(manual.start,1.25);assert.equal('timing_binding' in manual,false);
  assert.ok(saved.timing_binding);
  assert.deepEqual(changeAudioAsset(saved,'b').timing_binding,saved.timing_binding);
  assert.throws(()=>editMusicTime(saved,'gain_db',2));
  assert.throws(()=>editMusicTime(saved,'end',NaN));
});

test('legacy BGM migrates once; explicit empty regions never resurrect old music',()=>{
  const legacy={enabled:true,asset_id:'music-a',start:4,end:20,gain_db:-12};
  const migrated=editableMusicSegments({bgm:legacy});
  assert.equal(migrated.length,1);assert.equal(migrated[0].asset_id,'music-a');
  migrated[0].gain_db=-20;assert.equal(legacy.gain_db,-12);
  assert.deepEqual(editableMusicSegments({bgm:legacy,bgm_segments:[]}),[]);
  assert.deepEqual(editableMusicSegments({bgm:{...legacy,enabled:false}}),[]);
});
test('editing a new music draft cannot change saved independent regions',()=>{
  const saved={bgm_segments:[{id:'B1',start:1,end:3},{id:'B2',start:5,end:8}]};
  const draft=editableMusicSegments(saved);draft[1].start=6;
  assert.equal(draft[0].start,1);assert.equal(saved.bgm_segments[1].start,5);
});
test('current music interval uses full narration slot, not one subtitle screen',()=>{
  assert.deepEqual(selectedRange([{id:'S004',start:20,end:30}],{slot_id:'S004',start:23,end:25},40),{start:20,end:30});
  assert.throws(()=>selectedRange([],{start:4,end:2},40));
});
test('adopting an effect is an explicit enabled draft without catalog-only metadata',()=>{
  const original=[],proposal={id:'advice',asset_id:'notice_soft',start:5,gain_db:-18,enabled:false,reason:'change',slot_id:'S004'};
  const draft=adoptEffectSuggestion(original,proposal,'E01');
  assert.deepEqual(draft,[{id:'E01',enabled:true,asset_id:'notice_soft',start:5,gain_db:-18}]);
  assert.equal(original.length,0);assert.equal(proposal.enabled,false);
  assert.throws(()=>adoptEffectSuggestion([],{asset_id:'fake-cleaning',start:5},'E02'));
});
test('changing music file clears old content binding before save',()=>{
  const saved={asset_id:'a',source_sha256:'old',start:2,end:6};
  assert.deepEqual(changeAudioAsset(saved,'b'),{asset_id:'b',start:2,end:6});
  assert.equal(saved.source_sha256,'old');
});
test('packaging is hidden through the plot and after its final time',()=>{
  const p={enabled:true},r={start:25,end:120};
  assert.equal(packagingActive(p,r,24.99),false);
  assert.equal(packagingActive(p,r,25),true);
  assert.equal(packagingActive(p,r,120),false);
  assert.equal(packagingActive({enabled:false},r,30),false);
  assert.equal(packagingActive(p,{start:null,end:120},30),false);
  assert.equal(packagingActive(p,{start:20.2333125,end:120},20.233312),true);
  assert.equal(packagingActive(p,{start:20.2333125,end:120},20.2333125-1/32000),false);
});
test('product image choice is capped at two and never mutates saved choice',()=>{
  const ids=['a'];assert.deepEqual(selectProductImage(ids,'b',true),['a','b']);assert.deepEqual(ids,['a']);
  assert.deepEqual(selectProductImage(['a','b'],'a',false),['b']);
  assert.deepEqual(selectProductImage(ids,'a',true),['a']);
  assert.throws(()=>selectProductImage(['a','b'],'c',true));
});
test('original image upload accepts only supported static-file types within backend size limit',()=>{
  assert.equal(imageUploadIssue({name:'GLIT.jpg',type:'image/jpeg',size:100}), '');
  assert.equal(imageUploadIssue({name:'GLIT.PNG',type:'image/png',size:8*1024*1024}), '');
  for(const file of [{name:'a.svg',type:'image/svg+xml',size:100},{name:'a.png',type:'image/png',size:8*1024*1024+1},null])assert.ok(imageUploadIssue(file));
});
test('packaging defaults and matching never imply automatic adoption or overwrite',()=>{
  const draft=editablePackaging();assert.equal(draft.enabled,false);assert.equal(draft.texts.length,3);
  const saved=editablePackaging({timing:{slot_id:'S004'}});const edited=editablePackaging(saved);
  assert.equal(samePackaging(saved,edited),true);edited.texts[1]='ส่วนลด 20 บาท';
  assert.equal(samePackaging(saved,edited),false);assert.equal(saved.texts[1],'ส่วนลด 50 บาท');
  edited.timing.slot_id='S012';assert.equal(saved.timing.slot_id,'S004');
});
