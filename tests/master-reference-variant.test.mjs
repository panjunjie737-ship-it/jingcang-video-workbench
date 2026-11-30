import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {masterPictureAt} from '../web/master-workspace.js';

const reference={available:true,url:'/api/original'};
const media={group_id:'G001',variant_id:'a'.repeat(64),variant_sha256:'a'.repeat(64),mapping_signature:'b'.repeat(64),
  mapping:'identity-pts-v1',source_start:0,source_end:20.2333125,applied:true,available:true,stale:false,
  url:'/api/browser/production/p/master/reference-variants/v/media?product_id=owned'};
const plan={stale:false,group_media:[media]};
const slots=[
  {id:'S001',start:0,end:3.5410625,master_reference_start:0,master_covered_duration:3.5410625,master_group_id:'G001'},
  {id:'I001',start:12.0628125,end:20.2333125,master_reference_start:12.0628125,master_covered_duration:8.1705,master_group_id:'G001'},
];
test('only G001 locked group and its silent tail use identity clean video',()=>{
  const before=structuredClone(reference);
  for(const [slot,time] of [[slots[0],1],[slots[1],20.2]]){
    const result=masterPictureAt(slot,time,reference,plan);
    assert.equal(result.url,media.url);assert.equal(result.sourceTime,time);assert.equal(result.pendingReview,true);
  }
  assert.equal(masterPictureAt(slots[1],20.2333125,reference,plan).gap,true);
  assert.equal(Math.ceil(slots[1].end*30),607);
  assert.equal(masterPictureAt({id:'S004',start:21,end:22,reference_start:20.4,covered_duration:1},21.5,reference,plan).url,reference.url);
  assert.deepEqual(reference,before);
  // The original listening player remains bound to data.reference.url.
  const code=readFileSync(new URL('../web/master-workspace.js',import.meta.url),'utf8');
  assert.match(code, /id="master-source"[^\n]*data\.reference\.url/);
});
test('invalid clean binding blocks group instead of quietly falling back to original',()=>{
  for(const changes of [{stale:true},{applied:false},{available:false},{mapping:'shift'},{source_end:1},
                        {url:'https://outside/video.mp4'},{url:'//outside/video.mp4'}]){
    assert.equal(masterPictureAt(slots[0],1,reference,{...plan,group_media:[{...media,...changes}]}).blocked,true);
  }
  assert.equal(masterPictureAt(slots[0],1,reference,{...plan,stale:true}).blocked,true);
  assert.equal(masterPictureAt(slots[0],1,reference,{...plan,group_media:[media,media]}).blocked,true);
});
