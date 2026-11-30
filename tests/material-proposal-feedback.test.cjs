const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const {test}=require('node:test');

const escape=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const source=fs.readFileSync(path.join(__dirname,'../web/material-workspace.js'),'utf8')
  .replace(/^import .*;\r?\n/gm,'').replace(/\bexport (?=(?:async )?function)/g,'');
function slot(id,ids=[]){return {id,asset_ids:ids,category:'清洁',ranges:{},candidates:ids.map(id=>({id,available:false})),zh:'测试文案',th:'ไทย',speaker:'角色',role:'演示',requirement:'清洁动作'};}
function fixture(slots=[slot('S001'),slot('S002')]){
  return {revision:0,framework_digest:'digest',name:'测试框架',slots,proposal_config:{categories:[]},material:{id:'material',name:'素材库',counts:{pending:4},categories:['清洁']},summary:{with_candidates:0,total:slots.length,with_eligible:0,unique_assets:0},picture_usage:{status:'missing',reason:'尚未建立本框架镜头用途证据'},audio_ready:false,grouping_method:'逐段',reference:null};
}
async function mount(plan,proposal,failures={}){
  const nodes=new Map(),writes=[];
  function node(key){if(!nodes.has(key))nodes.set(key,{isConnected:true,disabled:false,value:'',innerHTML:'',textContent:'',append(){},parentElement:{append(){}},classList:{toggle(){}},querySelector:selector=>node(key+' '+selector),querySelectorAll:()=>[]});return nodes.get(key);}
  const root={isConnected:true,innerHTML:'',querySelector:selector=>selector==='#material-reference'?null:node(selector),querySelectorAll:()=>[]};
  let current=structuredClone(plan);
  const api=async(url,method='GET',body)=>{
    if(method==='PUT'){
      writes.push(structuredClone(body));
      if(writes.length===failures.put)throw new Error('模拟保存失败');
      const slots=body.slots.map(s=>({...current.slots.find(old=>old.id===s.id),...structuredClone(s),candidates:s.asset_ids.map(id=>({id,available:false}))}));
      current={...current,...structuredClone(body),slots,revision:current.revision+1};return structuredClone(current);
    }
    if(url.includes('/proposal')){if(failures.proposal)throw new Error('模拟候选请求失败');return {...structuredClone(proposal),revision:current.revision};}
    if(url==='/jobs')return [];
    if(url.includes('/assets?'))return {items:[],total:0};
    if(url.includes('/visual'))return {status:'ready',message:'本地索引可用',defaults:{},objects:{},actions:{}};
    return structuredClone(current);
  };
  const context=vm.createContext({URLSearchParams,encodeURIComponent,console,document:{createElement:()=>({})},window:{scrollY:0,scrollTo(){}},requestAnimationFrame(){},qualityPanel:()=>({stop(){},drawDetails(){},invalidate(){}}),usagePanel:()=>({mount(){},isDirty:()=>false,planSaved:async()=>{},selectSlot(){},selectAsset(){}}),playRange(){},protectDraft(){},getWorkflowView:()=>({}),saveWorkflowView(){}});
  vm.runInContext(source+'\nglobalThis.renderMaterials=renderMaterials;',context);
  await context.renderMaterials({root,api,esc:escape,navigate(){},isCurrent:()=>true},{product_id:'p',name:'产品'},'framework');
  return {root,node,writes,click:async()=>{await node('#suggest-materials').onclick();},get current(){return current;}};
}

test('用途缺失原因在首次打开时可见，且不会作为 HTML 执行',async()=>{
  const plan=fixture();plan.picture_usage.reason='尚未建立用途 <img src=x onerror=alert(1)>';
  const page=await mount(plan,{slots:[]});
  assert.ok(page.root.innerHTML.includes('尚未建立用途 &lt;img src=x onerror=alert(1)&gt;'));
  assert.ok(!page.root.innerHTML.includes('<img src=x onerror=alert(1)>'));
  assert.equal(page.writes.length,0);
});

test('40 个空建议不会保存空变更或报告填入成功',async()=>{
  const plan=fixture(Array.from({length:40},(_,i)=>slot('S'+String(i+1).padStart(3,'0'))));
  const page=await mount(plan,{slots:plan.slots,picture_usage:plan.picture_usage,warnings:[plan.picture_usage.reason],excluded:[]});
  await page.click();
  assert.equal(page.writes.length,0);
  assert.match(page.node('#material-message').textContent,/未新增|新增 0/);
  assert.ok(page.root.innerHTML.includes('尚未建立本框架镜头用途证据'));
});

test('按分镜 ID 接收建议，保留已有候选，只统计实际新增',async()=>{
  const plan=fixture([slot('S001',['human']),slot('S002'),slot('S003')]);
  plan.picture_usage={status:'ready',reason:''};
  const page=await mount(plan,{slots:[{id:'S003',asset_ids:['b']},{id:'S001',asset_ids:['replace-human']},{id:'S002',asset_ids:['a','a','b']}],picture_usage:plan.picture_usage,warnings:[],excluded:[]});
  await page.click();
  assert.equal(page.writes.length,1);
  assert.deepEqual(page.current.slots.map(s=>s.asset_ids),[['human'],['a','b'],['b']]);
  assert.match(page.node('#material-message').textContent,/2 段.*3 个候选.*2 个不同镜头/);
});

test('警告与排除原因显示摘要并转义，建议不会改写已有候选',async()=>{
  const plan=fixture([slot('S001',['human'])]);
  const page=await mount(plan,{slots:[{id:'S001',asset_ids:[]}],picture_usage:plan.picture_usage,warnings:['请核对 <script>bad()</script>'],excluded:[{slot:'S001',asset_id:'x',reason:'动作 <b>不符</b>'},{slot:'S001',asset_id:'y',reason:'动作 <b>不符</b>'}]});
  await page.click();
  assert.equal(page.writes.length,0);
  assert.deepEqual(page.current.slots[0].asset_ids,['human']);
  assert.ok(page.root.innerHTML.includes('请核对 &lt;script&gt;bad()&lt;/script&gt;'));
  assert.ok(page.root.innerHTML.includes('动作 &lt;b&gt;不符&lt;/b&gt;'));
  assert.match(page.root.innerHTML,/排除 2/);
  assert.ok(!page.root.innerHTML.includes('<script>bad()</script>'));
});

test('有未保存分类时先保存草稿，零新增不再保存第二次',async()=>{
  const plan=fixture();
  const page=await mount(plan,{slots:plan.slots,picture_usage:plan.picture_usage,warnings:[],excluded:[]});
  page.node('#slot-category').onchange({target:{value:'产品包装'}});
  await page.click();
  assert.equal(page.writes.length,1);
  assert.equal(page.writes[0].slots[0].category,'产品包装');
  assert.match(page.node('#material-message').textContent,/未新增|新增 0/);
});

test('保存草稿后候选请求失败，继续编辑和保存不会丢失新分类',async()=>{
  const plan=fixture();
  const page=await mount(plan,{slots:plan.slots},{proposal:true});
  page.node('#slot-category').onchange({target:{value:'first-edit'}});
  await page.click();
  assert.match(page.node('#material-message').textContent,/模拟候选请求失败/);
  assert.equal(page.current.slots[0].category,'first-edit');
  page.node('#slot-category').onchange({target:{value:'second-edit'}});
  await page.node('#save-materials').onclick();
  assert.equal(page.writes.length,2);
  assert.equal(page.writes[1].slots[0].category,'second-edit');
  assert.equal(page.current.slots[0].category,'second-edit');
});

test('新增候选保存失败后保留草稿，可再次保存同一批候选',async()=>{
  const plan=fixture([slot('S001',['human']),slot('S002')]);
  const page=await mount(plan,{slots:[{id:'S002',asset_ids:['a']}],warnings:[],excluded:[]},{put:1});
  await page.click();
  assert.match(page.node('#material-message').textContent,/模拟保存失败/);
  assert.match(page.root.innerHTML,/保存素材安排（未保存）/);
  assert.ok(page.node('#slot-list').innerHTML.includes('1 个候选'));
  assert.deepEqual(page.current.slots.map(s=>s.asset_ids),[['human'],[]]);
  await page.node('#save-materials').onclick();
  assert.deepEqual(page.current.slots.map(s=>s.asset_ids),[['human'],['a']]);
  assert.equal(page.writes.length,2);
});
