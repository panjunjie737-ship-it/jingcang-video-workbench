import {test,before,after} from 'node:test';
import assert from 'node:assert/strict';
import {createServer} from 'node:http';
import {readFile} from 'node:fs/promises';
import {fileURLToPath} from 'node:url';
import path from 'node:path';
import {createRequire} from 'node:module';
import {copyLineStatus,copyReviewState,sourceIssues,translationIssues} from '../web/copy-editor.js';
const runtimeRequire=createRequire(path.join(process.env.USERPROFILE,'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/package.json'));
const {chromium}=runtimeRequire('playwright');
const web=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'../web');
let browser,server,origin;
const problem=(origin='prepare')=>({id:origin+'-problem',kind:'meaning',quote:'中文',reason:origin==='translation'?'泰文遗漏含义':'原意需核对',suggestion:'建议用词',resolved:false,origin});
const row=(id,extra={})=>({id,zh:'中文'+id,original:'原话'+id,th:'ข้อความ',back_zh:'回译'+id,start:Number(id.slice(1)),end:Number(id.slice(1))+1,speaker_id:'s1',issues:[],translation_stale:false,translation_needs_repair:false,translation_status:'ready',...extra});
const draft=(lines=[row('L1'),row('L2'),row('L3')])=>({revision:7,title:'全文对照',stage:'editing',lines,speakers:{s1:{label:'女租客',role:'剧情',uncertain:false},s2:{label:'房东',role:'剧情',uncertain:false}},rules:[],translate_target_ids:[],can_classify:true,operation:null});
const mixed=()=>draft([row('L1',{translation_stale:true,translation_status:'stale'}),row('L2',{translation_needs_repair:true,translation_status:'needs_repair',issues:[problem('translation')]}),row('L3')]);
before(async()=>{
  server=createServer(async(req,res)=>{try{const name=new URL(req.url,'http://localhost').pathname;if(name==='/'){res.setHeader('content-type','text/html; charset=utf-8');res.end('<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/web/style.css"><link rel="stylesheet" href="/web/product-browser.css"><link rel="stylesheet" href="/web/copy-editor.css"><link rel="stylesheet" href="/web/copy-review.css"><link rel="stylesheet" href="/web/app-shell-v2.css"><main id="root"></main>');return;}if(!/^\/web\/[a-z-]+\.(js|css)$/.test(name)){res.writeHead(404).end();return;}res.setHeader('content-type',name.endsWith('.js')?'text/javascript; charset=utf-8':'text/css');res.end(await readFile(path.join(web,path.basename(name))));}catch{res.writeHead(404).end();}});
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));origin=`http://127.0.0.1:${server.address().port}`;
  browser=await chromium.launch({headless:true,executablePath:'C:/Program Files/Google/Chrome/Application/chrome.exe'});
});
after(async()=>{await browser?.close();await new Promise(resolve=>server?.close(resolve));});
async function mount(t,state,options={}){
  const page=await browser.newPage({viewport:{width:1440,height:1000}});t.after(()=>page.close());
  await page.route('**/*',route=>route.request().url().startsWith(origin)?route.continue():route.abort());
  const errors=[];page.on('pageerror',e=>errors.push(e.message));t.after(()=>assert.deepEqual(errors,[]));
  await page.goto(origin);
  await page.evaluate(async({state,options})=>{
    const {renderCopy}=await import('/web/copy-editor.js');
    window.fixture={state,calls:[],options};
    const copy=x=>structuredClone(x);
    const api=async(url,method='GET',body)=>{
      const f=window.fixture;if(method==='GET')return copy(f.state);
      f.calls.push({url,method,body:copy(body)});
      if(url.includes('/production'))return copy(f.options.productionResponse||{id:'production-fixture',stage:'voice_setup'});
      if(url.includes('/action')){
        if(f.options.actionError)throw Error(f.options.actionError);
        if(f.options.pauseAction)await new Promise(resolve=>f.resumeAction=resolve);
        f.state={...f.state,revision:f.state.revision+1,operation:{status:'completed',message:'局部更新已完成',mode:body.mode}};
      }else if(url.includes('/resolve')){
        f.state.lines.find(r=>r.id===body.line_id).issues.find(p=>p.id===body.issue_id).resolved=true;f.state.revision++;
      }else{
        if(f.options.saveError)throw Error(f.options.saveError);
        if(f.options.saveView)f.state=copy(f.options.saveView);
        else{for(const line of body.draft.lines){const old=f.state.lines.find(r=>r.id===line.id);if(line.zh!==old.zh||line.speaker_id!==old.speaker_id){old.translation_stale=true;old.translation_status='stale';}Object.assign(old,line);}f.state.title=body.draft.title;f.state.speakers=copy(body.draft.speakers);f.state.revision++;}
      }
      return copy(f.state);
    };
    await renderCopy({root:document.querySelector('#root'),api,esc:x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])),navigate:x=>window.destination=x,isCurrent:()=>true,setBeforeNavigate:()=>()=>{},openDialog:()=>{}},{product_id:'test-product',name:'浴室清洁剂'},'isolated-copy',{name:'原片',duration:20,language:'zh'});
  },{state,options});
  return page;
}
const calls=page=>page.evaluate(()=>window.fixture.calls);
const actionCalls=async page=>(await calls(page)).filter(c=>c.url.includes('/action'));
test('issue domains stay separate; pending translation and correction counts are mutually exclusive',()=>{
  const state=mixed();state.lines[0].issues=[problem(),{...problem('translation'),id:'second'}];state.translate_target_ids=['L2','L2','obsolete'];
  assert.deepEqual(copyReviewState(state),{meaning:1,stale:1,repair:1,targets:['L1','L2']});
  assert.equal(sourceIssues(state.lines[0]).length,1);assert.equal(translationIssues(state.lines[0]).length,1);
  assert.equal(copyLineStatus(state.lines[2]),'ready');assert.equal(copyLineStatus(state.lines[2],true),'stale');
  assert.equal(copyLineStatus(row('L4',{th:''})),'missing');
});
test('row badges use individual state and zero Chinese issues does not claim completion',async t=>{
  const page=await mount(t,mixed());
  assert.equal(await page.locator('[data-review-count="meaning"]').textContent(),'0');
  assert.equal(await page.locator('[data-review-count="stale"]').textContent(),'1');
  assert.equal(await page.locator('[data-review-count="repair"]').textContent(),'1');
  assert.equal(await page.locator('[data-th-status="L1"]').textContent(),'待更新');
  assert.equal(await page.locator('[data-th-status="L2"]').textContent(),'泰文待纠错');
  assert.equal(await page.locator('[data-th-status="L3"]').textContent(),'已生成并通过回译检查');
  assert.equal(await page.locator('#copy-classify').isDisabled(),true);
  assert.match(await page.locator('#copy-review-notice').textContent(),/中文含义确认不会/);
  assert.equal(await page.locator('#copy-translate').textContent(),'更新待译/待纠错句（2）');
  if(process.env.COPY_UI_SCREENSHOT)await page.screenshot({path:process.env.COPY_UI_SCREENSHOT,fullPage:true});
});
test('invalid source transcription is prominent and blocks classification without hiding saved columns',async t=>{
  const state=draft();state.source_diagnostic='口播识别结果仅含重复字符，疑似静音或背景音触发误识别。';state.can_classify=false;
  const page=await mount(t,state);
  assert.match(await page.locator('#copy-source-diagnostic').textContent(),/重复字符/);
  assert.equal(await page.locator('.copy-original').count(),3);
  assert.equal(await page.locator('.copy-thai').count(),3);
  assert.equal(await page.locator('[data-th-status="L1"]').textContent(),'历史结果 · 源音未通过');
  assert.match(await page.locator('#copy-message').textContent(),/历史结果，仅供对照/);
  assert.doesNotMatch(await page.locator('#copy-message').textContent(),/通过核对/);
  assert.equal(await page.locator('#copy-classify').isDisabled(),true);
});
test('translation problem stays in Thai column, has no Chinese apply/ack, and repairs only its line',async t=>{
  const state=mixed();state.lines[0].issues=[problem()];const page=await mount(t,state);
  const thai=page.locator('[data-copy-line="L2"] td').nth(2),chinese=page.locator('[data-copy-line="L2"] td').nth(1);
  assert.match(await thai.textContent(),/泰文遗漏含义/);assert.doesNotMatch(await thai.textContent(),/建议用词|纠错参考/);assert.match(await page.locator('[data-copy-line="L1"] td').nth(1).textContent(),/建议用词/);assert.doesNotMatch(await chinese.textContent(),/泰文遗漏含义/);
  assert.equal(await page.locator('[data-copy-line="L2"] [data-resolution]').count(),0);
  assert.equal(await page.locator('[data-copy-line="L1"] [data-resolution]').count(),3);
  await page.locator('[data-th-update="L2"]').click();await page.waitForFunction(()=>window.fixture.calls.some(c=>c.url.includes('/action')));
  assert.deepEqual((await actionCalls(page))[0].body,{revision:7,mode:'repair_translation',line_ids:['L2']});
  assert.deepEqual(await page.evaluate(()=>window.fixture.state.lines.map(r=>r.zh)),state.lines.map(r=>r.zh));
  assert.equal((await calls(page)).filter(c=>c.url.includes('/resolve')).length,0);
});
test('dirty single-line update saves first, then selects mode and revision from returned current view',async t=>{
  const state=draft(),saved=draft();saved.revision=11;saved.lines[1].zh='修改后的中文';saved.lines[1].translation_stale=true;saved.lines[1].translation_status='stale';
  const page=await mount(t,state,{saveView:saved});await page.locator('[data-zh="1"]').fill('修改后的中文');
  assert.equal(await page.locator('[data-th-status="L1"]').textContent(),'已生成并通过回译检查');
  assert.equal(await page.locator('[data-th-status="L2"]').textContent(),'待更新');
  assert.equal(await page.locator('[data-th-status="L3"]').textContent(),'已生成并通过回译检查');
  await page.locator('[data-th-update="L2"]').click();await page.waitForFunction(()=>window.fixture.calls.length===2);
  const sent=await calls(page);assert.ok(!sent[0].url.includes('/action'));assert.equal(sent[0].body.draft.lines[1].zh,'修改后的中文');
  assert.deepEqual(sent[1].body,{revision:11,mode:'translate',line_ids:['L2']});
});
test('batch recalculates exact target ids after save, excluding newly ready lines',async t=>{
  const state=mixed(),saved=draft();saved.revision=12;saved.lines[2].zh='最新中文';saved.lines[2].translation_stale=true;saved.lines[2].translation_status='stale';saved.translate_target_ids=['L3'];
  const page=await mount(t,state,{saveView:saved});await page.locator('[data-zh="2"]').fill('最新中文');await page.locator('#copy-translate').click();
  await page.waitForFunction(()=>window.fixture.calls.length===2);assert.deepEqual((await actionCalls(page))[0].body,{revision:12,mode:'translate',line_ids:['L3']});
});
test('batch with no remaining targets after save does not accidentally invoke all-lines action',async t=>{
  const saved=draft();saved.revision=12;const page=await mount(t,mixed(),{saveView:saved});await page.locator('#copy-title').fill('改标题');await page.locator('#copy-translate').click();
  await page.waitForFunction(()=>window.fixture.calls.length===1);assert.deepEqual(await actionCalls(page),[]);assert.equal(await page.locator('#copy-translate').isDisabled(),true);
});
test('a failed save stops translation and retains edited text plus safe diagnostic',async t=>{
  const page=await mount(t,draft(),{saveError:'当前版本已变化，请刷新后合并。'});await page.locator('[data-zh="0"]').fill('我修改的中文');await page.locator('[data-th-update="L1"]').click();
  await page.waitForFunction(()=>document.querySelector('#copy-message').textContent.includes('当前版本已变化'));
  assert.deepEqual(await actionCalls(page),[]);assert.equal(await page.locator('[data-zh="0"]').textContent(),'我修改的中文');assert.equal(await page.locator('[data-th-update="L1"]').isEnabled(),true);
});
test('safe operation diagnostic renders as text and action failure restores usable controls',async t=>{
  const state=mixed();state.operation={status:'failed',mode:'repair_translation',message:'网关失败 <img src=x onerror=alert(1)>',failed_stage:'translate'};
  const page=await mount(t,state,{actionError:'网关鉴权失败，请更新访问码。'});
  assert.match(await page.locator('#copy-operation-status').textContent(),/网关失败 <img/);assert.equal(await page.locator('#copy-operation-status img').count(),0);
  await page.locator('[data-th-update="L2"]').click();await page.waitForFunction(()=>document.querySelector('#copy-message').textContent.includes('网关鉴权失败'));
  assert.equal(await page.locator('#copy-message').textContent(),'网关鉴权失败，请更新访问码。');assert.equal(await page.locator('[data-th-update="L2"]').isEnabled(),true);
});
test('pending request freezes all per-line buttons and avoids duplicate submission',async t=>{
  const page=await mount(t,mixed(),{pauseAction:true});await page.locator('[data-th-update="L2"]').click();await page.waitForFunction(()=>typeof window.fixture.resumeAction==='function');
  assert.equal(await page.locator('[data-th-update="L1"]').isDisabled(),true);assert.equal(await page.locator('#copy-translate').isDisabled(),true);
  await page.evaluate(()=>document.querySelector('[data-th-update="L2"]').onclick());assert.equal((await actionCalls(page)).length,1);await page.evaluate(()=>window.fixture.resumeAction());
});
test('title edit, reverted Chinese edit, and speaker confirmation do not falsely stale all rows',async t=>{
  const page=await mount(t,draft());await page.locator('#copy-title').fill('新的标题');
  assert.equal(await page.locator('[data-review-count="stale"]').textContent(),'0');
  await page.locator('[data-zh="0"]').fill('临时改动');await page.locator('[data-zh="0"]').fill('中文L1');
  assert.equal(await page.locator('[data-review-count="stale"]').textContent(),'0');
  await page.locator('.copy-speakers summary').click();await page.locator('[data-speaker-id="s1"][data-speaker-field="uncertain"]').selectOption('true');
  assert.equal(await page.locator('[data-review-count="stale"]').textContent(),'0');assert.equal(await page.locator('#copy-translate').isDisabled(),true);
});
test('source acknowledgement remains supported while unrelated Thai repair stays pending',async t=>{
  const state=mixed();state.lines[0].issues=[problem()];const page=await mount(t,state);
  await page.locator('[data-copy-line="L1"] [data-resolution="acknowledge"]').click();await page.waitForFunction(()=>window.fixture.calls.length===1);
  assert.equal((await calls(page))[0].body.action,'acknowledge');assert.equal(await page.locator('[data-review-count="meaning"]').textContent(),'0');
  assert.equal(await page.locator('[data-th-status="L2"]').textContent(),'泰文待纠错');assert.equal(await page.locator('#copy-classify').isDisabled(),true);
});
test('original video, source text, exports, default backtranslation and classification entry remain available',async t=>{
  const page=await mount(t,draft());assert.equal(await page.locator('.copy-original').count(),3);assert.equal(await page.locator('.copy-backtranslation[open]').count(),3);
  assert.equal(await page.locator('#copy-export-format').count(),1);assert.equal(await page.locator('#copy-export-language').count(),1);
  await page.locator('#copy-preview').click();assert.equal(await page.locator('#copy-reference-slot').isVisible(),true);
  assert.match(await page.locator('#copy-reference-slot video').getAttribute('src'),/\/api\/browser\/intake\/isolated-copy\/media\?product_id=test-product/);
  assert.equal(await page.locator('#copy-classify').isEnabled(),true);await page.locator('#copy-classify').click();await page.waitForFunction(()=>window.fixture.calls.length===1);
  assert.deepEqual((await actionCalls(page))[0].body,{revision:7,mode:'classify'});
});

test('resuming a failed single-line repair keeps its original scope and mode',async t=>{
  const state=mixed();state.operation={status:'failed',mode:'repair_translation',line_ids:['L2'],requested_line_ids:['L2'],message:'临时网关中断'};
  const page=await mount(t,state);await page.locator('#copy-resume').click();await page.waitForFunction(()=>window.fixture.calls.length===1);
  assert.deepEqual((await actionCalls(page))[0].body,{revision:7,mode:'repair_translation',line_ids:['L2']});
});
test('resuming after dirty save never expands to unrelated pending rows when original target is ready',async t=>{
  const state=mixed();state.operation={status:'failed',mode:'repair_translation',line_ids:['L2'],message:'临时中断'};
  const saved=draft();saved.revision=10;saved.lines[0].translation_stale=true;saved.translate_target_ids=['L1'];
  const page=await mount(t,state,{saveView:saved});await page.locator('#copy-title').fill('新标题');await page.locator('#copy-resume').click();
  await page.waitForFunction(()=>document.querySelector('#copy-message').textContent.includes('无需再次更新'));
  assert.deepEqual(await actionCalls(page),[]);assert.equal((await calls(page)).length,1);
});

test('fresh translation waiting for audit is labelled pending verification, and only its audit scope is sent',async t=>{
  const state=draft([row('L1',{translation_needs_repair:true,translation_status:'needs_repair',translation_repair_state:{phase:'audit'}}),row('L2')]);
  state.translate_target_ids=['L1'];state.operation={status:'failed',mode:'translate',failed_stage:'audit',line_ids:['L1'],message:'model_not_found (404)'};
  const page=await mount(t,state);
  assert.equal(await page.locator('[data-th-status="L1"]').textContent(),'待回译检查');
  assert.equal(await page.locator('[data-th-update="L1"]').textContent(),'核对本句泰文');
  assert.match(await page.locator('.copy-counts').textContent(),/泰文待核对\/纠错/);
  assert.equal(await page.locator('[data-review-count="repair"]').textContent(),'1');
  assert.equal(await page.locator('#copy-classify').isDisabled(),true);
  await page.locator('[data-th-update="L1"]').click();await page.waitForFunction(()=>window.fixture.calls.length===1);
  assert.deepEqual((await actionCalls(page))[0].body,{revision:7,mode:'repair_translation',line_ids:['L1']});
  assert.equal(await page.evaluate(()=>window.fixture.state.lines[0].zh),'中文L1');
});
test('a stale sentence with an old audit phase still asks for translation, not fresh audit',async t=>{
  const state=draft([row('L1',{translation_stale:true,translation_needs_repair:true,translation_status:'stale',translation_repair_state:{phase:'audit'}})]);
  const page=await mount(t,state);
  assert.equal(await page.locator('[data-th-status="L1"]').textContent(),'待更新');
  assert.equal(await page.locator('[data-th-update="L1"]').textContent(),'更新本句泰文');
  assert.equal(await page.locator('[data-review-count="stale"]').textContent(),'1');
  assert.equal(await page.locator('[data-review-count="repair"]').textContent(),'0');
  await page.locator('[data-th-update="L1"]').click();await page.waitForFunction(()=>window.fixture.calls.length===1);
  assert.deepEqual((await actionCalls(page))[0].body,{revision:7,mode:'translate',line_ids:['L1']});
});
test('classified copy continues directly to voice production without opening generic framework editor',async t=>{
  const state=draft();state.stage='classified';state.classification={basis:'fixture',lines:[]};
  const page=await mount(t,state,{productionResponse:{id:'production-direct',stage:'voice_setup'}});
  assert.equal(await page.locator('#copy-production').textContent(),'继续：分角色口播与分镜 →');
  assert.equal(await page.locator('#copy-editor').count(),0);
  await page.locator('#copy-production').click();
  await page.waitForFunction(()=>window.destination==='products/source/test-product/production/production-direct');
  const sent=await calls(page);
  assert.equal(sent.length,1);
  assert.match(sent[0].url,/\/api\/browser\/intake\/isolated-copy\/production\?product_id=test-product$/);
  assert.equal(sent[0].method,'POST');
  assert.deepEqual(sent[0].body,{revision:7});
});
