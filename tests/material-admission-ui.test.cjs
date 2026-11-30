const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const {createRequire}=require('node:module');
const {chromium}=createRequire(path.join(process.env.USERPROFILE,'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/package.json'))('playwright');
(async()=>{
 const f=JSON.parse(fs.readFileSync('browser-ui-port.json'));const base=`http://127.0.0.1:${f.port}`;
 const browser=await chromium.launch({headless:true,executablePath:'C:/Program Files/Google/Chrome/Application/chrome.exe'});
 try{
 const p=await browser.newPage({viewport:{width:1440,height:1000}});const errors=[];p.on('pageerror',e=>errors.push(e.message));p.on('dialog',d=>d.accept());p.on('response',async r=>{if(r.url().endsWith('/assets/archive'))console.log('archive',r.status(),await r.text());});
 await p.goto(base+'/#products/source/recProduct/materials?audit=1');
 const host=p.locator('#product-material-evaluation');await host.locator('[data-select-sample="s1"]').check();await host.locator('[data-select-sample="s2"]').check();
 await host.locator('[data-batch-action="approve"]').click();await host.locator('[data-operation-message]').filter({hasText:'已处理 2 条'}).waitFor();
 assert.equal(await host.locator('[data-sample="s1"] [data-decision]').inputValue(),'usable');
 await host.locator('[data-select-sample="s2"]').check();await host.locator('[data-batch-action="delete"]').click();await host.locator('[data-sample="s2"]').waitFor({state:'detached'});
 await host.locator('[data-review-filter]').selectOption('trash');await host.locator('[data-select-sample="s2"]').check();await host.locator('[data-batch-action="restore"]').click();await host.locator('[data-sample="s2"]').waitFor({state:'detached'});
 await host.locator('[data-review-filter]').selectOption('');await host.locator('[data-calibrate]').click();await host.locator('[data-operation-message]').filter({hasText:'校准报告已更新'}).waitFor();
 await host.locator('[data-admit]').click();await host.locator('[data-operation-message]').filter({hasText:/已入库 [23] 条/}).waitFor({timeout:60000});
 const admitted=await(await p.request.get(base+`/api/assets?product_id=${f.material}&status=approved&limit=100`)).json();assert.ok(admitted.total>=2);
 await host.locator('[data-admit]').click();await host.locator('[data-operation-message]').filter({hasText:'没有尚未入库'}).waitFor();
 await host.locator('[data-review-filter]').selectOption('usable');await host.locator('[data-select-filter]').click();assert.equal(await host.locator('[data-selection-count]').innerText(),'已选 0 条','admitted evidence cannot be selected for duplicate batch changes');
 await host.locator('[data-formal]').click();await p.locator('[data-status="approved"]').click();await p.locator('[data-card]').first().waitFor();
 await p.locator('[data-select]').first().check();await p.locator('[data-archive="delete"]').click();await p.getByText('已移入回收站 1 条',{exact:true}).waitFor();
 await Promise.all([p.waitForResponse(r=>r.url().includes('status=trash')&&r.status()===200),p.locator('[data-status="trash"]').click()]);await p.locator('[data-archive="delete"]').waitFor({state:'hidden'});await p.locator('[data-select]').first().check();await p.locator('[data-archive="restore"]').click();
 await p.locator('[data-card]').waitFor({state:'detached'});
 assert.deepEqual(errors,[]);await p.screenshot({path:'material-admission-ui.png',fullPage:false});
 console.log('PASS: batch approve/archive/restore, calibration, decoded real-file admission, idempotency, formal navigation/archive/restore; no browser errors');
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exit(1)});
