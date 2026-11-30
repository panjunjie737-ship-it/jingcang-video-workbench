import assert from 'node:assert/strict';
import {test} from 'node:test';
import {readFile} from 'node:fs/promises';
import vm from 'node:vm';
const source=await readFile(new URL('../web/material-usage.js',import.meta.url),'utf8');
const module=await import('data:text/javascript;base64,'+Buffer.from(source.replace(/^import .*;\r?\n/gm,'')).toString('base64'));
const fields={purpose:'product_display',object:'眼膜包装',action:'展示包装',status:'needs_review',evidence:''};
const suggestion=(source,category='产品包装展示')=>({fields:{...fields},source,category});
test('partial category suggestions keep known purpose and object while leaving uncertain action blank',()=>{
  const view=data();view.assets[0].usage_suggestion.fields={...fields,action:''};
  const result=module.usageSuggestion(view,'asset','a');
  assert.equal(result.purpose,'product_display');assert.equal(result.object,'眼膜包装');assert.equal(result.action,'');
  assert.equal(result.status,'needs_review');assert.equal(result.evidence,'');
  assert.throws(()=>module.usageRequest(view,'asset','a',result,false),/动作/);
});
const data=()=>({writable:true,context_digest:'context',slot_signature:null,asset_signature:null,material_revision:1,reference_url:'/test-video.mp4',purposes:[{value:'product_display',label:'产品展示'},{value:'skin_before',label:'使用前问题'},{value:'unknown',label:'待核对'}],coverage:{total_slots:2,total_assets:3,observed_slots:0,observed_assets:0},assistance:{matched_slots:['S002'],note:'只读建议，等待看画面'},slots:[{id:'S001',start:0,end:3,zh:'第一段',observation:null,usage_suggestion:null,review_candidates:[],assistance_note:'剧情保留原片'},{id:'S002',start:3,end:6,zh:'包装',observation:null,usage_suggestion:suggestion('framework_requirement'),review_candidates:['a','b','c'],assistance_note:'有同产品包装可核对'}],assets:[{id:'a',status:'approved',quality:'ok',available:true,category:'产品包装展示',duration:3,url:'/test-video.mp4',observation:null,usage_suggestion:suggestion('approved_category')},{id:'b',status:'pending',quality:'ok',available:true,category:'产品包装展示',duration:3,observation:null,usage_suggestion:suggestion('approved_category')},{id:'c',status:'approved',quality:'ok',available:false,category:'产品包装展示',duration:3,observation:null,usage_suggestion:suggestion('approved_category')}]});
test('read-only suggestions prefill empty entries without evidence, attestation, dirty state or writes',async()=>{
  const calls=[],state=module.usageState(async(...args)=>{calls.push(args);return data();},'/usage');await state.load();
  assert.deepEqual(state.draft('slot','S002').value,fields);assert.deepEqual(state.draft('asset','a').value,fields);
  assert.equal(state.draft('slot','S002').confirmed,false);assert.equal(state.isDirty(),false);assert.equal(calls.length,1);
  await assert.rejects(state.save('slot','S002'),/说明/);assert.equal(calls.length,1);
});
test('saved observations and edited drafts outrank new suggestions on reload',async()=>{
  let view=data();view.slots[1].observation={purpose:'skin_before',object:'眼周',action:'展示皱纹',status:'observed',evidence:'人工已核对'};
  const state=module.usageState(async()=>structuredClone(view),'/usage');await state.load();assert.equal(state.draft('slot','S002').value.purpose,'skin_before');
  state.edit('asset','a',{object:'人工改为外盒',evidence:'自己的观察'});view.assets[0].usage_suggestion.fields.object='新的自动建议';await state.load();
  assert.equal(state.draft('asset','a').value.object,'人工改为外盒');assert.equal(state.draft('asset','a').value.evidence,'自己的观察');
});
test('unapproved, unavailable or bad-quality assets never receive suggestions or quick matches',()=>{
  const view=data();assert.equal(module.usageSuggestion(view,'asset','b'),null);assert.equal(module.usageSuggestion(view,'asset','c'),null);
  view.assets[0].quality='short';assert.equal(module.usageSuggestion(view,'asset','a'),null);
  view.assets[0].quality='ok';assert.deepEqual(module.reviewTargets(view,'S002').map(a=>a.id),['a']);
});
test('suggested fields cannot smuggle evidence or an observed status',()=>{
  const view=data();view.slots[1].usage_suggestion.fields={...fields,evidence:'自动伪造证据',status:'observed'};
  const value=module.usageSuggestion(view,'slot','S002');assert.equal(value.evidence,'');assert.equal(value.status,'needs_review');
  view.slots[1].usage_suggestion.source='approved_category';assert.equal(module.usageSuggestion(view,'slot','S002'),null);
});

const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
async function mount(view){
  const calls=[],nodes=new Map();let markup='';
  function node(id){if(!nodes.has(id))nodes.set(id,{isConnected:true,disabled:false,value:'',checked:false,textContent:'',classList:{toggle(){}},dataset:{},pause(){},addEventListener(){},scrollIntoView(){},prepend(el){if(el.id)nodes.set('#'+el.id,el);},querySelector:selector=>node(selector),elements:{confirmed:{checked:false}}});return nodes.get(id);}
  const container={isConnected:true,scrollIntoView(){},get innerHTML(){return markup;},set innerHTML(value){markup=value;nodes.clear();},querySelector(selector){if(selector==='#usage-form'&&!markup.includes('id="usage-form"'))return null;return node(selector);},querySelectorAll(selector){
    if(selector==='[data-usage-mode]')return ['slot','asset'].map(mode=>Object.assign(node('mode:'+mode),{dataset:{usageMode:mode}}));
    if(selector==='[data-usage-slot-jump]')return [...markup.matchAll(/data-usage-slot-jump="([^"]+)"/g)].map(m=>Object.assign(node('jump:'+m[1]),{dataset:{usageSlotJump:m[1]}}));
    if(selector==='[data-usage-review-asset]')return [...markup.matchAll(/data-usage-review-asset="([^"]+)"/g)].map(m=>Object.assign(node('asset:'+m[1]),{dataset:{usageReviewAsset:m[1]}}));return [];
  }};
  const context=vm.createContext({console,document:{createElement:()=>({})},playRange(){}});
  vm.runInContext(source.replace(/^import .*;\r?\n/gm,'').replace(/\bexport (?=function)/g,'')+'\nglobalThis.usagePanel=usagePanel;',context);
  const panel=context.usagePanel({root:{querySelector:()=>container},api:async(...args)=>{calls.push(args);return structuredClone(view);},esc,base:'/materials',query:'',alive:()=>true,getSlot:()=>({id:'S001'}),pause(){}});
  panel.mount();await new Promise(resolve=>setImmediate(resolve));return {panel,node,container,calls};
}
test('quick review navigation makes no writes and copy uses the reviewed dropdown slot, not the main-page slot',async()=>{
  const view=data();view.slots[0].observation={...fields,object:'错误的第一段对象',evidence:'第一段已看',status:'observed'};view.slots[1].observation={...fields,object:'正确的第二段对象',evidence:'第二段已看',status:'observed'};
  const page=await mount(view);page.node('#usage-target').onchange({target:{value:'S002'}});
  page.node('asset:a').onclick();assert.match(page.node('#usage-copy-requirements').textContent,/S002/);
  page.node('#usage-copy-requirements').onclick();assert.match(page.container.innerHTML,/value="正确的第二段对象"/);assert.doesNotMatch(page.container.innerHTML,/第二段已看<\/textarea>/);
  assert.equal(page.calls.filter(([,method])=>method==='PUT').length,0);
});
test('matched-slot navigation and suggestion provenance are visible without auto-saving or marking reviewed',async()=>{
  const page=await mount(data());assert.match(page.container.innerHTML,/data-usage-slot-jump="S002"/);page.node('jump:S002').onclick();
  assert.match(page.container.innerHTML,/文案画面要求/);assert.match(page.container.innerHTML,/待.*核对/);assert.match(page.container.innerHTML,/data-usage-review-asset="a"/);assert.doesNotMatch(page.container.innerHTML,/data-usage-review-asset="b"/);
  page.node('asset:a').onclick();assert.match(page.container.innerHTML,/已审核分类/);assert.match(page.container.innerHTML,/产品包装展示/);assert.equal(page.panel.isDirty(),false);
  assert.equal(page.calls.filter(([,method])=>method==='PUT').length,0);
});
