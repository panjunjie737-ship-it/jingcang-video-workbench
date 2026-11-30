const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const {createRequire}=require('node:module');
const req=createRequire(path.join(process.env.USERPROFILE,'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/package.json'));
const {chromium}=req('playwright');
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:'C:/Program Files/Google/Chrome/Application/chrome.exe'});
 try{
  const page=await browser.newPage();let writes=0;
  await page.route('http://test.local/**',async r=>{
   if(r.request().method()!=='GET')writes++;
   const url=new URL(r.request().url());
   if(url.pathname==='/hover-preview.js')return r.fulfill({contentType:'text/javascript',body:fs.existsSync('web/hover-preview.js')?fs.readFileSync('web/hover-preview.js','utf8'):'export function installHoverPreview() {}'});
   return r.fulfill({contentType:'text/html',body:`<button id="a" data-hover-src="/api/media/a">A</button><button id="b" data-hover-src="/api/media/b">B</button><div id="outside">outside</div><script type="module">import {installHoverPreview} from '/hover-preview.js';HTMLMediaElement.prototype.play=function(){this.dataset.played='yes';return Promise.resolve()};HTMLMediaElement.prototype.pause=function(){this.dataset.stopped='yes'};window.cleanup=installHoverPreview(document);window.ready=true;</script>`});
  });
  await page.goto('http://test.local/');await page.waitForFunction(()=>window.ready);
  await page.locator('#a').hover();await page.waitForTimeout(80);
  assert.equal(await page.locator('video').count(),0,'short pass must not start');
  await page.waitForTimeout(180);
  assert.equal(await page.locator('#a video').count(),1,'hover should start preview');
  assert.equal(await page.locator('#a video').evaluate(v=>v.muted&&v.playsInline),true);
  await page.locator('#b').hover();await page.waitForTimeout(230);
  assert.equal(await page.locator('video').count(),1);assert.equal(await page.locator('#b video').count(),1);
  await page.locator('#outside').hover();assert.equal(await page.locator('video').count(),0);
  await page.locator('#a').focus();await page.waitForTimeout(230);assert.equal(await page.locator('#a video').count(),1);
  await page.locator('#a').click();assert.equal(await page.locator('video').count(),0,'click yields to pinned preview');
  await page.locator('#outside').hover();await page.locator('#b').hover();
  await page.evaluate(()=>document.querySelector('#b').remove());await page.waitForTimeout(230);
  assert.equal(await page.locator('video').count(),0,'removed cards must not start');
  await page.locator('#a').hover();await page.waitForTimeout(230);
  await page.evaluate(()=>location.hash='next');await page.waitForTimeout(30);assert.equal(await page.locator('video').count(),0);
  await page.evaluate(()=>window.cleanup());assert.equal(writes,0,'hover must not review or save');
  console.log('PASS: hover delay, single playback, mute, leave, keyboard, click, detached card, navigation, no writes');
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
