const {test}=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs');
const modulePromise=import('data:text/javascript;base64,'+Buffer.from(fs.readFileSync('web/material-review-round.js','utf8')).toString('base64'));
const data=()=>({run_id:'run-a',revision:10,samples:[{id:'a'},{id:'b'},{id:'c',human:{decision:'uncertain'}},{id:'done',human:{decision:'usable'}},{id:'trash',deleted:true}],calibration:{stale:false,casebook:{local_comparison:{status:'ready',sample_plan:[{id:'a'},{id:'b'},{id:'c'},{id:'a'},{id:'done'},{id:'trash'},{id:'missing'}]}}}});
const esc=v=>String(v).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
test('only current actionable suggestions start a stable round; never mutate source data',async()=>{
 const {beginRound,roundView}=await modulePromise,d=data(),before=JSON.stringify(d),r=beginRound(d);
 assert.deepEqual(r.ids,['a','b','c']);assert.equal(JSON.stringify(d),before);
 const v=roundView(r,d);assert.equal(v.total,3);assert.equal(v.pending,3);assert.equal(v.nextId,'a');
});
test('saving one result and invalidating calibration retains remaining round and progress',async()=>{
 const {beginRound,roundView}=await modulePromise,d=data(),r=beginRound(d);
 d.samples[0].human={decision:'usable'};d.revision++;d.calibration={stale:true};
 let v=roundView(r,d);assert.deepEqual(v.items.map(s=>s.id),['a','b','c']);assert.equal(v.done,1);assert.equal(v.pending,2);assert.equal(v.nextId,'b');
 d.samples[1].human={decision:'unusable'};d.samples[2].human={decision:'usable'};
 v=roundView(r,d);assert.equal(v.done,3);assert.equal(v.pending,0);assert.equal(v.nextId,null);
});
test('stale comparison cannot start a new round, active round is scoped to its batch',async()=>{
 const {beginRound,roundView}=await modulePromise,d=data(),r=beginRound(d);
 d.calibration.stale=true;assert.equal(beginRound(d),null);
 d.run_id='run-b';const v=roundView(r,d);assert.equal(v.valid,false);assert.deepEqual(v.items,[]);assert.equal(v.nextId,null);
});
test('uncertain, failed saves and deleted/missing items cannot be counted as approvals',async()=>{
 const {beginRound,roundView}=await modulePromise,d=data(),r=beginRound(d);
 assert.equal(roundView(r,d).done,0); // Failed saves do not change authoritative data.
 d.samples[0].deleted=true;d.samples=d.samples.filter(s=>s.id!=='b');
 const v=roundView(r,d);assert.equal(v.skipped,2);assert.equal(v.done,0);assert.equal(v.pending,1);assert.equal(v.nextId,'c');
});
test('round toolbar remains usable with stale diagnostic and provides explicit exit',async()=>{
 const {beginRound,roundSummary}=await modulePromise,d=data(),r=beginRound(d);
 d.samples[0].human={decision:'unusable'};d.calibration.stale=true;
 const html=roundSummary(r,d,esc);assert.ok(html.includes('已保存 1 / 3'));assert.ok(html.includes('data-round-next'));assert.ok(html.includes('返回全部片段'));assert.ok(html.includes('重新校准'));
 assert.equal(roundSummary(null,d,esc),'');
});
