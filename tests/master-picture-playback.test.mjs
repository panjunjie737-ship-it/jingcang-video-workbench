import test from 'node:test';
import assert from 'node:assert/strict';
import {masterPictureAt,pictureCovered,pictureGap,masterSlots,createPictureTransport} from '../web/master-workspace.js';

const reference={available:true,url:'/api/reference.mp4'};
const plan={signature:'p1',stale:false};
const slot={id:'S020',start:100,end:104.13315625,reference_start:80,covered_duration:2,picture_plan:{status:'assigned',applied:true,stale:false,segments:[{kind:'asset',url:'/api/asset-a.mp4',asset_id:'a',start:100,end:104.13315625,source_start:8,source_end:12.13315625,pending_review:true}]}};
const frame=(url='/api/asset-a.mp4',sourceTime=8)=>({gap:false,blocked:false,kind:'asset',url,sourceTime,key:url});
const flush=async()=>{await Promise.resolve();await Promise.resolve();await Promise.resolve();};

test('assigned GLIT uses actual master axis and asset local time, never original reference',()=>{
  const mapped=masterPictureAt(slot,101,reference,plan);
  assert.equal(mapped.url,'/api/asset-a.mp4');assert.equal(mapped.sourceTime,9);assert.equal(mapped.kind,'asset');assert.equal(mapped.pendingReview,true);
  const normalized=masterSlots({slots:[{...slot,start:91.6,end:95.73315625,master_start:100,master_end:104.13315625}]})[0];
  assert.equal(masterPictureAt(normalized,100,reference,plan).sourceTime,8);
  assert.equal(pictureCovered(slot),4.13315625);assert.equal(pictureGap(slot),0);
});
test('segment boundaries are half open and an explicit gap cannot fall back to original footage',()=>{
  const copy=structuredClone(slot);copy.picture_plan.segments=[
    {kind:'asset',url:'/api/a.mp4',start:100,end:101,source_start:4,source_end:5},
    {kind:'reference',url:reference.url,start:101,end:102,source_start:60,source_end:61},
    {kind:'gap',url:null,start:102,end:slot.end,source_start:null,source_end:null}
  ];
  assert.equal(masterPictureAt(copy,101,reference,plan).sourceTime,60);
  assert.equal(masterPictureAt(copy,102,reference,plan).gap,true);
  assert.equal(masterPictureAt(copy,slot.end,reference,plan).gap,true);
  assert.equal(pictureCovered(copy),2);assert.ok(Math.abs(pictureGap(copy)-2.13315625)<1e-9);
});
test('stale, unapplied, overlapping and unsafe assigned media fail closed',()=>{
  for(const change of [{stale:true},{status:'stale',segments:[]},{applied:false}]){
    const copy={...slot,picture_plan:{...slot.picture_plan,...change}};
    assert.equal(masterPictureAt(copy,100,reference,plan).blocked,true);
  }
  assert.equal(masterPictureAt(slot,100,reference,{...plan,stale:true}).blocked,true);
  const copy=structuredClone(slot);copy.picture_plan.segments.push({...copy.picture_plan.segments[0]});
  assert.equal(masterPictureAt(copy,100,reference,plan).blocked,true);
  for(const url of ['//external.example/video.mp4','javascript:alert(1)','https://external.example/video.mp4']){
    copy.picture_plan.segments=[{...slot.picture_plan.segments[0],url}];assert.equal(masterPictureAt(copy,100,reference,plan).blocked,true);
  }
});
test('unassigned and group locked preserve original mapped picture without modifying original sentence timing',()=>{
  const unassigned={...slot,picture_plan:{status:'unassigned',applied:false,segments:[]}};
  assert.equal(masterPictureAt(unassigned,101,reference,plan).sourceTime,81);
  assert.equal(masterPictureAt(unassigned,102,reference,plan).gap,true);
  const locked={...slot,master_group_id:'G001',master_reference_start:0,master_covered_duration:4.13315625};
  assert.equal(masterPictureAt(locked,101,reference,plan).sourceTime,1);assert.equal(locked.reference_start,80);
});
test('short media exhausts into a gap, without looping, stretching or holding final frame',()=>{
  const copy=structuredClone(slot);copy.picture_plan.segments[0].source_end=9;
  assert.equal(masterPictureAt(copy,100.5,reference,plan).sourceTime,8.5);
  assert.equal(masterPictureAt(copy,101,reference,plan).gap,true);
  assert.equal(masterPictureAt(slot,NaN,reference,plan).gap,true);
});
test('one narration slot crosses two engine assets on the same master clock without missing a sample',()=>{
  const copy=structuredClone(slot);copy.picture_plan.segments=[
    {kind:'asset',url:'/api/assets/first.mp4',start:100,end:101,source_start:2,source_end:3},
    {kind:'asset',url:'/api/assets/second.mp4',start:101,end:104.13315625,source_start:0,source_end:3.13315625}
  ];
  assert.equal(masterPictureAt(copy,101-1/32000,reference,plan).url,'/api/assets/first.mp4');
  assert.equal(masterPictureAt(copy,101,reference,plan).url,'/api/assets/second.mp4');
  assert.equal(masterPictureAt(copy,101,reference,plan).sourceTime,0);
  assert.equal(pictureGap(copy),0);
  assert.equal(masterPictureAt(copy,104.13315625-1/32000,reference,plan).gap,false);
});
test('two selected intervals in the same asset have distinct identities even for a sub-tolerance source jump',()=>{
  const copy=structuredClone(slot);copy.picture_plan.segments=[
    {kind:'asset',url:'/api/a.mp4',start:100,end:101,source_start:0,source_end:1},
    {kind:'asset',url:'/api/a.mp4',start:101,end:102,source_start:1.1,source_end:2.1}
  ];
  const first=masterPictureAt(copy,100.99,reference,plan),second=masterPictureAt(copy,101,reference,plan);
  assert.equal(first.url,second.url);assert.notEqual(first.key,second.key);
  assert.equal(second.sourceTime,1.1);
});

class FakeMedia extends EventTarget {
  constructor(name,log){super();this.name=name;this.log=log;this.paused=true;this.readyState=0;this.seeking=false;this.error=null;this.src='';this._time=0;this.playbackRate=1;}
  getAttribute(name){return this[name];}
  setAttribute(name,value){this[name]=value;this.log.push(`${this.name}:src:${value}`);}
  get currentTime(){return this._time;}
  set currentTime(value){this._time=value;this.seeking=true;this.log.push(`${this.name}:seek:${value}`);}
  load(){this.readyState=0;this.error=null;this.log.push(`${this.name}:load`);}
  metadata(){this.readyState=1;this.dispatchEvent(new Event('loadedmetadata'));}
  decoded(){this.readyState=3;this.seeking=false;this.dispatchEvent(new Event('seeked'));this.dispatchEvent(new Event('canplay'));}
  pause(){this.paused=true;this.log.push(`${this.name}:pause`);}
  play(){this.paused=false;this.log.push(`${this.name}:play`);return Promise.resolve();}
  requestVideoFrameCallback(callback){this.frameCallback=callback;return 1;}
  cancelVideoFrameCallback(){this.frameCallback=null;}
  present(mediaTime){const callback=this.frameCallback;this.frameCallback=null;this._time=mediaTime;callback?.(0,{mediaTime});}
}
function setup(){
  const log=[],video=new FakeMedia('picture',log),audio=new FakeMedia('audio',log),errors=[],states=[];let playing=true;
  const transport=createPictureTransport(video,{mayPlay:()=>playing,onState:state=>states.push(state),onError:error=>errors.push(error),timeout:1000});
  return {log,video,audio,errors,states,transport,setPlaying:value=>{playing=value;}};
}
async function ready(c,promise){c.video.metadata();await flush();c.video.decoded();await promise;}
test('changing media freezes narration before load and resumes only after seek/decoded picture, at same rate',async()=>{
  const c=setup();c.audio.paused=false;const promise=c.transport.update(frame(),c.audio,1.25);
  assert.equal(c.audio.paused,true);assert.ok(c.log.indexOf('audio:pause')<c.log.indexOf('picture:load'));
  assert.equal(c.log.includes('audio:play'),false);c.video.metadata();await flush();
  assert.equal(c.video.currentTime,8);assert.equal(c.log.includes('audio:play'),false);
  c.video.decoded();await promise;
  assert.equal(c.audio.paused,false);assert.equal(c.video.playbackRate,1.25);
  assert.ok(c.log.indexOf('picture:play')<c.log.indexOf('audio:play'));c.transport.dispose();
});
test('pause while new media loads cancels old resume even if stale loaded events arrive',async()=>{
  const c=setup();const promise=c.transport.update(frame(),c.audio);c.setPlaying(false);c.audio.pause();c.transport.stop();
  c.video.metadata();c.video.decoded();await promise;assert.equal(c.audio.paused,true);assert.equal(c.log.includes('audio:play'),false);assert.equal(c.errors.length,0);c.transport.dispose();
});
test('rapid A then B navigation only resumes latest media and never old reference',async()=>{
  const c=setup();const a=c.transport.update(frame('/api/a.mp4',8),c.audio);const b=c.transport.update(frame('/api/b.mp4',2),c.audio);
  await ready(c,b);await a;assert.equal(c.video.src,'/api/b.mp4');assert.equal(c.video.currentTime,2);
  assert.equal(c.log.filter(x=>x==='audio:play').length,1);assert.equal(c.errors.length,0);c.transport.dispose();
});
test('buffering pauses narration and resumes from held position instead of letting audio run ahead',async()=>{
  const c=setup();await ready(c,c.transport.update(frame(),c.audio));c.audio._time=101;c.video.readyState=1;c.video.dispatchEvent(new Event('waiting'));
  assert.equal(c.audio.paused,true);await flush();c.video.decoded();await flush();
  assert.equal(c.audio._time,101);assert.equal(c.audio.paused,false);c.transport.dispose();
});
test('selected asset error stops both media, keeps that source and allows explicit reload retry',async()=>{
  const c=setup();const promise=c.transport.update(frame(),c.audio);c.video.error=new Error('not found');c.video.dispatchEvent(new Event('error'));await promise;
  assert.equal(c.audio.paused,true);assert.equal(c.video.src,'/api/asset-a.mp4');assert.equal(c.errors.length,1);
  await ready(c,c.transport.update(frame(),c.audio,1,true));assert.equal(c.audio.paused,false);c.transport.dispose();
});
test('stale assignment halts playback, explicit missing picture continues narration without showing old frame',async()=>{
  const c=setup();c.audio.paused=false;await c.transport.update({gap:true,blocked:true,reason:'stale'},c.audio);
  assert.equal(c.audio.paused,true);assert.equal(c.errors.length,1);
  await c.transport.update({gap:true,blocked:false,reason:'missing'},c.audio);
  assert.equal(c.audio.paused,false);assert.equal(c.video.paused,true);c.transport.dispose();
});
test('ready playback keeps mapping at 1x and rate change does not reload same media',async()=>{
  const c=setup();await ready(c,c.transport.update(frame(),c.audio));const loads=c.log.filter(x=>x==='picture:load').length;
  c.video._time=8.1;await c.transport.update(frame('/api/asset-a.mp4',8.1),c.audio,1.5);
  assert.equal(c.video.playbackRate,1.5);assert.equal(c.log.filter(x=>x==='picture:load').length,loads);c.transport.dispose();
});
test('pause/navigation during delayed picture play cannot restart the narration clock',async()=>{
  const c=setup();let release;c.video.play=()=>new Promise(resolve=>{release=resolve;});
  const promise=c.transport.update(frame(),c.audio);c.video.metadata();await flush();c.video.decoded();await flush();
  c.setPlaying(false);c.transport.stop();release();await promise;
  assert.equal(c.log.includes('audio:play'),false);assert.equal(c.audio.paused,true);c.transport.dispose();
});
test('late completion of old video play cannot pause the newer active asset',async()=>{
  const c=setup();let release,first=true;
  c.video.play=()=>{c.video.paused=false;if(first){first=false;return new Promise(resolve=>{release=resolve;});}return Promise.resolve();};
  const old=c.transport.update(frame('/api/a.mp4',8),c.audio);c.video.metadata();await flush();c.video.decoded();await flush();
  const newer=c.transport.update(frame('/api/b.mp4',2),c.audio);await ready(c,newer);
  release();await old;assert.equal(c.audio.paused,false);assert.equal(c.video.paused,false);assert.equal(c.video.src,'/api/b.mp4');c.transport.dispose();
});
test('gap clock start is stable across animation updates, and cancelled errors stay silent',async()=>{
  const c=setup();let release;
  c.audio.play=()=>new Promise(resolve=>{release=()=>{c.audio.paused=false;resolve();};});
  const gap={gap:true,blocked:false,reason:'missing'};
  const a=c.transport.update(gap,c.audio),b=c.transport.update(gap,c.audio);
  assert.equal(a,b);release();await a;assert.equal(c.audio.paused,false);assert.equal(c.errors.length,0);c.transport.dispose();
});
test('explicit paused seek corrects sub-15ms drift including the excluded G001 boundary frame',async()=>{
  const c=setup();c.setPlaying(false);
  const end=20.2333125,target=end-1/32000,bounded={...frame('/api/reference.mp4',target),sourceStart:12.0628125,sourceEnd:end};
  await ready(c,c.transport.update(bounded,c.audio));
  c.video._time=20.234396;
  const seek=c.transport.update(bounded,c.audio,1,true);await flush();
  assert.equal(c.video.currentTime,target);assert.ok(c.video.currentTime<end);c.video.decoded();await seek;
  assert.equal(c.audio.paused,true);assert.equal(c.video.paused,true);
  c.video._time=target-.005;
  const inside=c.transport.update(bounded,c.audio,1,true);await flush();assert.equal(c.video.currentTime,target);c.video.decoded();await inside;
  c.transport.dispose();
});
test('source upper bound overrides normal drift tolerance and clamps requests to the last legal sample',async()=>{
  const c=setup(),end=10,bounded={...frame('/api/a.mp4',end-1/32000),sourceStart:8,sourceEnd:end};
  await ready(c,c.transport.update(bounded,c.audio));c.video._time=10.001;
  const corrected=c.transport.update(bounded,c.audio);await flush();assert.equal(c.audio.paused,true);assert.equal(c.video.currentTime,end-1/32000);c.video.decoded();await corrected;
  c.setPlaying(false);const clamped=c.transport.update({...bounded,sourceTime:end+.001},c.audio,1,true);await flush();assert.equal(c.video.currentTime,end-1/32000);c.video.decoded();await clamped;c.transport.dispose();
});
test('decoded frame boundary guard holds both clocks before the next animation tick and stops on disposal',async()=>{
  const c=setup(),bounded={...frame('/api/a.mp4',9.99),sourceStart:8,sourceEnd:10};
  await ready(c,c.transport.update(bounded,c.audio));
  c.video.present(9.966666);assert.equal(c.audio.paused,false);
  c.video.present(10);assert.equal(c.audio.paused,true);assert.equal(c.video.paused,true);assert.equal(c.states.at(-1),'loading');
  assert.equal(c.errors.length,0);
  const nextTick=c.transport.update(bounded,c.audio);await flush();assert.equal(c.video.currentTime,9.99);c.video.decoded();await nextTick;
  assert.equal(c.audio.paused,false);assert.equal(c.video.paused,false);assert.equal(c.states.at(-1),'ready');
  c.transport.dispose();assert.equal(c.video.frameCallback,null);
});
test('frame guard is cancelled on stop and source switch, and an old callback cannot pause the new source',async()=>{
  const c=setup(),a={...frame('/api/a.mp4',9.99),sourceStart:8,sourceEnd:10},b={...frame('/api/b.mp4',2),sourceStart:0,sourceEnd:3};
  await ready(c,c.transport.update(a,c.audio));const old=c.video.frameCallback;
  const change=c.transport.update(b,c.audio);assert.equal(c.video.frameCallback,null);await ready(c,change);
  const current=c.video.frameCallback;old(0,{mediaTime:50});assert.equal(c.video.frameCallback,current);assert.equal(c.audio.paused,false);assert.equal(c.video.paused,false);
  c.transport.stop();assert.equal(c.video.frameCallback,null);c.setPlaying(false);c.audio.pause();current(0,{mediaTime:50});assert.equal(c.audio.paused,true);assert.equal(c.errors.length,0);c.transport.dispose();
});
test('browsers without video frame callbacks still enforce source bounds on animation updates',async()=>{
  const c=setup();c.video.requestVideoFrameCallback=undefined;c.video.cancelVideoFrameCallback=undefined;
  const bounded={...frame('/api/a.mp4',9.99),sourceStart:8,sourceEnd:10};
  await ready(c,c.transport.update(bounded,c.audio));c.video._time=10.001;
  const correction=c.transport.update(bounded,c.audio);await flush();assert.equal(c.audio.paused,true);assert.equal(c.video.currentTime,9.99);c.video.decoded();await correction;
  assert.equal(c.audio.paused,false);assert.equal(c.errors.length,0);c.transport.dispose();
});
test('mapped source bounds preserve the approved G001 exclusive end and selected-asset interval',()=>{
  const end=20.2333125,insertion={id:'I001',start:12.0628125,end,reference_start:12.0628125,reference_end:end,covered_duration:end-12.0628125};
  const last=masterPictureAt(insertion,end-1/32000,reference,plan);
  assert.equal(last.sourceEnd,end);assert.equal(last.sourceStart,12.0628125);assert.ok(Math.abs(last.sourceTime-(end-1/32000))<1e-10);
  assert.equal(masterPictureAt(insertion,end,reference,plan).gap,true);
  const assigned=masterPictureAt(slot,101,reference,plan);
  assert.equal(assigned.sourceStart,8);assert.ok(Math.abs(assigned.sourceEnd-12.13315625)<1e-10);
});
test('paused S021 last-sample seek clears a cancelled loading mask when the picture is already decoded',async()=>{
  const c=setup(),end=2.773375,last=end-1/32000;
  const bounded={...frame('/api/media/4cc11f74c055ec409280723d32b01599',last),sourceStart:0,sourceEnd:end};
  await ready(c,c.transport.update(bounded,c.audio));
  c.video._time=2.773361;c.video.readyState=4;c.audio._time=118.304312;
  // A pending resync sets loading, then the finishing segment-end handler
  // pauses, cancels that promise, and seeks to the last legal narration sample.
  const pending=c.transport.update(bounded,c.audio,1,true);
  assert.equal(c.states.at(-1),'loading');
  c.setPlaying(false);c.audio.pause();c.transport.stop();
  await pending;
  const loads=c.log.filter(x=>x==='picture:load').length;
  assert.equal(await c.transport.update(bounded,c.audio),true);
  assert.equal(c.states.at(-1),'ready');
  assert.equal(c.video.paused,true);assert.equal(c.audio.paused,true);
  assert.equal(c.video.currentTime,2.773361);assert.ok(c.video.currentTime<end);
  assert.equal(c.audio.currentTime,118.304312);
  assert.equal(c.log.filter(x=>x==='picture:load').length,loads);
  assert.equal(c.errors.length,0);c.transport.dispose();
});
test('a stopped decoded boundary guard recovers its mask without accepting an excluded source frame',async()=>{
  const c=setup(),end=20.2333125,last=end-1/32000;
  const bounded={...frame('/api/reference.mp4',last),sourceStart:12.0628125,sourceEnd:end};
  await ready(c,c.transport.update(bounded,c.audio));c.video.present(end);
  assert.equal(c.states.at(-1),'loading');
  c.setPlaying(false);c.audio.pause();c.transport.stop();
  const corrected=c.transport.update(bounded,c.audio);await flush();
  assert.equal(c.states.at(-1),'loading');assert.equal(c.video.currentTime,last);
  assert.ok(c.video.currentTime<end);c.video.decoded();await corrected;
  assert.equal(c.states.at(-1),'ready');assert.equal(c.audio.paused,true);assert.equal(c.video.paused,true);
  c.transport.dispose();
});

test('async load and buffer resume retain picture rate combined with preview rate',async()=>{
  const c=setup();
  const mapped={...frame(),playbackRate:.8};
  await ready(c,c.transport.update(mapped,c.audio,1.25));
  assert.equal(c.video.playbackRate,1);
  c.video.readyState=1;c.video.dispatchEvent(new Event('waiting'));
  await flush();c.video.decoded();await flush();
  assert.equal(c.video.playbackRate,1);
  c.transport.dispose();
});
