const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),http=require('node:http');
const {createRequire}=require('node:module');
const req=createRequire(path.join(process.env.USERPROFILE,'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/package.json'));
const {chromium}=req('playwright');
const source=fs.readFileSync(path.resolve(__dirname,'../web/alignment-review.js'));
const server=http.createServer((request,response)=>{response.setHeader('Content-Type',request.url==='/module.js'?'text/javascript':'text/html');response.end(request.url==='/module.js'?source:'<main id="review"></main>');});
(async()=>{
 await new Promise(r=>server.listen(0,'127.0.0.1',r));const browser=await chromium.launch({headless:true,channel:'msedge'});
 try{
  const page=await browser.newPage();const errors=[];page.on('pageerror',e=>errors.push(e.message));
  await page.goto(`http://127.0.0.1:${server.address().port}`);
  await page.evaluate(async()=>{
   const {mountAlignmentReview}=await import('/module.js');window.calls=[];
   window.native={status:'ready',readiness:{can_export:true},render_signature:'a'.repeat(64),export_id:'b'.repeat(32),app_open_verified:false,application_acceptance:{status:'pending',events:[]}};
   const local={status:'available',target_root:'F:\\CapCut Drafts'};
   await mountAlignmentReview({root:document.querySelector('#review'),base:'/browser/production/test',query:'?product_id=p',isCurrent:()=>true,onSelect:()=>{},api:async(url,method='GET',body)=>{
    if(method==='GET')return structuredClone(url.includes('capcut-local')?local:url.includes('native-export')?window.native:{can_review:true,slots:[],counts:{}});
    if(url.includes('application-acceptance')){
      window.calls.push({url,body:structuredClone(body)});
      window.native={...window.native,application_acceptance:{status:body.action,events:[]},app_open_verified:body.action==='accepted'};
      return structuredClone(window.native);
    }
    throw Error('unexpected mutation');
   }});
  });
  const expected=[['opened','我已在 CapCut 打开'],['saved','我已保存工程'],['reopened','我已关闭并重新打开'],['accepted','确认工程验收通过']];
  for(const [action,label] of expected){
    const button=page.locator(`[data-acceptance-action="${action}"]`);
    assert.equal(await button.innerText(),label);await button.click();
    await page.waitForFunction(value=>window.calls.some(call=>call.body.action===value),action);
  }
  const calls=await page.evaluate(()=>window.calls);
  assert.deepEqual(calls.map(call=>call.body.action),expected.map(row=>row[0]));
  assert.ok(calls.every(call=>call.body.expected_signature==='a'.repeat(64)));
  assert.match(await page.locator('[data-native-export]').innerText(),/CapCut 应用内验收已完成/);
  assert.equal(await page.locator('[data-acceptance-action]').count(),0);
  assert.deepEqual(errors,[]);console.log('PASS: ordered CapCut open, save, reopen and final acceptance evidence');
 }finally{await browser.close();server.close();}
})().catch(e=>{console.error(e);server.close();process.exitCode=1;});
