const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const {createRequire}=require('node:module');
const req=createRequire(path.join(process.env.USERPROFILE,'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/package.json'));
const {chromium}=req('playwright');
(async()=>{
 const fixture=JSON.parse(fs.readFileSync('browser-ui-port.json','utf8'));
 const browser=await chromium.launch({headless:true,executablePath:'C:/Program Files/Google/Chrome/Application/chrome.exe'});
 try{
  const page=await browser.newPage({viewport:{width:1440,height:1000}});const errors=[],writes=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/api/**',r=>{if(r.request().method()!=='GET'){writes.push(r.request().url());return r.abort()}return r.continue()});
  const route='products/source/recProduct/materials?production=test-production&slot=S008&q=fixture';
  await page.goto(`http://127.0.0.1:${fixture.port}/#${route}`);
  const first=page.locator('[data-hover-src]').first();await first.waitFor();await first.hover();
  await page.waitForFunction(()=>document.querySelector('.material-hover-video')?.currentTime>0);
  assert.equal(await page.locator('.material-hover-video').evaluate(v=>v.muted),true);
  await page.getByRole('heading',{name:'同产品素材预览',exact:true}).hover();
  assert.equal(await page.locator('.material-hover-video').count(),0);
  await page.getByRole('button',{name:'导入本产品素材',exact:true}).click();
  assert.equal(await page.locator('#product-select').inputValue(),fixture.material);
  assert.equal(await page.locator('[name=recursive]').isChecked(),true);
  await page.getByRole('button',{name:'← 返回产品素材与框架',exact:true}).click();
  await first.waitFor();assert.ok(page.url().endsWith('#'+route));
  await page.getByRole('button',{name:'审核本产品素材',exact:true}).click();
  await page.locator('[data-select]').first().waitFor();
  assert.equal(await page.locator('#product-select').inputValue(),fixture.material);
  await page.getByRole('button',{name:'← 返回产品素材与框架',exact:true}).click();
  await first.waitFor();assert.ok(page.url().endsWith('#'+route));
  await page.screenshot({path:'product-material-flow.png',fullPage:true});
  assert.deepEqual(errors,[]);assert.deepEqual(writes,[]);
  console.log('PASS: real hover video, product-scoped import/review, recursive default, return context, no approval writes');
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
