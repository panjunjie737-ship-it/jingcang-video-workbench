import test from 'node:test';
import assert from 'node:assert/strict';
import {masterBgmState,masterEffectState,masterPackagingSummary} from '../web/master-workspace.js';

test('master shows all active saved music regions without filling gaps or resurrecting legacy music',()=>{
 const value={saved:true,bgm:{enabled:true,start:0,end:80},bgm_segments:[{id:'b1',enabled:true,start:5,end:10},{id:'b2',enabled:false,start:12,end:16},{id:'b3',enabled:true,start:20,end:25}]};
 const state=masterBgmState(value);assert.deepEqual(state.regions.map(r=>[r.start,r.end]),[[5,10],[20,25]]);
 assert.match(state.status,/2 段/);assert.equal(state.validRange,true);
 assert.equal(masterBgmState({...value,bgm_segments:[]}).configured,false);
 assert.equal(masterBgmState({...value,saved:false}).configured,false);
});
test('legacy music and unreadable state remain distinguishable',()=>{
 assert.equal(masterBgmState({saved:true,bgm:{enabled:true,start:5,end:10}}).regions.length,1);
 assert.match(masterBgmState(null).status,/暂不可用/);
 assert.match(masterBgmState({saved:true,stale:true,bgm_segments:[{enabled:true,start:5,end:10}]}).status,/更新/);
});
test('effect length comes from the current catalog and missing length is not invented',()=>{
 const value={saved:true,effects:[{id:'e1',enabled:true,asset_id:'notice_soft',start:40},{id:'e2',enabled:false,asset_id:'complete_soft',start:70}]};
 const state=masterEffectState(value,[{id:'notice_soft',name:'轻提示',duration:.28}]);
 assert.equal(state.regions.length,1);assert.equal(state.regions[0].end,40.28);assert.equal(state.regions[0].validRange,true);
 const unknown=masterEffectState(value);assert.equal(unknown.regions[0].end,null);assert.equal(unknown.regions[0].validRange,false);assert.match(unknown.status,/时长待核对/);
 assert.equal(masterEffectState({...value,saved:false}).regions.length,0);
});
test('packaging summary requires saved enabled and resolved timing',()=>{
 const value={saved:true,packaging:{enabled:true},packaging_resolved:{start:20.2333125,end:124.5273}};
 assert.match(masterPackagingSummary(value),/00:20.*02:04/);
 assert.equal(masterPackagingSummary({...value,saved:false}),'');
 assert.equal(masterPackagingSummary({...value,packaging:{enabled:false}}),'');
 assert.match(masterPackagingSummary({...value,packaging_resolved:{start:null,end:124}}),/待核对/);
});
