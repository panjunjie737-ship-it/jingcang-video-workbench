const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const http=require('node:http');
const {createRequire}=require('node:module');
const req=createRequire(path.join(process.env.USERPROFILE,'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/package.json'));
const {chromium}=req('playwright');
const frames=115200,wav=Buffer.alloc(44+frames*2);
wav.write('RIFF');wav.writeUInt32LE(wav.length-8,4);wav.write('WAVEfmt ',8);wav.writeUInt32LE(16,16);wav.writeUInt16LE(1,20);wav.writeUInt16LE(1,22);wav.writeUInt32LE(32000,24);wav.writeUInt32LE(64000,28);wav.writeUInt16LE(2,32);wav.writeUInt16LE(16,34);wav.write('data',36);wav.writeUInt32LE(frames*2,40);
for(let i=0;i<frames;i++)wav.writeInt16LE(Math.round(2000*Math.sin(2*Math.PI*220*i/32000)),44+i*2);
const server=http.createServer((request,response)=>{
  const name=request.url.split('?')[0];
  if(name==='/alignment-review.js'){response.setHeader('Content-Type','text/javascript');return response.end(fs.readFileSync(path.join(__dirname,'../web/alignment-review.js')));}
  if(name.startsWith('/audio/')){response.setHeader('Content-Type','audio/wav');return response.end(wav);}
  response.setHeader('Content-Type','text/html');response.end('<main id="review"></main>');
});
async function mount(browser,options={}){
  const page=await browser.newPage();page.setDefaultTimeout(4000);const errors=[];page.on('pageerror',error=>errors.push(error.message));
  await page.goto(`http://127.0.0.1:${server.address().port}/`);
  await page.evaluate(async options=>{
    const {mountAlignmentReview}=await import('/alignment-review.js');
    const candidate=id=>({candidate_id:(id==='S001'?'c':'d').repeat(32),revision:1,zh:'优惠50元',th:'ส่วนลด 50 บาท',notes:'候选',status:'pending',blocking_issues:[],stale:false});
    window.fixture={plan_id:'a'.repeat(64),document_digest:'b'.repeat(64),can_review:true,counts:{too_long:2},slots:['S001','S002'].map(id=>({id,category:'too_long',speaker:'测试角色',zh:'优惠50元',th:'ส่วนลด 50 บาท',voice_speed:1.5,picture_speed:.8,gap_seconds:.4,candidate:candidate(id)}))};
    Object.assign(window.fixture.slots[0].candidate,options.candidate||{});if(options.noCandidate)window.fixture.slots[0].candidate=null;if(options.unreviewable)window.fixture.can_review=false;
    window.calls=[];window.audioReads={};window.waiters={};window.active=true;window.externalLock=Boolean(options.externalLock);window.holdGet=Boolean(options.holdGet);window.holdPost=Boolean(options.holdPost);window.failPost=Boolean(options.failPost);window.cached=Boolean(options.cached);
    window.ready=id=>({status:'ready',audio_id:'e'.repeat(64),candidate_id:window.fixture.slots.find(row=>row.id===id).candidate.candidate_id,revision:1,audio_url:'/audio/'+id+'.wav',duration_sec:3.6,cached:window.cached,text:'ส่วนลด 50 บาท',voice:{voice_id:'synthetic'},usage_characters:16,preview_only:true,committed:false,alignment:{source_duration_sec:1.6,voice_speed:1.5,picture_speed:.8,required_voice_speed:1.8,output_duration_sec:2.4,gap_sec:.4,status:'gap'}});
    const api=async(url,method='GET',body)=>{
      window.calls.push({url,method,body:body&&structuredClone(body)});
      const id=url.match(/candidates\/(S\d+)\/audio/)?.[1];
      if(id){
        if(method==='GET'){
          window.audioReads[id]=(window.audioReads[id]||0)+1;
          if(window.holdGet)await new Promise(resolve=>window.waiters[id]=resolve);
          if(options.failGet)throw new Error('音频状态读取失败');
          const result=window.cached?window.ready(id):{status:'missing',candidate_id:window.fixture.slots.find(row=>row.id===id).candidate.candidate_id,revision:1};
          return {...result,...(options.response||{})};
        }
        if(window.holdPost)await new Promise(resolve=>window.releasePost=resolve);
        if(window.failPost)throw new Error('合成生成失败');
        window.cached=true;return window.ready(id);
      }
      if(method==='GET'&&url.includes('/native-export'))return {status:'blocked',readiness:{can_export:false,blocking_reasons:['尚未确认采用']}};
      if(method==='GET'&&url.includes('/master/review'))return structuredClone(window.fixture);
      throw new Error('Unexpected API: '+method+' '+url);
    };
    window.controller=await mountAlignmentReview({root:document.querySelector('#review'),api,base:'/browser/production/test',query:'?product_id=product',isCurrent:()=>window.active,isExternallyLocked:()=>window.externalLock});
  },options);
  return {page,errors};
}
async function select(page,id='S001'){
  await page.locator(`[data-review-slot="${id}"]`).click();
  assert.equal(await page.locator('[data-candidate-audio-generate]').count(),1,'candidate audio generation control is missing');
}
const audioWrites=page=>page.evaluate(()=>window.calls.filter(call=>call.method!=='GET'));
(async()=>{
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  const browser=await chromium.launch({headless:true,executablePath:process.env.CHROME||'C:/Program Files/Google/Chrome/Application/chrome.exe'});const failures=[];let checks=0;
  async function check(name,test,options){checks++;const {page,errors}=await mount(browser,options);try{await test(page);assert.deepEqual(errors,[]);console.log('PASS: '+name);}catch(error){failures.push(name);console.error('FAIL: '+name+'\n'+error.stack);}finally{await page.close();}}
  try{
    await check('audio status is read only for a selected saved candidate and never generates automatically',async page=>{
      assert.deepEqual(await page.evaluate(()=>window.audioReads),{});await select(page);
      await page.waitForFunction(()=>window.audioReads.S001===1&&!window.controller.isBusy());
      assert.deepEqual(await audioWrites(page),[]);assert.equal(await page.locator('[data-candidate-audio-generate]').isDisabled(),false);
      await select(page,'S002');await page.waitForFunction(()=>window.audioReads.S002===1&&!window.controller.isBusy());assert.deepEqual(await audioWrites(page),[]);
    });
    await check('pending text generates one independent full audio preview with bounded listening rates',async page=>{
      await select(page);await page.locator('[data-candidate-audio-generate]').click();await page.locator('[data-candidate-audio] audio').waitFor();
      const calls=await audioWrites(page);assert.equal(calls.length,1);assert.equal(calls[0].url,'/browser/production/test/master/review/candidates/S001/audio?product_id=product');
      assert.deepEqual(calls[0].body,{plan_id:'a'.repeat(64),document_digest:'b'.repeat(64),candidate_id:'c'.repeat(32),revision:1});
      assert.equal(await page.evaluate(()=>window.fixture.slots[0].candidate.status),'pending');
      const content=await page.locator('[data-candidate-audio]').innerText();assert.match(content,/3\.60/);assert.match(content,/0\.40/);assert.match(content,/未剪气口/);assert.match(content,/未正式采用|不.*正式采用/);
      assert.equal(await page.locator('[data-candidate-audio] audio').evaluate(audio=>audio.paused),true);
      await page.locator('[data-candidate-audio-rate]').selectOption('1.5');await page.locator('[data-candidate-audio] audio').evaluate(audio=>audio.play());
      assert.equal(await page.locator('[data-candidate-audio] audio').evaluate(audio=>audio.playbackRate),1.5);
      assert.deepEqual(await page.locator('[data-candidate-audio-rate] option').evaluateAll(options=>options.map(option=>Number(option.value))),[1,1.2,1.5]);
      assert.equal((await audioWrites(page)).length,1);
    });
    await check('editing pauses and removes old playable audio; reset reuses the saved preview without a POST',async page=>{
      await select(page);await page.locator('[data-candidate-audio] audio').waitFor();await page.evaluate(async()=>{window.oldAudio=document.querySelector('[data-candidate-audio] audio');await window.oldAudio.play();});
      await page.locator('[name="candidate-th"]').fill('ส่วนลด 50 บาท ฉบับใหม่');
      assert.equal(await page.evaluate(()=>window.oldAudio.paused),true);assert.equal(await page.locator('[data-candidate-audio-generate]').isDisabled(),true);
      assert.equal(await page.locator('[data-candidate-audio] audio[src]').count(),0);
      await page.locator('[data-review-reset]').click();await page.locator('[data-candidate-audio] audio[src]').waitFor();assert.deepEqual(await audioWrites(page),[]);
    },{cached:true});
    for(const [name,options] of [['unsaved',{noCandidate:true}],['stale',{candidate:{stale:true}}],['rejected',{candidate:{status:'rejected'}}],['protected',{candidate:{blocking_issues:[{message:'数字变化'}]}}],['unreviewable',{unreviewable:true}]])await check(name+' candidates cannot request paid generation',async page=>{
      await select(page);assert.equal(await page.locator('[data-candidate-audio-generate]').isDisabled(),true);assert.deepEqual(await audioWrites(page),[]);
    },options);
    await check('external locks stop playback and disable generation until released',async page=>{
      await select(page);await page.locator('[data-candidate-audio] audio').waitFor();await page.evaluate(()=>{window.externalLock=true;window.controller.syncLock();});
      assert.equal(await page.locator('[data-candidate-audio-generate]').isDisabled(),true);assert.equal(await page.locator('[data-candidate-audio] audio[src]').count(),0);
      await page.evaluate(()=>{window.externalLock=false;window.controller.syncLock();});assert.equal(await page.locator('[data-candidate-audio-generate]').isDisabled(),false);assert.deepEqual(await audioWrites(page),[]);
    },{cached:true});
    await check('generation locks edits and duplicate requests, then failure preserves text and allows retry',async page=>{
      await select(page);await page.locator('[data-candidate-audio-generate]').click();await page.waitForFunction(()=>typeof window.releasePost==='function');
      assert.equal(await page.locator('[name="candidate-th"]').isDisabled(),true);assert.equal(await page.locator('[data-review-slot="S002"]').isDisabled(),true);
      await page.locator('[data-candidate-audio-generate]').dispatchEvent('click');assert.equal((await audioWrites(page)).length,1);
      await page.evaluate(()=>window.releasePost());await page.waitForFunction(()=>!window.controller.isBusy());
      assert.equal(await page.locator('[name="candidate-th"]').inputValue(),'ส่วนลด 50 บาท');assert.equal(await page.locator('[data-candidate-audio-generate]').isDisabled(),false);assert.match(await page.locator('[data-candidate-audio]').innerText(),/合成生成失败/);
    },{holdPost:true,failPost:true});
    await check('late status responses preserve new typing and never put one slot audio under another',async page=>{
      await select(page);await page.waitForFunction(()=>window.waiters.S001);await select(page,'S002');await page.waitForFunction(()=>window.waiters.S002);
      await page.evaluate(()=>window.waiters.S001());await page.waitForTimeout(50);assert.equal(await page.locator('[data-candidate-audio] audio').count(),0);
      await page.locator('[name="candidate-th"]').fill('ส่วนลด 50 บาท ฉบับใหม่');await page.evaluate(()=>window.waiters.S002());await page.waitForFunction(()=>!window.controller.isBusy());
      assert.equal(await page.locator('[name="candidate-th"]').inputValue(),'ส่วนลด 50 บาท ฉบับใหม่');assert.equal(await page.locator('[data-candidate-audio] audio[src]').count(),0);assert.deepEqual(await audioWrites(page),[]);
    },{holdGet:true,cached:true});
    await check('a response bound to another candidate is never playable',async page=>{
      await select(page);await page.waitForFunction(()=>!window.controller.isBusy());assert.equal(await page.locator('[data-candidate-audio] audio').count(),0);assert.equal(await page.locator('[data-candidate-audio-generate]').isDisabled(),true);
      assert.match(await page.locator('[data-candidate-audio]').innerText(),/变化|过期/);
    },{cached:true,response:{candidate_id:'f'.repeat(32)}});
    await check('failed status lookup does not trigger generation or erase draft text',async page=>{
      await select(page);await page.waitForFunction(()=>!window.controller.isBusy());assert.match(await page.locator('[data-candidate-audio]').innerText(),/读取失败/);assert.deepEqual(await audioWrites(page),[]);
      await page.locator('[name="candidate-th"]').fill('ส่วนลด 50 บาท ร่าง');assert.equal(await page.locator('[name="candidate-th"]').inputValue(),'ส่วนลด 50 บาท ร่าง');
    },{failGet:true});
    await check('a small positive gap is never displayed as zero',async page=>{
      await select(page);await page.locator('[data-candidate-audio] audio').waitFor();
      const text=await page.locator('[data-candidate-audio]').innerText();assert.doesNotMatch(text,/缺口\s*0\.00\s*秒/);assert.match(text,/缺口\s*<0\.01\s*秒/);
    },{cached:true,response:{alignment:{source_duration_sec:1.9168,voice_speed:1.5,picture_speed:.8,output_duration_sec:2.4,gap_sec:.004,status:'gap'}}});
    await check('disposing actually playing audio pauses it and removes its source',async page=>{
      await select(page);await page.locator('[data-candidate-audio] audio').waitFor();await page.evaluate(async()=>{window.oldAudio=document.querySelector('[data-candidate-audio] audio');await window.oldAudio.play();window.controller.dispose();});
      assert.equal(await page.evaluate(()=>window.oldAudio.paused),true);assert.equal(await page.evaluate(()=>window.oldAudio.getAttribute('src')),null);
      await page.locator('[data-candidate-audio-generate]').dispatchEvent('click');assert.deepEqual(await audioWrites(page),[]);
    },{cached:true});
    await check('late generation responses cannot replace a different page after disposal',async page=>{
      await select(page);await page.locator('[data-candidate-audio-generate]').click();await page.waitForFunction(()=>window.releasePost);
      await page.evaluate(()=>{window.controller.dispose();window.active=false;document.querySelector('#review').innerHTML='<p data-other>其他页面</p>';window.releasePost();});await page.waitForTimeout(50);
      assert.equal(await page.locator('[data-other]').innerText(),'其他页面');assert.equal(await page.locator('audio').count(),0);
    },{holdPost:true});
    if(failures.length)throw new Error(failures.length+' candidate audio checks failed: '+failures.join('; '));
    console.log('PASS: '+checks+' candidate audio DOM checks; synthetic WAV and local mocked APIs only.');
  }finally{await browser.close();server.close();}
})().catch(error=>{console.error(error);server.close();process.exitCode=1;});
