const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),http=require('node:http');
const {createRequire}=require('node:module');
const req=createRequire(path.join(process.env.USERPROFILE,'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/package.json'));
const {chromium}=req('playwright');
const modulePath=path.resolve(__dirname,'../web/alignment-review.js');
const source=fs.readFileSync(fs.existsSync(modulePath)?modulePath:path.join(__dirname,'alignment-review.js'));
const server=http.createServer((request,response)=>{response.setHeader('Content-Type',request.url==='/module.js'?'text/javascript':'text/html');response.end(request.url==='/module.js'?source:'<main id="review"></main>');});
(async()=>{
 await new Promise(r=>server.listen(0,'127.0.0.1',r));const browser=await chromium.launch({headless:true,channel:'msedge'});
 try{
  const page=await browser.newPage();const errors=[];page.on('pageerror',e=>errors.push(e.message));
  await page.goto(`http://127.0.0.1:${server.address().port}`);
  await page.evaluate(async()=>{
   const {mountAlignmentReview}=await import('/module.js');window.calls=[];
   window.native={status:'ready',readiness:{can_export:true},render_signature:'a'.repeat(64),export_id:'a'.repeat(32)};
   window.local={status:'available',target_root:'F:\\CapCut Drafts',render_signature:'a'.repeat(64)};
   window.controller=await mountAlignmentReview({root:document.querySelector('#review'),base:'/browser/production/test',query:'?product_id=p',api:async(url,method='GET',body)=>{
    if(method==='GET')return structuredClone(url.includes('capcut-local')?window.local:url.includes('native-export')?window.native:{can_review:true,slots:[],counts:{}});
    window.calls.push({url,body});await new Promise(resolve=>window.finish=resolve);
    if(window.fail)throw Error('磁盘空间不足');
    return window.local={...window.local,status:'imported',draft_name:'镜仓-眼膜贴',draft_path:'F:\\CapCut Drafts\\镜仓-眼膜贴',already_imported:window.calls.length>1};
   }});
  });
  const button=page.locator('[data-capcut-import]');assert.equal(await button.isEnabled(),true);
  await button.click();assert.equal(await button.isDisabled(),true);
  assert.equal(await page.evaluate(()=>window.calls.length),1);
  assert.deepEqual(await page.evaluate(()=>window.calls[0].body),{expected_signature:'a'.repeat(64),expected_target:'F:\\CapCut Drafts'});
  await page.evaluate(()=>window.finish());await page.waitForFunction(()=>document.querySelector('[data-capcut-import]')&&!document.querySelector('[data-capcut-import]').disabled);
  assert.match(await page.locator('[data-native-export]').innerText(),/已导入：镜仓-眼膜贴/);
  await page.evaluate(()=>window.fail=true);await button.click();await page.evaluate(()=>window.finish());
  await page.waitForFunction(()=>document.querySelector('[data-review-status]').textContent.includes('磁盘空间不足'));
  assert.equal(await button.isEnabled(),true);assert.match(await page.locator('[data-native-export]').innerText(),/已导入：镜仓-眼膜贴/);
  assert.deepEqual(errors,[]);console.log('PASS: local target, signature binding, in-flight lock, import status, failure recovery');
 }finally{await browser.close();server.close();}
})().catch(e=>{console.error(e);server.close();process.exitCode=1;});
