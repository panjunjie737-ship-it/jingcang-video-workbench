const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const {createRequire}=require('node:module');
const {chromium}=createRequire(path.join(process.env.USERPROFILE,'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/package.json'))('playwright');
(async()=>{
 const f=JSON.parse(fs.readFileSync('browser-ui-port.json'));const base=`http://127.0.0.1:${f.port}`;
 const browser=await chromium.launch({headless:true,executablePath:'C:/Program Files/Google/Chrome/Application/chrome.exe'});
 try{
  const p=await browser.newPage({viewport:{width:1440,height:1000}}),errors=[];p.on('pageerror',e=>errors.push(e.message));
  let writes=0,started=false,stale=false;
  p.on('request',r=>{if(r.method()==='POST'&&r.url().endsWith('/evaluation/review'))writes++;});
  const entry={state:'checked',predicted_category:'隔离视觉分类',frames:[],cut_suspects:[{time:.6}],risks:['产品外观缺少可区分证据'],reference_review:{decision:'uncertain',references:[]}};
  const report={stale:false,run_id:'a'.repeat(32),checked:200,failed:0,labeled_source_groups:3,metrics:{labeled:3,decided:2,abstained:1,accuracy:.5,coverage:2/3,precision:0,precision_lower_95:0,false_pass:1,false_reject:0},category_agreement:{correct:1,count:2,baseline_correct:1},limitations:['隔离模拟报告，非真实准确率'],samples:{s0:entry}};
  await p.route('**/evaluation/visual',async route=>{
    if(route.request().method()==='POST'){started=true;return route.fulfill({json:{status:'running',done:0,total:200,message:'测试核验正在运行'}});}
    return route.fulfill({json:started?{status:'ready',message:'核验完成',report:{...report,stale}}:{status:'not_started'}});
  });
  await p.goto(base+'/#products/source/recProduct/materials?audit=1');const host=p.locator('#product-material-evaluation');
  const originalDecision=await host.locator('[data-sample="s0"] [data-decision]').inputValue();
  await host.locator('[data-visual-start]').click();await host.locator('[data-visual-panel]').getByText(/已检查 200 条/).waitFor({timeout:20000});
  assert.equal(writes,0);assert.equal(await host.locator('[data-sample]').count(),100);
  await host.locator('[data-visual-panel] summary').click();assert.match(await host.locator('[data-visual-panel]').innerText(),/误建议通过 1 条/);
  await host.locator('[data-sample="s0"] [data-visual-evidence] summary').click();assert.match(await host.locator('[data-sample="s0"] [data-visual-evidence]').innerText(),/隔离视觉分类/);
  assert.equal(await host.locator('[data-sample="s0"] [data-decision]').inputValue(),originalDecision);
  stale=true;await host.locator('[data-visual-refresh]').click();await host.locator('[data-visual-panel]').getByText(/旧报告仅供参考/).waitFor();
  await p.setViewportSize({width:390,height:844});await host.locator('[data-visual-panel]').scrollIntoViewIfNeeded();await p.screenshot({path:'material-visual-mobile.png'});
  assert.deepEqual(errors,[]);console.log('PASS: visual job progress, evidence, stale warning, false-pass statistics, 100 cards, no review writes or JS errors');
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exit(1)});
