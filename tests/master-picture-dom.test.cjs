const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const http = require('node:http');
const {execFileSync} = require('node:child_process');
const {createRequire} = require('node:module');
const runtimeRequire = createRequire(path.join(process.env.USERPROFILE,'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/package.json'));
const {chromium} = runtimeRequire('playwright');
const media = fs.mkdtempSync(path.join(os.tmpdir(),'master-picture-dom-'));
const ffmpeg = process.env.FFMPEG || 'F:/视频素材/素材库引擎/tools/ffmpeg/bin/ffmpeg.exe';
for (const [name,color,duration] of [['reference','red',8],['a','green',3],['b','blue',3]]) {
  execFileSync(ffmpeg,['-hide_banner','-loglevel','error','-f','lavfi','-i',`color=${color}:s=160x240:r=30:d=${duration}`,'-an','-c:v','libx264','-pix_fmt','yuv420p','-movflags','+faststart',path.join(media,name+'.mp4')]);
}
execFileSync(ffmpeg,['-hide_banner','-loglevel','error','-f','lavfi','-i','sine=frequency=440:sample_rate=32000:duration=8','-c:a','pcm_s16le',path.join(media,'voice.wav')]);
const segment=(url,start,end,sourceStart=0)=>({kind:'asset',url,start,end,source_start:sourceStart,source_end:sourceStart+end-start,pending_review:true});
const slot=(id,start,end,segments)=>({id,start,end,duration:end-start,speaker:'测试角色',zh:'合成素材播放验证',th:'ทดสอบ',reference_start:start,reference_end:end,covered_duration:end-start,mode:'review',note:'',...(segments?{picture_plan:{status:'assigned',applied:true,segments}}:{})});
const fixture={audio:{ready:true,duration:8,url:'/api/voice.wav',waveform:[.2,.4,.3]},reference:{available:true,duration:8,url:'/api/reference.mp4'},policy:{saved:false,revision:0},picture_plan:{signature:'test-plan',stale:false},slots:[
  slot('S001',0,1),slot('S018',1,5.5,[segment('/api/a.mp4',1,3.5),segment('/api/b.mp4',3.5,5.5)]),slot('S020',5.5,8,[segment('/api/a.mp4',5.5,8,.25)])
]};
const server=http.createServer((req,res)=>{
  let file;
  if(['/master-workspace.js','/workflow-context.js'].includes(req.url))file=path.join(__dirname,'../web',path.basename(req.url));
  else if(/^\/api\/(reference|a|b)\.mp4$/.test(req.url)||req.url==='/api/voice.wav')file=path.join(media,path.basename(req.url));
  else if(req.url==='/static/master-workspace.css'){res.writeHead(200,{'Content-Type':'text/css'});return res.end('');}
  else {res.writeHead(200,{'Content-Type':'text/html'});return res.end('<!doctype html><html><body><main id="main"></main></body></html>');}
  const data=fs.readFileSync(file),type=file.endsWith('.js')?'text/javascript':file.endsWith('.mp4')?'video/mp4':'audio/wav';
  const range=req.headers.range?.match(/bytes=(\d+)-(\d*)/);
  if(range){const start=Number(range[1]),end=Math.min(data.length-1,range[2]?Number(range[2]):data.length-1);res.writeHead(206,{'Content-Type':type,'Accept-Ranges':'bytes','Content-Range':`bytes ${start}-${end}/${data.length}`,'Content-Length':end-start+1});res.end(data.subarray(start,end+1));}
  else {res.writeHead(200,{'Content-Type':type,'Content-Length':data.length,'Accept-Ranges':'bytes'});res.end(data);}
});
(async()=>{
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  const browser=await chromium.launch({headless:true,executablePath:process.env.CHROME || 'C:/Program Files/Google/Chrome/Application/chrome.exe',args:['--autoplay-policy=no-user-gesture-required']});
  try {
    const page=await browser.newPage();page.setDefaultTimeout(10000);const errors=[];page.on('pageerror',error=>errors.push(error.message));
    await page.goto(`http://127.0.0.1:${server.address().port}/`);
    await page.evaluate(async data=>{
      const {renderMaster}=await import('/master-workspace.js');
      await renderMaster({root:document.getElementById('main'),api:async(url,method,body)=>{if(method==='PUT'){data.policy={saved:true,revision:1};data.slots.forEach((slot,index)=>{slot.note=body.slots[index].note;slot.mode=body.slots[index].mode;});}return structuredClone(data);},esc:value=>String(value??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('"','&quot;'),navigate:()=>{},isCurrent:()=>true}, {product_id:'test-product'},'test-production');
    },fixture);
    await page.locator('[data-select-slot="1"]').click();
    await page.waitForFunction(()=>document.querySelector('#master-picture').getAttribute('src')==='/api/a.mp4'&&!document.querySelector('#master-picture').hidden);
    assert.match(await page.locator('#master-current-copy').innerText(),/已选素材 · 2 个镜头/);
    await page.locator('#master-play-segment').click();
    await page.waitForFunction(()=>document.querySelector('#master-audio').currentTime>3.65&&document.querySelector('#master-picture').getAttribute('src')==='/api/b.mp4'&&!document.querySelector('#master-picture').hidden);
    const synced=await page.evaluate(()=>({audio:document.querySelector('#master-audio').currentTime,picture:document.querySelector('#master-picture').currentTime,paused:document.querySelector('#master-audio').paused}));
    assert.equal(synced.paused,false);assert.ok(Math.abs(synced.picture-(synced.audio-3.5))<.18,JSON.stringify(synced));
    await page.locator('#master-play').click();const paused=await page.locator('#master-audio').evaluate(e=>e.currentTime);await page.waitForTimeout(150);assert.equal(await page.locator('#master-audio').evaluate(e=>e.currentTime),paused);
    await page.locator('[data-select-slot="2"]').click();await page.waitForFunction(()=>document.querySelector('#master-picture').getAttribute('src')==='/api/a.mp4'&&!document.querySelector('#master-picture').hidden);
    assert.ok(Math.abs(await page.locator('#master-picture').evaluate(e=>e.currentTime)-.25)<.03);
    await page.locator('#master-note').fill('素材内容仍待核对');await page.locator('#master-save').click();
    await page.waitForFunction(()=>document.querySelector('#master-message').textContent.includes('画面标记已保存')&&!document.querySelector('#master-picture').hidden);
    assert.equal(await page.locator('#master-picture').getAttribute('src'),'/api/a.mp4');assert.match(await page.locator('#master-current-copy').innerText(),/已选素材 · 1 个镜头/);assert.equal(await page.locator('#master-note').inputValue(),'素材内容仍待核对');
    await page.locator('#master-preview-rate').selectOption('1.25');await page.locator('#master-play-segment').click();
    await page.waitForFunction(()=>!document.querySelector('#master-audio').paused&&!document.querySelector('#master-picture').paused);
    assert.equal(await page.locator('#master-picture').evaluate(e=>e.playbackRate),1.25);
    await page.locator('#master-show-source').click();assert.equal(await page.locator('#master-audio').evaluate(e=>e.paused),true);assert.equal(await page.locator('#master-source').getAttribute('src'),'/api/reference.mp4');
    await page.locator('#master-show-map').click();await page.locator('#master-play-segment').click();await page.waitForFunction(()=>!document.querySelector('#master-audio').paused);
    await page.locator('#master-picture').evaluate(e=>e.dispatchEvent(new Event('error')));
    assert.equal(await page.locator('#master-audio').evaluate(e=>e.paused),true);assert.match(await page.locator('#master-message').innerText(),/画面文件读取失败/);
    assert.deepEqual(errors,[]);console.log('PASS: real DOM render, two-asset narration transition, pause, seek, policy save retains picture bindings, rate, original-source preview, selected-media error. Fixtures: '+media);
  } finally {await browser.close();server.close();}
})().catch(error=>{console.error(error);server.close();process.exitCode=1;});
