const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const http = require('node:http');
const {execFileSync} = require('node:child_process');
const {createRequire} = require('node:module');
const runtimeRequire = createRequire(path.join(process.env.USERPROFILE,'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/package.json'));
const {chromium} = runtimeRequire('playwright');
const media = fs.mkdtempSync(path.join(os.tmpdir(),'master-alignment-dom-'));
const ffmpeg = process.env.FFMPEG || 'F:/视频素材/素材库引擎/tools/ffmpeg/bin/ffmpeg.exe';
execFileSync(ffmpeg,['-hide_banner','-loglevel','error','-f','lavfi','-i','testsrc2=s=160x240:r=30:d=7.2','-an','-c:v','libx264','-pix_fmt','yuv420p','-movflags','+faststart',path.join(media,'reference.mp4')]);
execFileSync(ffmpeg,['-hide_banner','-loglevel','error','-f','lavfi','-i','sine=frequency=440:sample_rate=32000:duration=7.2','-c:a','pcm_s16le',path.join(media,'voice.wav')]);
const action = name => `[data-alignment-action="${name}"]`;
const hex = value => value.toString(16).padStart(64,'0');
function fixture() {
  const slots = ['S001','S002','S003'].map((id,index)=>({id,start:index*2.4,end:(index+1)*2.4,duration:2.4,speaker:'合成测试角色',zh:'本地音画验收测试',th:'ทดสอบ',reference_start:index*2.4,reference_end:(index+1)*2.4,covered_duration:2.4,mode:'review',note:''}));
  const rows = slots.map((slot,index)=>({...slot,source_start:[0,1.92,4.32][index],source_end:[1.92,4.32,5.52][index],source_duration:[1.92,2.4,1.2][index],voice_speed:index===0?1.35:1.25,picture_speed:index===1?1:.8,preview_duration:2.2,removed_seconds:.1,leading_seconds:.1,trailing_seconds:.1,speech_start:slot.start+.1,speech_end:slot.end-.1,speech_source_start:[.08,2.02,4.4][index],audio_offset_seconds:0,gap_seconds:index===2?.9:0,status:index===2?'red':'yellow',requires_audition:index===0,review_status:'pending',auditioned:false}));
  const plan = {version:'anchored-master-alignment-v2',plan_id:hex(1),source_signature:hex(2),document_digest:hex(3),status:'blocked',preview_url:'/api/voice.wav',waveform:[.1,.2,.3],slots:rows,summary:{total:3,green:0,yellow:2,red:1,removed_seconds:.3,after_duration:7.2}};
  return {audio_signature:hex(2),document_digest:hex(3),audio:{ready:true,duration:7.2,url:'/api/voice.wav',waveform:[.2,.4,.3]},reference:{available:true,duration:7.2,url:'/api/reference.mp4'},policy:{saved:false,revision:0},picture_plan:{signature:'synthetic-plan',stale:false},slots,alignment:{applied:false,plan,history:{can_undo:true,can_redo:true}}};
}
const server=http.createServer((req,res)=>{
  let file;
  const pathname=new URL(req.url,'http://127.0.0.1').pathname;
  if(['/master-workspace.js','/workflow-context.js'].includes(pathname))file=path.join(__dirname,'../web',path.basename(pathname));
  else if(['/api/reference.mp4','/api/voice.wav'].includes(pathname))file=path.join(media,path.basename(pathname));
  else if(pathname==='/static/master-workspace.css'){res.writeHead(200,{'Content-Type':'text/css'});return res.end('');}
  else if(pathname==='/'){res.writeHead(200,{'Content-Type':'text/html'});return res.end('<!doctype html><html><body><main id="main"></main></body></html>');}
  else {res.writeHead(404);return res.end('Fixture route not found');}
  const data=fs.readFileSync(file),type=file.endsWith('.js')?'text/javascript':file.endsWith('.mp4')?'video/mp4':'audio/wav';
  const range=req.headers.range?.match(/bytes=(\d+)-(\d*)/);
  if(range){const start=Number(range[1]),end=Math.min(data.length-1,range[2]?Number(range[2]):data.length-1);res.writeHead(206,{'Content-Type':type,'Accept-Ranges':'bytes','Content-Range':`bytes ${start}-${end}/${data.length}`,'Content-Length':end-start+1});res.end(data.subarray(start,end+1));}
  else {res.writeHead(200,{'Content-Type':type,'Content-Length':data.length,'Accept-Ranges':'bytes'});res.end(data);}
});
async function mount(browser,data=fixture()) {
  const page=await browser.newPage();page.setDefaultTimeout(8000);const errors=[];page.on('pageerror',error=>errors.push(error.message));
  await page.goto(`http://127.0.0.1:${server.address().port}/`);
  await page.evaluate(async data=>{
    const {renderMaster}=await import('/master-workspace.js');
    window.fixture=data;window.calls=[];let revision=10;
    const advance=()=>{data.alignment.plan.plan_id=(++revision).toString(16).padStart(64,'0');return data.alignment.plan.plan_id;};
    const api=async(url,method='GET',body)=>{
      const endpoint=url.split('?')[0];
      if(method==='GET'&&endpoint.endsWith('/finishing'))return {saved:false};
      if(method==='GET'&&endpoint.endsWith('/master'))return structuredClone(data);
      window.calls.push({endpoint,method,body:structuredClone(body)});
      const plan=data.alignment.plan;
      if(endpoint.endsWith('/alignment/review')) {
        if(body.plan_id!==plan.plan_id)throw new Error('Fixture rejected stale review plan');
        const row=plan.slots.find(row=>row.id===body.slot_id);
        if(!row)throw new Error('Fixture rejected unknown slot');
        if(body.action==='audition')row.auditioned=true;
        else if(body.action==='confirm') {
          if(!row.auditioned||row.gap_seconds>.03||row.status==='red')throw new Error('Fixture rejected unreviewable slot');
          row.review_status='confirmed';
        } else throw new Error('Fixture rejected review action');
        advance(); return {plan:structuredClone(plan),history:{can_undo:true,can_redo:false}};
      }
      if(endpoint.endsWith('/alignment/review-batch')) {
        if(window.failBatch)throw new Error('模拟保存失败');
        if(body.plan_id!==plan.plan_id)throw new Error('Fixture rejected stale review plan');
        for(const id of body.slot_ids){
          const row=plan.slots.find(r=>r.id===id);
          if(!row||row.status==='red'||(!row.auditioned&&!body.auditioned_slot_ids.includes(id)))throw new Error('Fixture rejected unplayed batch');
        }
        for(const row of plan.slots)if(body.slot_ids.includes(row.id)){row.auditioned=true;row.review_status='confirmed';}
        plan.summary.confirmed=plan.slots.filter(r=>r.review_status==='confirmed').length;
        advance(); return {plan:structuredClone(plan),history:{can_undo:true,can_redo:false}};
      }
      if(endpoint.endsWith('/alignment/plan')) {
        if(body.expected_plan_id!==plan.plan_id)throw new Error('Fixture rejected stale adjustment');
        const row=plan.slots.find(row=>row.id===body.slot_id);
        if(row){Object.assign(row,body.options||{});row.auditioned=false;row.review_status='pending';}
        return {plan_id:advance()};
      }
      if(endpoint.endsWith('/alignment/history')) {
        if(body.expected_plan_id!==plan.plan_id)throw new Error('Fixture rejected stale history');
        if(!['undo','redo'].includes(body.direction))throw new Error('Fixture rejected history direction');
        return {plan_id:advance()};
      }
      if(endpoint.endsWith('/alignment/restore')) {
        if(body.operation_id!==data.alignment.operation_id)throw new Error('Fixture rejected operation');
        data.alignment.applied=false;data.alignment.redo_operation_id=body.operation_id;
        return {restored:true};
      }
      if(endpoint.endsWith('/alignment/redo')) {
        if(body.operation_id!==data.alignment.redo_operation_id)throw new Error('Fixture rejected redo operation');
        data.alignment.applied=true;delete data.alignment.redo_operation_id;return {restored:true};
      }
      throw new Error('Unexpected fixture API '+method+' '+endpoint);
    };
    await renderMaster({root:document.getElementById('main'),api,esc:value=>String(value??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('"','&quot;'),navigate:()=>{},isCurrent:()=>true}, {product_id:'dom-test-product'},'dom-test-production');
  },data);
  await page.locator(action('audition')).waitFor();
  return {page,errors};
}
async function calls(page){return page.evaluate(()=>window.calls);}
async function played(page,minimum=.35){await page.waitForFunction(min=>{const audio=document.querySelector('#master-audio');return !audio.paused&&audio.currentTime>min;},minimum);}
async function complete(page) {
  await page.locator(action('audition')).click();
  await page.waitForFunction(()=>!document.querySelector('[data-alignment-action="confirm"]').disabled);
}
(async()=>{
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  const browser=await chromium.launch({headless:true,executablePath:process.env.CHROME || 'C:/Program Files/Google/Chrome/Application/chrome.exe',args:['--autoplay-policy=no-user-gesture-required']});
  const failures=[];
  async function check(name,test,data) {
    const {page,errors}=await mount(browser,data);
    try {await test(page);assert.deepEqual(errors,[]);console.log('PASS: '+name);}
    catch(error){failures.push({name,error});console.error('FAIL: '+name+'\n'+error.stack);}
    finally {await page.close();}
  }
  try {
    await check('bulk selection auditions in order and confirms in one write without rebuilding the player',async page=>{
      await page.locator('#master-bulk-review summary').click();
      await page.locator('[data-bulk-action="all"]').click();
      assert.equal(await page.locator('[data-bulk-slot]:checked').count(),2,'red row cannot be selected');
      assert.equal(await page.locator('[data-bulk-action="confirm"]').isDisabled(),true);
      await page.evaluate(()=>{window.originalAudio=document.querySelector('#master-audio');});
      await page.locator('[data-bulk-action="audition"]').click();
      await page.waitForFunction(()=>document.querySelector('[data-bulk-action="confirm"]').textContent.includes('2 段'));
      assert.deepEqual(await calls(page),[],'audition alone never approves');
      await page.locator('[data-bulk-action="confirm"]').click();
      await page.waitForFunction(()=>window.calls.length===1&&document.querySelector('#master-alignment-status').textContent.includes('已批量确认 2 段'));
      const [request]=await calls(page);
      assert.equal(request.endpoint.split('/').at(-1),'review-batch');
      assert.deepEqual(request.body.slot_ids,['S001','S002']);
      assert.deepEqual(request.body.auditioned_slot_ids,['S001','S002']);
      assert.equal(await page.evaluate(()=>window.originalAudio===document.querySelector('#master-audio')),true);
      assert.equal(await page.locator('[data-bulk-slot]:checked').count(),0);
    });
    await check('bulk failure preserves selection and does not mark rows confirmed',async page=>{
      await complete(page);
      await page.locator('#master-bulk-review summary').click();
      await page.locator('[data-bulk-action="all"]').click();
      await page.evaluate(()=>{window.failBatch=true;});
      await page.locator('[data-bulk-action="confirm"]').click();
      await page.waitForFunction(()=>document.querySelector('#master-alignment-status').textContent.includes('模拟保存失败'));
      assert.equal(await page.locator('[data-bulk-slot]:checked').count(),2);
      assert.equal(await page.locator('[data-bulk-action="confirm"]').isDisabled(),false);
      assert.deepEqual((await calls(page))[0].body.slot_ids,['S001'],'unplayed S002 excluded');
    });
    await check('stopping continuous audition does not qualify the unfinished segment',async page=>{
      await page.locator('#master-bulk-review summary').click();
      await page.locator('[data-bulk-action="all"]').click();
      await page.locator('[data-bulk-action="audition"]').click();await played(page);
      await page.locator('[data-bulk-action="stop"]').click();
      assert.equal(await page.locator('[data-bulk-action="confirm"]').isDisabled(),true);
      assert.equal(await page.evaluate(()=>document.querySelector('#master-audio').paused),true);
      assert.deepEqual(await calls(page),[]);
    });
    await check('unsaved marks block bulk confirmation without discarding the input',async page=>{
      await complete(page);
      await page.locator('#master-bulk-review summary').click();
      await page.locator('[data-bulk-action="all"]').click();
      await page.locator('#master-note').fill('保留我的画面备注');
      assert.equal(await page.locator('[data-bulk-action="confirm"]').isDisabled(),true);
      assert.equal(await page.locator('#master-note').inputValue(),'保留我的画面备注');
      assert.deepEqual(await calls(page),[]);
    });
    await check('confirmation requires a complete normal-speed audition; pausing or seeking cannot qualify',async page=>{
      assert.equal(await page.locator(action('confirm')).isDisabled(),true);
      assert.match(await page.locator('#master-current-copy').innerText(),/1\.35×.*高倍速待试听/);
      await page.locator('#master-preview-rate').selectOption('1.5');
      await page.locator(action('audition')).click();await played(page);
      assert.equal(await page.locator('#master-preview-rate').inputValue(),'1');
      assert.equal(await page.locator('#master-audio').evaluate(el=>el.playbackRate),1);
      assert.equal(await page.locator('#master-picture').evaluate(el=>el.playbackRate),.8);
      assert.equal(await page.locator(action('confirm')).isDisabled(),true);
      await page.locator('#master-play').click();
      await page.waitForTimeout(2200);
      assert.equal(await page.locator(action('confirm')).isDisabled(),true,'wall time while paused is not completed playback');
      await page.locator(action('audition')).click();await played(page);
      await page.locator('#master-scrub').evaluate(el=>{el.value='2.399';el.dispatchEvent(new Event('input',{bubbles:true}));});
      await page.waitForTimeout(100);
      assert.equal(await page.locator(action('confirm')).isDisabled(),true,'scrubbing to the end is not completed playback');
      assert.deepEqual(await calls(page),[],'playback alone must not write a review');
    });
    await check('completed audition plus explicit confirmation records audition then confirmation and selects the next slot',async page=>{
      await complete(page);
      assert.deepEqual(await calls(page),[],'no implicit acceptance after playback');
      await page.evaluate(()=>{window.originalAudio=document.querySelector('#master-audio');});
      await page.locator(action('confirm')).click();
      await page.waitForFunction(()=>window.calls.length===2&&document.querySelector('[data-select-slot="1"]').getAttribute('aria-current')==='true');
      const requests=await calls(page);
      assert.deepEqual(requests.map(r=>[r.method,r.endpoint.split('/').at(-1),r.body.action,r.body.slot_id]),[['POST','review','audition','S001'],['POST','review','confirm','S001']]);
      assert.notEqual(requests[0].body.plan_id,requests[1].body.plan_id,'confirmation must use the new audition revision');
      assert.equal(await page.locator(action('confirm')).isDisabled(),true,'next slot needs its own audition');
      assert.match(await page.locator('#master-current-copy h3').innerText(),/^S002/);
      assert.equal(await page.evaluate(()=>window.originalAudio===document.querySelector('#master-audio')),true,'confirm must not rebuild the workspace');
      assert.equal(await page.locator('.master-cell[data-slot="0"].alignment-confirmed').count(),5,'all five tracks update immediately after confirmation');
      assert.equal(await page.locator('.master-cell[data-slot="0"].alignment-yellow').count(),0);
    });
    await check('changing preview speed during audition invalidates confirmation even when wall-clock duration passes',async page=>{
      await page.locator(action('audition')).click();await played(page,1.05);
      await page.locator('#master-preview-rate').selectOption('1.25');
      await page.waitForFunction(()=>document.querySelector('#master-audio').paused&&document.querySelector('#master-audio').currentTime>2.3);
      assert.equal(await page.locator(action('confirm')).isDisabled(),true,'a partially accelerated audition must not qualify');
      assert.deepEqual(await calls(page),[]);
    });
    await check('manual limits are voice 1.5 and picture 0.8; adjustment writes only the selected slot',async page=>{
      const limits=await page.evaluate(()=>({voice:[...document.querySelector('#alignment-voice-speed').options].filter(o=>o.value).map(o=>Number(o.value)),picture:[...document.querySelector('#alignment-picture-speed').options].filter(o=>o.value).map(o=>Number(o.value))}));
      assert.equal(Math.max(...limits.voice),1.5);assert.equal(Math.min(...limits.picture),.8);assert.ok(limits.picture.every(rate=>rate>=.8&&rate<=1));
      await page.locator('#master-alignment-adjustments details summary').click();
      await page.locator('#alignment-voice-speed').selectOption('1.5');await page.locator('#alignment-picture-speed').selectOption('0.8');await page.locator('#alignment-audio-offset').fill('0.15');
      await page.locator(action('adjust')).click();
      await page.waitForFunction(()=>window.calls.length===1&&!document.querySelector('[data-alignment-action="audition"]').disabled);
      const [request]=await calls(page);assert.equal(request.endpoint.split('/').at(-1),'plan');assert.deepEqual(request.body,{mode:'align',expected_plan_id:hex(1),slot_id:'S001',options:{audio_offset_seconds:.15,voice_speed:1.5,picture_speed:.8}});
      assert.equal(await page.locator(action('confirm')).isDisabled(),true);
    });
    const red=fixture();red.alignment.plan.slots[2].auditioned=true;
    await check('a real picture gap remains visible and blocks confirmation even with earlier audition evidence',async page=>{
      await page.locator('[data-select-slot="2"]').click();assert.equal(await page.locator(action('confirm')).isDisabled(),true);
      assert.match(await page.locator('#master-alignment-adjustments').innerText(),/仍缺画面.*0\.90 秒.*不能确认/);
      await page.locator(action('audition')).click();
      await page.waitForFunction(()=>document.querySelector('#master-audio').paused&&document.querySelector('#master-audio').currentTime>7.1);
      assert.equal(await page.locator(action('confirm')).isDisabled(),true);assert.deepEqual(await calls(page),[]);
    },red);
    const redNoGap=fixture();Object.assign(redNoGap.alignment.plan.slots[0],{status:'red',gap_seconds:0,auditioned:true});
    await check('a red status alone cannot be confirmed',async page=>{assert.equal(await page.locator(action('confirm')).isDisabled(),true);assert.deepEqual(await calls(page),[]);},redNoGap);
    await check('draft undo and redo use history with the current plan revision',async page=>{
      await page.locator(action('undo')).click();await page.waitForFunction(()=>window.calls.length===1&&!document.querySelector('[data-alignment-action="redo"]').disabled);
      await page.locator(action('redo')).click();await page.waitForFunction(()=>window.calls.length===2&&!document.querySelector('[data-alignment-action="undo"]').disabled);
      const requests=await calls(page);assert.deepEqual(requests.map(r=>[r.endpoint.split('/').at(-1),r.body.direction]),[['history','undo'],['history','redo']]);
      assert.notEqual(requests[0].body.expected_plan_id,requests[1].body.expected_plan_id);
    });
    const applied=fixture();Object.assign(applied.alignment,{applied:true,operation_id:'a'.repeat(32),slots:applied.alignment.plan.slots});
    await check('applied undo and redo preserve the operation identity and use dedicated routes',async page=>{
      await page.locator(action('undo')).click();await page.waitForFunction(()=>window.calls.length===1&&!document.querySelector('[data-alignment-action="redo"]').disabled);
      await page.locator(action('redo')).click();await page.waitForFunction(()=>window.calls.length===2&&!document.querySelector('[data-alignment-action="undo"]').disabled);
      const requests=await calls(page);assert.deepEqual(requests.map(r=>[r.endpoint.split('/').at(-1),r.body.operation_id]),[['restore','a'.repeat(32)],['redo','a'.repeat(32)]]);
    },applied);
    if(failures.length)throw new Error(`${failures.length} independent alignment DOM check(s) failed: ${failures.map(item=>item.name).join('; ')}`);
    console.log('PASS: all anchored-master-alignment-v2 DOM checks; synthetic local media only. Fixtures: '+media);
  } finally {await browser.close();server.close();}
})().catch(error=>{console.error(error);server.close();process.exitCode=1;});

