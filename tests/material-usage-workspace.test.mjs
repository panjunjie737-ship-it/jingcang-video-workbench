import assert from 'node:assert/strict';
import {test} from 'node:test';
import {readFile} from 'node:fs/promises';
import vm from 'node:vm';
const source=(await readFile(new URL('../web/material-workspace.js',import.meta.url),'utf8')).replace(/^import .*;\r?\n/gm,'').replace(/\bexport (?=(?:async )?function)/g,'');
const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
async function mount({picked=false,suggestion='产品包装展示'}={}){
  const nodes=new Map(),writes=[];let usage,guard,usageDirty=false,purposeRefreshes=0;
  const append=element=>{if(element.id)nodes.set('#'+element.id,element);};
  function node(key){if(!nodes.has(key))nodes.set(key,{isConnected:true,value:'',disabled:false,innerHTML:'',textContent:'',append,parentElement:{append},classList:{toggle(){}},querySelector:s=>node(key+' '+s),querySelectorAll:()=>[]});return nodes.get(key);}
  const root={isConnected:true,innerHTML:'',querySelector:s=>s==='#material-reference'?null:node(s),querySelectorAll:()=>[]};
  let plan={revision:1,framework_digest:'digest',name:'测试',material:{id:'p',name:'眼膜',categories:['人物口播','产品包装展示'],counts:{}},summary:{with_candidates:0,total:1,with_eligible:0,unique_assets:0},slots:[{id:'S001',category:'人物口播',category_suggestion:suggestion,asset_ids:picked?['existing']:[],ranges:{},candidates:picked?[{id:'existing',available:false}]:[],zh:'文案',th:'ไทย',speaker:'角色',role:'画面',requirement:'包装'}]};
  const api=async(url,method='GET',body)=>{
    if(method==='PUT'){writes.push(structuredClone(body));plan={...plan,...structuredClone(body),revision:plan.revision+1};return structuredClone(plan);}
    if(url==='/jobs')return [];
    if(url.startsWith('/assets?'))return {items:[],total:0};
    if(url.includes('/visual'))return {status:'idle',message:'test',defaults:{},objects:{},actions:{}};
    return structuredClone(plan);
  };
  const context=vm.createContext({URLSearchParams,encodeURIComponent,console,document:{createElement:()=>({})},window:{scrollY:0,scrollTo(){}},requestAnimationFrame(){},qualityPanel:()=>({stop(){},drawDetails(){},invalidate(){}}),usagePanel:options=>{usage=options;return{isDirty:()=>usageDirty,mount(){},selectSlot(){},selectAsset(){},planSaved:async()=>{purposeRefreshes++;}};},protectDraft:(ctx,isDirty)=>guard=isDirty,getWorkflowView:()=>({}),saveWorkflowView(){},playRange(){}});
  vm.runInContext(source+'\nglobalThis.renderMaterials=renderMaterials;',context);
  await context.renderMaterials({root,api,esc,navigate(){},isCurrent:()=>true},{product_id:'source',name:'眼膜'},'framework');
  return {root,node,writes,usage,guard,setUsageDirty:value=>usageDirty=value,get purposeRefreshes(){return purposeRefreshes;}};
}
test('explicit product category suggestion only changes the selected draft and requires plan save',async()=>{
  const page=await mount();assert.equal(page.writes.length,0);
  page.node('#use-slot-category-suggestion').onclick();assert.equal(page.writes.length,0);assert.equal(page.guard(),true);
  await page.node('#save-materials').onclick();assert.equal(page.writes[0].slots[0].category,'产品包装展示');assert.equal(page.purposeRefreshes,1);
});
test('suggestion never overwrites a slot with existing candidate choices',async()=>{
  const page=await mount({picked:true});const button=page.node('#use-slot-category-suggestion');assert.equal(button.disabled,true);
  button.onclick();await page.node('#save-materials').onclick();
  assert.equal(page.writes[0].slots[0].category,'人物口播');assert.deepEqual(page.writes[0].slots[0].asset_ids,['existing']);
});
test('purpose-save callback leaves plan edits intact and purpose drafts participate in leave protection',async()=>{
  const page=await mount();page.setUsageDirty(true);assert.equal(page.guard(),true);page.setUsageDirty(false);assert.equal(page.guard(),false);
  page.node('#slot-category').onchange({target:{value:'产品包装展示'}});page.usage.onSaved();
  assert.equal(page.writes.length,0);assert.equal(page.guard(),true);
  await page.node('#save-materials').onclick();assert.equal(page.writes[0].slots[0].category,'产品包装展示');
});
