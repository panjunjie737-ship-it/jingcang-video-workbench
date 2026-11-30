const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const {createRequire}=require('node:module');
const {chromium}=createRequire(path.join(process.env.USERPROFILE,'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/package.json'))('playwright');
(async()=>{
 const f=JSON.parse(fs.readFileSync('browser-ui-port.json'));const base=`http://127.0.0.1:${f.port}`;
 const browser=await chromium.launch({headless:true,executablePath:'C:/Program Files/Google/Chrome/Application/chrome.exe'});
 try{
 const p=await browser.newPage({viewport:{width:1440,height:1000}});const errors=[],writes=[];
 p.on('pageerror',e=>errors.push(e.message));p.on('request',r=>{if(r.method()==='POST')writes.push(r.postDataJSON())});
 await p.goto(base+'/#products/source/recProduct/materials?audit=1');
 const host=p.locator('#product-material-evaluation');await host.locator('.poster').first().waitFor();
 assert.equal(await host.locator('.poster').count(),100,'100 clips per page');
 const card=host.locator('[data-sample]').first(),id=await card.getAttribute('data-sample');
 await card.locator('.poster').hover();await p.waitForFunction(()=>document.querySelector('.material-hover-video')?.currentTime>0);
 assert.equal(writes.length,0);
 const category=await card.locator('[name=category]').inputValue();assert.ok(category);
 await card.locator('[data-decision]').selectOption('usable');await card.locator('[role=status]').filter({hasText:'已保存'}).waitFor();
 assert.equal(writes[0].category,category);assert.equal(writes[0].sample_id,id);
 assert.equal(await card.locator('[data-decision]').inputValue(),'usable');
 await host.locator('[data-evaluation-next]').click();assert.equal(await host.locator('.poster').count(),100);
 await host.locator('[data-evaluation-prev]').click();assert.equal(await card.locator('[data-decision]').inputValue(),'usable');
 // Failed save must not look successful; recover from a stale revision by reloading, not overwriting.
 await p.route('**/evaluation/review',r=>r.fulfill({status:409,contentType:'application/json',body:JSON.stringify({detail:'审核已更新，请刷新后继续'})}));
 await card.locator('[data-decision]').selectOption('unusable');await card.locator('[role=status]').filter({hasText:'未保存'}).waitFor();
 assert.equal(await card.locator('[data-decision]').inputValue(),'usable');await p.unroute('**/evaluation/review');
 await p.getByRole('button',{name:'审核本产品素材',exact:true}).click();
 await p.getByRole('button',{name:/抽样审核.*200/}).click();
 const unified=p.locator('#product-material-evaluation');await unified.locator('[data-decision]').first().waitFor();
 assert.equal(await unified.locator('[data-decision]').first().inputValue(),'usable','shared persisted review across both entrances');
 const assets=await (await p.request.get(base+`/api/assets?product_id=${f.material}&status=approved&limit=100`)).json();assert.equal(assets.total,0);
 await p.setViewportSize({width:621,height:933});assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
 await p.screenshot({path:'review-compact-mobile.png'});await p.setViewportSize({width:1600,height:1000});await p.screenshot({path:'review-compact-desktop.png'});
 assert.deepEqual(errors,[]);console.log('PASS: 100/page, hover without writes, category inherited, dropdown persisted, failure reverted, shared review entry, no production approval, mobile layout');
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
