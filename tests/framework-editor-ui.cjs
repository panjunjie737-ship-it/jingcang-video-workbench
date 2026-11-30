const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const {createRequire}=require('node:module');
const runtimeRequire=createRequire(path.join(process.env.USERPROFILE,'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/package.json'));
const {chromium}=runtimeRequire('playwright');
(async()=>{
  const info=JSON.parse(fs.readFileSync('editor-ui-port.json','utf8'));
  const browser=await chromium.launch({headless:true,executablePath:'C:/Program Files/Google/Chrome/Application/chrome.exe'});
  try{
    const page=await browser.newPage({viewport:{width:1440,height:1000}});page.setDefaultTimeout(18000);page.on('dialog',d=>d.accept());
    const errors=[],writes=[];page.on('pageerror',e=>errors.push(e.message));page.on('request',r=>{if(r.method()!=='GET'&&r.url().includes('/api/'))writes.push(new URL(r.url()).pathname);});
    await page.goto(`http://127.0.0.1:${info.port}/#products/source/recOtherProduct`);
    await page.getByRole('button',{name:'＋ 新增框架',exact:true}).click();
    await page.locator('[name="name"]').fill('浏览器新增的真实落盘测试框架');
    await page.locator('[name="source_note"]').fill('隔离数据，不写正式飞书');
    await page.locator('[name="0.role"]').selectOption('钩子');
    await page.locator('[name="0.material_description"]').fill('第一段产品正面特写');
    await page.locator('[name="0.script_zh"]').fill('第一段中文');
    await page.locator('#editor-add').click();
    await page.locator('[name="1.role"]').selectOption('功能演示／效果证明');
    await page.locator('[name="1.material_description"]').fill('第二段完整喷洒动作');
    await page.locator('[name="1.script_zh"]').fill('第二段中文');
    await page.screenshot({path:'editor-isolated-desktop.png',fullPage:true});
    // Unsaved inputs persist across a full reload, while clearly remaining unsaved.
    await page.reload();await page.locator('#editor-save').waitFor();
    assert.equal(await page.locator('[name="name"]').inputValue(),'浏览器新增的真实落盘测试框架');
    assert.equal(await page.locator('.editor-segment').count(),2);
    // A failed submission keeps all input; retry uses the same request identifier.
    await page.route('**/api/browser/editor',route=>route.fulfill({status:503,contentType:'application/json',body:JSON.stringify({detail:'隔离网络中断'})}),{times:1});
    await page.locator('#editor-save').click();await page.locator('#editor-retry').waitFor({state:'visible'});
    assert.equal(await page.locator('[name="1.script_zh"]').inputValue(),'第二段中文');
    await page.locator('#editor-retry').click();
    await page.getByRole('button',{name:'查看框架与分镜 →',exact:true}).click();
    await page.waitForFunction(()=>document.querySelectorAll('.requirement').length===2);
    await page.reload();await page.getByRole('button',{name:'编辑框架',exact:true}).click();
    await page.locator('#editor-save').waitFor();
    assert.equal(await page.locator('[name="1.script_zh"]').inputValue(),'第二段中文');
    await page.locator('[name="name"]').fill('编辑保存后的框架');
    await page.locator('[data-editor-move="1"][data-direction="-1"]').click();
    await page.locator('[data-editor-remove="1"]').click();
    assert.equal(await page.locator('.editor-segment').count(),1);
    await page.setViewportSize({width:390,height:844});
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
    await page.screenshot({path:'editor-isolated-mobile.png',fullPage:true});
    await page.locator('#editor-save').click();
    await page.getByRole('button',{name:'查看框架与分镜 →',exact:true}).click();
    await page.waitForFunction(()=>document.querySelectorAll('.requirement').length===1);
    assert.match(await page.locator('.requirement').innerText(),/第二段中文/);
    const records=JSON.parse(fs.readFileSync(path.join(info.source.root,'synthetic-feishu.json'),'utf8'));
    const created=records.tables.frameworks.records.filter(r=>r.fields['框架名称']==='编辑保存后的框架');assert.equal(created.length,1);
    assert.equal(created[0].fields['主产品'][0].id,'recOtherProduct');assert.equal(created[0].fields['审核状态'],'GPT草稿');
    assert.deepEqual(errors,[]);assert.ok(writes.length>=3&&writes.every(p=>p==='/api/browser/editor'));
    const result={passed:true,synthetic:true,persistent_source_file:true,create_then_edit:true,refresh_preserves_saved_content:true,unsaved_input_recovered:true,failed_submit_retry:true,one_record_no_duplicate:true,product_identity_preserved:true,pending_review:true,reorder_remove:true,mobile_no_overflow:true,page_errors:errors,api_write_paths:writes};
    fs.writeFileSync('editor-ui-result.json',JSON.stringify(result,null,2));console.log(JSON.stringify(result));
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
