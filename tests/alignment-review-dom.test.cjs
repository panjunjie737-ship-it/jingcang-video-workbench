const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const http=require('node:http');
const {createRequire}=require('node:module');
const req=createRequire(path.join(process.env.USERPROFILE,'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/package.json'));
const {chromium}=req('playwright');
const modulePath=path.join(__dirname,'../web/alignment-review.js');
assert.ok(fs.existsSync(modulePath),'review module has not been implemented');
const server=http.createServer((request,response)=>{
  response.setHeader('Content-Type',request.url==='/alignment-review.js'?'text/javascript':'text/html');
  response.end(request.url==='/alignment-review.js'?fs.readFileSync(modulePath):'<main id="review"></main>');
});
(async()=>{
  await new Promise(r=>server.listen(0,'127.0.0.1',r));
  const browser=await chromium.launch({headless:true,channel:'msedge'});
  try {
    const page=await browser.newPage();const errors=[];page.on('pageerror',e=>errors.push(e.message));
    await page.goto(`http://127.0.0.1:${server.address().port}`);
    await page.evaluate(async()=>{
      const {mountAlignmentReview}=await import('/alignment-review.js');
      window.calls=[];window.jumps=[];
      window.fixture={plan_id:'a'.repeat(64),document_digest:'b'.repeat(64),can_review:true,counts:{too_long:1,speed_review:1,ready:0,pending:0,confirmed:0},slots:[
        {id:'S008',category:'too_long',speaker:'角色',zh:'保留意思',th:'ความหมายเดิม',voice_speed:1.5,picture_speed:.8,gap_seconds:.6,candidate:{candidate_id:'c'.repeat(32),revision:1,zh:'保留意思',th:'ความหมาย',notes:'精简候选',status:'pending',blocking_issues:[],stale:false}},
        {id:'S009',category:'speed_review',speaker:'<img src=x onerror=alert(1)>',zh:'下一句',th:'ต่อไป',voice_speed:1.4,picture_speed:1,gap_seconds:0,candidate:null}]};
      window.native={status:'blocked',readiness:{can_export:false,blocking_reasons:['仍有未确认片段']},render_signature:'d'.repeat(64)};
      window.controller=await mountAlignmentReview({root:document.querySelector('#review'),base:'/browser/production/test',query:'?product_id=product',isCurrent:()=>true,onSelect:id=>window.jumps.push(id),
        api:async(url,method='GET',body)=>{
          if(method==='GET')return structuredClone(url.includes('/native-export')?window.native:window.fixture);
          window.calls.push({url,method,body:structuredClone(body)});
          if(window.fail)throw new Error('方案已变化，刷新后重试');
          if(url.endsWith('/native-export?product_id=product'))return {status:'ready',readiness:{can_export:true},render_signature:'d'.repeat(64),export_id:'e'.repeat(32),app_open_verified:false};
          const c=window.fixture.slots[0].candidate;
          if(url.includes('/decision')){c.status=body.decision==='accept'?'accepted':'rejected';c.revision++;}
          else Object.assign(c,body,{revision:c.revision+1,status:'pending'});
          return {candidate:structuredClone(c)};
        }});
    });
    assert.equal(await page.locator('[data-review-export]').isDisabled(),true);
    await page.locator('[data-review-jump="S008"]').click();
    assert.deepEqual(await page.evaluate(()=>window.jumps),['S008']);
    await page.locator('[data-review-slot="S008"]').click();
    await page.locator('[name="candidate-th"]').fill('ความหมายใหม่');
    assert.equal(await page.evaluate(()=>window.controller.isDirty()),true);
    assert.equal(await page.locator('[data-review-decision="accept"]').isDisabled(),true);
    await page.locator('[data-review-save]').click();
    await page.waitForFunction(()=>!window.controller.isDirty());
    const first=await page.evaluate(()=>window.calls[0]);
    assert.equal(first.body.plan_id,'a'.repeat(64));assert.equal(first.body.revision,1);
    assert.ok(!('actor' in first.body));
    await page.locator('[data-review-decision="accept"]').click();
    await page.waitForFunction(()=>window.calls.length===2);
    assert.equal((await page.evaluate(()=>window.calls[1])).body.revision,2);
    assert.match(await page.locator('#review').innerText(),/文字已认可.*待重配/);
    assert.ok((await page.evaluate(()=>window.calls)).every(c=>!c.url.includes('/alignment/apply')));
    await page.locator('[data-review-filter="speed_review"]').click();
    assert.equal(await page.locator('#review img').count(),0);
    await page.locator('[data-review-filter="too_long"]').click();
    await page.locator('[data-review-slot="S008"]').click();
    await page.locator('[name="candidate-th"]').fill('รอแก้ไข');
    await page.evaluate(()=>window.fail=true);
    await page.locator('[data-review-save]').click();
    await page.waitForFunction(()=>document.querySelector('[data-review-status]').textContent.includes('方案已变化'));
    assert.equal(await page.locator('[name="candidate-th"]').inputValue(),'รอแก้ไข');
    assert.equal(await page.evaluate(()=>window.controller.isDirty()),true);
    await page.evaluate(()=>window.controller.dispose());
    assert.deepEqual(errors,[]);
    console.log('PASS: review grouping, jump, safe text, candidate CAS, explicit text-only review, failure draft preservation, blocked native export');
  } finally {await browser.close();server.close();}
})().catch(e=>{console.error(e);server.close();process.exitCode=1;});
