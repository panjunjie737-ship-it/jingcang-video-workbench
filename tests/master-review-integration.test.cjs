const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const os=require('node:os');
const http=require('node:http');
const {execFileSync}=require('node:child_process');
const {createRequire}=require('node:module');
const runtimeRequire=createRequire(path.join(process.env.USERPROFILE,'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/package.json'));
const {chromium}=runtimeRequire('playwright');
const media=fs.mkdtempSync(path.join(os.tmpdir(),'master-review-integration-'));
const ffmpeg=process.env.FFMPEG||'F:/视频素材/素材库引擎/tools/ffmpeg/bin/ffmpeg.exe';
execFileSync(ffmpeg,['-hide_banner','-loglevel','error','-f','lavfi','-i','color=c=blue:s=160x240:r=30:d=2','-an','-c:v','libx264','-pix_fmt','yuv420p','-movflags','+faststart',path.join(media,'reference.mp4')]);
execFileSync(ffmpeg,['-hide_banner','-loglevel','error','-f','lavfi','-i','sine=frequency=440:sample_rate=32000:duration=2.2','-c:a','pcm_s16le',path.join(media,'voice.wav')]);
const hex=value=>value.toString(16).padStart(64,'0');
function fixture(){
  const slot={id:'S001',start:0,end:2.2,duration:2.2,speaker:'测试角色',zh:'GLIT 优惠50元',th:'GLIT ส่วนลด 50 บาท',reference_start:0,reference_end:2,covered_duration:2,mode:'review',note:''};
  const row={...slot,source_start:0,source_end:2,source_duration:2,voice_speed:1.5,picture_speed:1,preview_duration:2.2,removed_seconds:0,speech_start:0,speech_end:2.2,speech_source_start:0,gap_seconds:.2,speech_overrun_seconds:.2,status:'red',requires_audition:true,review_status:'pending',auditioned:false};
  const plan={version:'anchored-master-alignment-v2',plan_id:hex(1),source_signature:hex(2),document_digest:hex(3),status:'blocked',preview_url:'/api/voice.wav',slots:[row],summary:{total:1,green:0,yellow:0,red:1,removed_seconds:0,after_duration:2.2}};
  const master={audio_signature:hex(2),document_digest:hex(3),audio:{ready:true,duration:2.2,url:'/api/voice.wav',waveform:[.2,.4]},reference:{available:true,duration:2,url:'/api/reference.mp4'},policy:{saved:false,revision:0},picture_plan:{signature:'test-picture',stale:false},slots:[slot],alignment:{applied:false,plan,history:{can_undo:true,can_redo:false}}};
  const review={plan_id:hex(1),document_digest:hex(3),can_review:true,counts:{too_long:1,speed_review:0,ready:0,pending:0,confirmed:0},slots:[{...row,category:'too_long',candidate:null}]};
  return {master,review};
}
const server=http.createServer((request,response)=>{
  const name=new URL(request.url,'http://127.0.0.1').pathname;let file;
  if(['/master-workspace.js','/workflow-context.js','/alignment-review.js'].includes(name))file=path.join(__dirname,'../web',path.basename(name));
  else if(['/api/reference.mp4','/api/voice.wav'].includes(name))file=path.join(media,path.basename(name));
  else if(name==='/static/master-workspace.css'){response.writeHead(200,{'Content-Type':'text/css'});return response.end('');}
  else if(name==='/'){response.writeHead(200,{'Content-Type':'text/html'});return response.end('<!doctype html><html><body><a id="outside" href="#outside">外部导航</a><main id="main"></main></body></html>');}
  else {response.writeHead(404);return response.end('Unknown local fixture route');}
  const data=fs.readFileSync(file),type=file.endsWith('.js')?'text/javascript':file.endsWith('.mp4')?'video/mp4':'audio/wav';
  const range=request.headers.range?.match(/bytes=(\d+)-(\d*)/);
  if(range){const start=Number(range[1]),end=Math.min(data.length-1,range[2]?Number(range[2]):data.length-1);response.writeHead(206,{'Content-Type':type,'Content-Range':`bytes ${start}-${end}/${data.length}`,'Content-Length':end-start+1,'Accept-Ranges':'bytes'});return response.end(data.subarray(start,end+1));}
  response.writeHead(200,{'Content-Type':type,'Content-Length':data.length,'Accept-Ranges':'bytes'});response.end(data);
});
async function mount(browser,options={}){
  const page=await browser.newPage();page.setDefaultTimeout(7000);const errors=[];page.on('pageerror',error=>errors.push(error.message));
  await page.goto(`http://127.0.0.1:${server.address().port}/`);
  await page.evaluate(async({data,options})=>{
    const {renderMaster}=await import('/master-workspace.js');
    if(options.missingReference)data.master.reference.available=false;
    window.fixture=data;window.calls=[];window.active=true;window.externalClicks=0;window.failReviews=options.failReviews||0;window.holdReview=false;
    document.querySelector('#outside').addEventListener('click',()=>window.externalClicks++);
    const api=async(url,method='GET',body)=>{
      const endpoint=url.split('?')[0];window.calls.push({endpoint,method,body:body&&structuredClone(body)});
      if(method!=='GET'&&!endpoint.includes('/review/')&&window.holdMutation){
        await new Promise(resolve=>window.releaseMutation=resolve);
        if(window.failMutation)throw new Error('合成主操作失败');
      }
      if(method==='GET'&&endpoint.endsWith('/master'))return structuredClone(data.master);
      if(method==='GET'&&endpoint.endsWith('/finishing'))return {saved:false};
      if(method==='GET'&&endpoint==='/browser/intake')return {items:[{id:'synthetic-reference',status:'ready',duration:2}]};
      if(method==='PUT'&&endpoint.endsWith('/reference')){data.master.reference.available=true;return structuredClone(data.master);}
      if(method==='GET'&&endpoint.endsWith('/master/review')){
        if(window.holdReview)await new Promise(resolve=>window.releaseReview=resolve);
        if(window.failReviews>0){window.failReviews--;throw new Error('合成连接故障');}
        return structuredClone(data.review);
      }
      if(method==='GET'&&endpoint.endsWith('/native-export'))return {status:'blocked',readiness:{can_export:false,blocking_reasons:['本母版仍有红段，尚未确认采用']},render_signature:null};
      if(method==='GET'&&endpoint.endsWith('/audio/S001'))return {source_signature:data.master.audio_signature,source_duration:2.2,source_url:'/api/voice.wav',candidates:[],waveform:[.2]};
      if(method==='GET'&&endpoint.endsWith('/audio/S001/edits'))return {items:[]};
      if(method==='POST'&&endpoint.endsWith('/audio/S001/preview'))return {preview_id:'9'.repeat(64),duration:2,preview_url:'/api/voice.wav',edit_map:[]};
      if(method==='POST'&&endpoint.endsWith('/audio/S001/impact'))return {impact_signature:'8'.repeat(64),before_duration:2.2,after_duration:2,message:'仅本地模拟'};
      if(method==='POST'&&endpoint.endsWith('/review/candidates/S001')){
        if(body.plan_id!==data.review.plan_id)throw new Error('方案已变化');
        const candidate={...body,candidate_id:'c'.repeat(32),revision:body.revision+1,status:'pending',blocking_issues:[],stale:false};data.review.slots[0].candidate=candidate;return {candidate};
      }
      // Unsafe actions are recorded, so a missing UI guard fails an assertion.
      if(method==='PUT'&&endpoint.endsWith('/master'))return structuredClone(data.master);
      if(method==='POST'&&endpoint.endsWith('/audio/S001/apply'))return {applied:true};
      if(method==='POST'&&endpoint.endsWith('/alignment/plan'))return {plan:data.master.alignment.plan};
      throw new Error('Unexpected mock API '+method+' '+endpoint);
    };
    const ctx={root:document.querySelector('#main'),api,esc:value=>String(value??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('"','&quot;'),navigate:route=>{window.navigated=route;},isCurrent:()=>window.active};
    if(options.modernShell)ctx.setBeforeNavigate=guard=>{window.navigationGuard=guard;return ()=>{window.navigationGuard=null;};};
    await renderMaster(ctx,{product_id:'review-test-product'},'review-test-production');
  },{data:fixture(),options});
  return {page,errors};
}
async function open(page){await page.locator('#master-review-panel > summary').click();await page.locator('[data-review-slot="S001"]').waitFor();}
async function dirtyCandidate(page){await page.locator('[data-review-slot="S001"]').click();await page.locator('[name="candidate-th"]').fill('GLIT ส่วนลด 50 บาท ฉบับร่าง');}
const writes=page=>page.evaluate(()=>window.calls.filter(call=>call.method!=='GET'));
(async()=>{
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  const browser=await chromium.launch({headless:true,executablePath:process.env.CHROME||'C:/Program Files/Google/Chrome/Application/chrome.exe'});
  const failures=[];
  async function check(name,test,options){const {page,errors}=await mount(browser,options);try{await test(page);assert.deepEqual(errors,[]);console.log('PASS: '+name);}catch(error){failures.push(name);console.error('FAIL: '+name+'\n'+error.stack);}finally{await page.close();}}
  try{
    await check('review and export load lazily; a blocked export has no action or download',async page=>{
      assert.equal(await page.locator('#master-review-panel').evaluate(el=>el.open),false);
      assert.equal(await page.evaluate(()=>window.calls.filter(call=>/\/master\/(review|native-export)$/.test(call.endpoint)).length),0);
      await open(page);
      assert.equal(await page.evaluate(()=>window.calls.filter(call=>/\/master\/(review|native-export)$/.test(call.endpoint)).length),2);
      assert.equal(await page.locator('[data-review-export]').isDisabled(),true);assert.equal(await page.locator('[data-native-export] a').count(),0);assert.deepEqual(await writes(page),[]);
    });
    await check('dirty candidate protects picture save, audio adoption, alignment changes and legacy navigation',async page=>{
      await page.getByText('气口逐处微调与原音频历史',{exact:true}).click();await page.locator('[data-edit-action="analyze"]').click();await page.locator('[data-edit-action="preview"]').click();await page.locator('[data-edit-action="impact"]').click();await page.locator('[data-edit-action="apply"]').waitFor();
      await open(page);await dirtyCandidate(page);const before=await writes(page);
      await page.locator('#master-save').click();assert.match(await page.locator('#master-message').innerText(),/精简候选/);
      await page.locator('[data-edit-action="apply"]').click();assert.match(await page.locator('.master-audio-edit').innerText(),/精简候选/);
      await page.locator('[data-alignment-action="slot"]').click();
      await page.locator('#outside').click();
      assert.equal(await page.evaluate(()=>window.externalClicks),0);assert.equal(new URL(page.url()).hash,'');
      assert.equal(await page.locator('[name="candidate-th"]').inputValue(),'GLIT ส่วนลด 50 บาท ฉบับร่าง');assert.deepEqual(await writes(page),before);
      await page.locator('[data-review-reset]').click();await page.locator('#outside').click();assert.equal(await page.evaluate(()=>window.externalClicks),1);
    });
    await check('modern shell navigation guard blocks only until the candidate is saved or reset',async page=>{
      await open(page);await dirtyCandidate(page);assert.equal(await page.evaluate(()=>window.navigationGuard()),false);
      await page.locator('[data-review-reset]').click();assert.equal(await page.evaluate(()=>window.navigationGuard()),true);assert.deepEqual(await writes(page),[]);
    },{modernShell:true});
    await check('failed initial load retries after close and reopen',async page=>{
      await page.locator('#master-review-panel > summary').click();await page.locator('#master-review-content [role="alert"]').waitFor();assert.match(await page.locator('#master-review-content').innerText(),/合成连接故障/);
      await page.locator('#master-review-panel > summary').click();await page.locator('#master-review-panel > summary').click();await page.locator('[data-review-slot="S001"]').waitFor();
      assert.equal(await page.evaluate(()=>window.calls.filter(call=>call.endpoint.endsWith('/master/review')).length),2);assert.deepEqual(await writes(page),[]);
    },{failReviews:1});
    await check('reload preserves dirty text and explicit save uses the refreshed plan version',async page=>{
      await open(page);await dirtyCandidate(page);await page.evaluate(()=>{window.fixture.review.plan_id='f'.repeat(64);});
      await page.locator('[data-review-refresh]').click();await page.waitForFunction(()=>document.querySelector('[data-review-status]').textContent.includes('已读取当前方案'));
      assert.equal(await page.locator('[name="candidate-th"]').inputValue(),'GLIT ส่วนลด 50 บาท ฉบับร่าง');assert.equal(await page.locator('[data-review-decision="accept"]').isDisabled(),true);
      await page.locator('[data-review-save]').click();await page.waitForFunction(()=>document.querySelector('[data-review-status]').textContent.includes('候选已保存'));
      const requests=await writes(page);assert.equal(requests.length,1);assert.equal(requests[0].body.plan_id,'f'.repeat(64));assert.equal(requests[0].body.th,'GLIT ส่วนลด 50 บาท ฉบับร่าง');
    });
    await check('late review response cannot replace a different page after disposal',async page=>{
      await page.evaluate(()=>window.holdReview=true);await page.locator('#master-review-panel > summary').click();await page.waitForFunction(()=>typeof window.releaseReview==='function');
      await page.evaluate(()=>{window.active=false;document.querySelector('#main').innerHTML='<p data-other-page>其他页面</p>';});
      await page.evaluate(()=>window.releaseReview());await page.waitForTimeout(100);
      assert.equal(await page.locator('[data-other-page]').innerText(),'其他页面');assert.equal(await page.locator('[data-review-slot]').count(),0);assert.deepEqual(await writes(page),[]);
    });
    await check('master save locks review editing and releases the lock after failure',async page=>{
      await open(page);await page.locator('[data-review-slot="S001"]').click();
      await page.evaluate(()=>{window.holdMutation=true;window.failMutation=true;});
      await page.locator('#master-save').click();await page.waitForFunction(()=>typeof window.releaseMutation==='function');
      for(const selector of ['textarea','[data-review-save]','[data-review-reset]','[data-review-filter]','[data-review-slot]','[data-review-jump]','[data-review-refresh]'])assert.equal(await page.locator(selector).first().isDisabled(),true,selector+' should be locked');
      await page.evaluate(()=>window.releaseMutation());await page.waitForFunction(()=>document.querySelector('#master-message').textContent.includes('合成主操作失败'));
      assert.equal(await page.locator('[name="candidate-th"]').isDisabled(),false);
      await page.locator('[name="candidate-th"]').fill('GLIT ส่วนลด 50 บาท หลังล้มเหลว');
      assert.equal(await page.locator('[name="candidate-th"]').inputValue(),'GLIT ส่วนลด 50 บาท หลังล้มเหลว');
    });
    for(const operation of ['save','alignment','audio','reference'])await check(operation+' success cannot discard a candidate typed while its request is pending',async page=>{
      if(operation==='audio'){
        await page.getByText('气口逐处微调与原音频历史',{exact:true}).click();await page.locator('[data-edit-action="analyze"]').click();await page.locator('[data-edit-action="preview"]').click();await page.locator('[data-edit-action="impact"]').click();await page.locator('[data-edit-action="apply"]').waitFor();
      }
      await open(page);await page.locator('[data-review-slot="S001"]').click();await page.evaluate(()=>window.holdMutation=true);
      await page.locator(operation==='save'?'#master-save':operation==='alignment'?'[data-alignment-action="slot"]':operation==='reference'?'[data-bind-reference]':'[data-edit-action="apply"]').click();
      await page.waitForFunction(()=>typeof window.releaseMutation==='function');
      assert.equal(await page.locator('[name="candidate-th"]').isDisabled(),true);
      assert.equal(await page.locator('[data-review-save]').isDisabled(),true);
      await page.evaluate(()=>window.releaseMutation());await page.waitForFunction(()=>!document.querySelector('#master-review-panel').open);
      await open(page);await page.locator('[data-review-slot="S001"]').click();
      assert.equal(await page.locator('[name="candidate-th"]').isDisabled(),false);
      assert.equal(await page.evaluate(()=>window.calls.filter(call=>call.endpoint.endsWith('/review/candidates/S001')).length),0);
    },{missingReference:operation==='reference'});
    await check('a review panel opened during a master request inherits its lock',async page=>{
      await page.evaluate(()=>{window.holdMutation=true;window.failMutation=true;});
      await page.locator('#master-save').click();await page.waitForFunction(()=>typeof window.releaseMutation==='function');
      await open(page);assert.equal(await page.locator('[data-review-slot="S001"]').isDisabled(),true);
      assert.equal(await page.locator('[data-review-refresh]').isDisabled(),true);
      await page.evaluate(()=>window.releaseMutation());await page.waitForFunction(()=>!document.querySelector('[data-review-slot]').disabled);
      await page.locator('[data-review-slot="S001"]').click();assert.equal(await page.locator('[name="candidate-th"]').isDisabled(),false);
    });
    await check('initial review reads and reloads block new master mutations',async page=>{
      await page.evaluate(()=>window.holdReview=true);await page.locator('#master-review-panel > summary').click();await page.waitForFunction(()=>typeof window.releaseReview==='function');
      await page.locator('#master-save').click();assert.deepEqual(await writes(page),[]);
      await page.evaluate(()=>{window.holdReview=false;window.releaseReview();});await page.locator('[data-review-slot="S001"]').waitFor();
      await page.evaluate(()=>{window.holdReview=true;delete window.releaseReview;});await page.locator('[data-review-refresh]').click();await page.waitForFunction(()=>typeof window.releaseReview==='function');
      await page.locator('[data-alignment-action="slot"]').click();assert.deepEqual(await writes(page),[]);
      await page.evaluate(()=>{window.holdReview=false;window.releaseReview();});await page.waitForFunction(()=>!document.querySelector('[data-review-refresh]').disabled);
    });
    if(failures.length)throw new Error(failures.length+' integration check(s) failed: '+failures.join('; '));
    console.log('PASS: all 13 master/review integration checks; local mocked API only.');
  }finally{await browser.close();server.close();}
})().catch(error=>{console.error(error);server.close();process.exitCode=1;});

