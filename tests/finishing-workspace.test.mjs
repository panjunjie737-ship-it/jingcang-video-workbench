import test from 'node:test';
import assert from 'node:assert/strict';
import {splitCaption,captionAt,readableThaiLines,packagingCueIndex,captionPreview,currentCaptionLayoutWarnings} from '../web/finishing-workspace.js';
test('split uses actual playhead and preserves complete words',()=>{
 const cue={slot_id:'S001',start:2,end:10,text:'hello world'};
 const parts=splitCaption(cue,6,4.25,'next');
 assert.deepEqual(parts.map(c=>[c.text,c.start,c.end]),[['hello',2,4.25],['world',4.25,10]]);
 assert.equal(parts[1].slot_id,'S001');
});
test('split refuses boundary times and intra-word cuts',()=>{
 const cue={start:0,end:10,text:'hello world'};
 for(const at of [0,10,NaN])assert.throws(()=>splitCaption(cue,6,at,'n'));
 assert.throws(()=>splitCaption(cue,2,4,'n'));
 assert.throws(()=>splitCaption({...cue,text:'กิ ขา'},1,4,'n'));
});
test('caption boundaries are half-open with no caption on silent action',()=>{
 const captions=[{start:0,end:3},{start:7,end:9}];
 assert.equal(captionAt(captions,2.999),0);
 assert.equal(captionAt(captions,3),-1);
 assert.equal(captionAt(captions,7),1);
 assert.equal(captionAt(captions,9),-1);
});
test('packaging seek selects current narration and tolerates browser microsecond rounding',()=>{
 const cues=[{slot_id:'S001',start:0,end:3},{slot_id:'S004',start:20.2333125,end:26}];
 assert.equal(packagingCueIndex(cues,{slot_id:'S004',start:20.2333125}),1);
 assert.equal(captionAt(cues,20.233312),1);
 assert.equal(captionAt(cues,20.2333125-1/32000),-1);
 assert.equal(captionAt(cues,26),-1);
});
test('saved preview uses export-calibrated Thai lines without changing editable source or times',()=>{
 const original={slot_id:'S021',start:65,end:72,text:'ข้อความต้นฉบับ'};
 const display={...original,text:'ข้อความ\nต้นฉบับ',lines:2,bounds:{width:540}};
 const value={saved:true,stale:false,captions:[original],display_captions:[display],caption_layout_version:'v1'};
 assert.equal(captionPreview(value).captions[0],display);
 assert.equal(captionPreview(value).calibrated,true);
 assert.equal(captionPreview(value,true).captions[0],original);
 assert.equal(captionPreview({...value,saved:false}).calibrated,false);
 assert.equal(captionPreview({...value,stale:true}).calibrated,false);
 assert.equal(captionPreview({saved:true,captions:[original]}).captions[0],original);
 assert.equal(original.text,'ข้อความต้นฉบับ');assert.equal(display.start,original.start);assert.equal(display.end,original.end);
});
test('unchanged long Thai captions still show layout warnings independent of script differences',()=>{
 const text='ข้อความต้นฉบับ';
 const value={saved:true,captions:[{slot_id:'S021',text}],slots:[{id:'S021',th:text}],display_captions:[{slot_id:'S021',text:'ข้อความ\nต้น\nฉบับ',lines:3}],caption_warnings:['S021 当前字幕需 3 行才能完整显示；建议按真实气口细分。','S022 当前字幕需 5 行才能完整显示；建议按真实气口细分。']};
 assert.deepEqual(currentCaptionLayoutWarnings(value,'S021'),['S021 当前字幕需 3 行才能完整显示；建议按真实气口细分。','另有 1 条字幕需按真实气口细分，请逐句核对。']);
 assert.deepEqual(currentCaptionLayoutWarnings(value,'S021',true),[]);
});
test('Thai wrapping retains every character except whitespace',()=>{
 const value='คุณดูสิ ความแตกต่างก่อนและหลังทำความสะอาดชัดเจนมาก';
 const result=readableThaiLines(value,15);
 assert.equal(result.replace(/\s/g,''),value.replace(/\s/g,''));
 assert.ok(result.includes('\n'));
 assert.ok(result.split('\n').every(line=>!/^\p{M}/u.test(line)));
});
import {finishingState,exportedMasterFile,validateCaptionLines} from '../web/finishing-workspace.js';
test('default appearance cannot masquerade as adopted export settings',()=>{
 const value={saved:false,binding:{a:1},current_binding:{a:1},stale:false};
 assert.equal(finishingState(value).canExport,false);
 assert.match(finishingState(value).label,/尚未采用/);
 assert.equal(finishingState(value,{dirty:true}).saveLabel,'保存并采用');
});
test('binding migration requires rebuild, reviewed migration can be confirmed',()=>{
 assert.equal(finishingState({saved:true,binding:{audio:'old'},current_binding:{audio:'new'},stale:true}).canSave,false);
 const state=finishingState({saved:true,binding:{audio:'new'},current_binding:{audio:'new'},stale:true,needs_review:true});
 assert.equal(state.canSave,true);assert.equal(state.canExport,false);assert.equal(state.saveLabel,'已核对，保存采用');
 assert.equal(finishingState({saved:true},{busy:true}).canSave,false);
});
test('actual artifact names must be safe and multiline captions stay bounded',()=>{
 assert.equal(exportedMasterFile({outputs:[{name:'actual-master-01.mp4'}]}),'actual-master-01.mp4');
 assert.equal(exportedMasterFile({outputs:[{name:'../escape.mp4'}]}),null);
 assert.throws(()=>validateCaptionLines('one\ntwo\nthree'));
 assert.throws(()=>validateCaptionLines('one\n\ntwo'));
 assert.equal(validateCaptionLines('one\ntwo'),'one\ntwo');
});
