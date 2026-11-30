const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const os=require('node:os');
const http=require('node:http');
const {execFileSync}=require('node:child_process');
const {createRequire}=require('node:module');
const runtimeRequire=createRequire(path.join(process.env.USERPROFILE,'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/package.json'));
const {chromium}=runtimeRequire('playwright');
const root=path.resolve(__dirname,'../web');
const artifacts=fs.mkdtempSync(path.join(os.tmpdir(),'finishing-fixes-ui-'));
const ffmpeg=process.env.FFMPEG||'F:/视频素材/素材库引擎/tools/ffmpeg/bin/ffmpeg.exe';
execFileSync(ffmpeg,['-v','error','-f','lavfi','-i','color=c=0x73868b:s=360x640:r=30:d=12','-vf','drawbox=x=85:y=180:w=180:h=280:color=0xcce4e8:t=fill','-an','-c:v','libx264','-pix_fmt','yuv420p','-movflags','+faststart',path.join(artifacts,'reference.mp4')]);
execFileSync(ffmpeg,['-v','error','-f','lavfi','-i','sine=frequency=330:sample_rate=32000:duration=12','-c:a','pcm_s16le',path.join(artifacts,'voice.wav')]);
execFileSync(ffmpeg,['-v','error','-f','lavfi','-i','color=c=white:s=120x180','-vf','drawbox=x=42:y=16:w=38:h=150:color=0x158ed1:t=fill','-frames:v','1',path.join(artifacts,'original.png')]);
execFileSync(ffmpeg,['-v','error','-f','lavfi','-i','color=c=0x158ed1:s=38x150,format=rgba,pad=120:180:42:16:color=black@0','-frames:v','1',path.join(artifacts,'cutout.png')]);
const clone=x=>JSON.parse(JSON.stringify(x));
const imageId='1'.repeat(32),sig='a'.repeat(64),masterSig='b'.repeat(64);
const captions=[
 {slot_id:'S001',start:0,end:4,text:'วันนี้ทำความสะอาดง่ายขึ้น'},
 {slot_id:'S002',start:4,end:8,text:'กดสั่งซื้อเลยส่วนลด50บาท'},
 {slot_id:'S003',start:8,end:12,text:'กรุณาตรวจสอบประโยคยาวนี้ตามจังหวะการพูดจริงเพราะควรแบ่งหน้าจอและรักษาความหมายทั้งหมดไว้'},
];
const slots=captions.map((cue,index)=>({id:cue.slot_id,start:cue.start,end:cue.end,duration:4,reference_start:cue.start,reference_end:cue.end,covered_duration:4,zh:['清洁更容易','立即购买优惠','长句需要按真实气口拆屏'][index],th:cue.text,speaker:'测试角色',mode:'review'}));
const master={audio:{ready:true,duration:12,url:'/fixture-media/voice.wav'},master_audio:{ready:true,duration:12,total_samples:384000,url:'/fixture-media/voice.wav'},reference:{available:true,duration:12,url:'/fixture-media/reference.mp4'},picture_plan:{signature:'fixture',stale:false},slots};
const image={id:imageId,name:'测试商品白底图',width:120,height:180,sha256:'c'.repeat(64),url:'/fixture-media/original.png',cutout:{status:'not_prepared'}};
const layout={start:4,end:12,slot_id:'S002',top_text_rect:{x:36,y:180,w:548,h:130},bottom_text_rect:{x:322,y:830,w:262,h:170},image_rects:[{x:36,y:820,w:130,h:180},{x:176,y:820,w:130,h:180}]};
let saved={saved:true,stale:false,revision:4,master_signature:masterSig,signature:sig,binding:{key:'same'},current_binding:{key:'same'},needs_review:false,reasons:[],warnings:[],caption_warnings:[],captions:clone(captions),display_captions:clone(captions),slots:clone(slots),style:{font_size:32,margin_v:480,margin_l:50,margin_r:120,outline:2},bgm:{enabled:false,asset_id:'',start:0,end:0,source_start:0,gain_db:-12,fade_in:.3,fade_out:.5,ducking:true},bgm_segments:[],effects:[],packaging:{enabled:true,image_ids:[imageId],texts:['กดสั่งซื้อเลย','ส่วนลด 50 บาท','ซื้อ 2 ขวด ถูกกว่าเดิม'],timing:{anchor:'product_intro',slot_id:'S002',offset:0},layout:'safe_vertical_v1'},packaging_resolved:layout,images:[image]};
const calls=[],savedBodies=[];
const server=http.createServer(async(req,res)=>{
 const url=new URL(req.url,'http://localhost');let file;
 if(url.pathname==='/fixture-api'){
  const chunks=[];for await(const chunk of req)chunks.push(chunk);const {route,method='GET',body}=JSON.parse(Buffer.concat(chunks).toString());calls.push({route,method,body});
  let value;
  if(route.includes('/captions/wrap')){const output=clone(body.captions);output[0].text='วันนี้ทำความสะอาด\nง่ายขึ้น';output[1].text='กดสั่งซื้อเลย\nส่วนลด50บาท';value={captions:output,summary:{total:3,changed:2,unchanged:0,needs_split:1,errors:0},results:output.map((cue,index)=>({index,slot_id:cue.slot_id,status:index<2?'changed':'needs_split',message:index<2?'已按完整词语换行':'长句保留，按真实气口拆屏'}))};}
  else if(route.includes('/images/')&&route.includes('/cutout')){saved.images[0].cutout={status:'ready',url:'/fixture-media/cutout.png',sha256:'e'.repeat(64)};value=saved.images[0];}
  else if(route.includes('/product-default'))value={saved:false,revision:0};
  else if(route.includes('/master'))value=master;
  else if(route.includes('/finishing')&&method==='PUT'){
   const variants=body.packaging.image_variants||{};assert.ok(Object.keys(variants).every(id=>body.packaging.image_ids.includes(id)),'UI must never send an unselected cutout variant');
   savedBodies.push(clone(body));saved={...saved,...body,saved:true,stale:false,revision:saved.revision+1,signature:(saved.revision+1).toString(16).padStart(64,'0'),display_captions:clone(body.captions)};value=saved;
  }else if(route.includes('/finishing'))value=saved;
  else {res.writeHead(500);return res.end(JSON.stringify({detail:'Unmocked route '+route}));}
  res.writeHead(200,{'Content-Type':'application/json'});return res.end(JSON.stringify(value));
 }
 if(url.pathname.startsWith('/static/'))file=path.join(root,path.basename(url.pathname));
 else if(url.pathname.startsWith('/fixture-media/'))file=path.join(artifacts,path.basename(url.pathname));
 else if(url.pathname.includes('/packaging/overlay')){
  const pkg=saved.packaging,pose=pkg.placements?.images||{x:.05,y:820/1280,scale:1};
  const src=fs.readFileSync(path.join(artifacts,pkg.image_variants?.[imageId]==='cutout'?'cutout.png':'original.png')).toString('base64');
  const markup=`<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="720" height="1280"><g fill="#ffe056" stroke="#076acc" stroke-width="1" font-family="Leelawadee UI,sans-serif" text-anchor="middle"><text x="310" y="218" font-size="36">กดสั่งซื้อเลย</text><text x="310" y="278" font-size="36">ส่วนลด 50 บาท</text><text x="450" y="876" font-size="26">ซื้อ 2 ขวด ถูกกว่าเดิม</text></g><image x="${pose.x*720}" y="${pose.y*1280}" width="${130*pose.scale}" height="${180*pose.scale}" href="data:image/png;base64,${src}"/></svg>`;
  res.writeHead(200,{'Content-Type':'image/svg+xml'});return res.end(markup);
 }
 else if(url.pathname.endsWith('.js'))file=path.join(root,path.basename(url.pathname));
 else if(url.pathname==='/'){
  res.writeHead(200,{'Content-Type':'text/html'});return res.end(`<!doctype html><html lang="zh"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/static/style.css"><link rel="stylesheet" href="/static/app-shell-v2.css"><style>body{display:block;background:#f7f9fd}#main{padding:24px;width:100%;max-width:1440px;box-sizing:border-box;margin:auto}*,*::before,*::after{box-sizing:border-box}@media(max-width:740px){#main{padding:12px}}</style></head><body><main id="main"></main><script type="module">
  import {mountFinishing} from '/finishing-workspace.js';
  const api=async(route,method='GET',body)=>{const response=await fetch('/fixture-api',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({route,method,body})});if(!response.ok)throw Error('Fixture request failed');return response.json();};
  window.mountDone=false;
  await mountFinishing({root:document.getElementById('main'),api,esc:value=>String(value??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('"','&quot;'),navigate:()=>{},isCurrent:()=>true,setBeforeNavigate:fn=>{window.testGuard=fn;return ()=>{};}},{product_id:'fixture-product'},'fixture-production','captions');
  window.mountDone=true;
  </script></body></html>`);
 } else {res.writeHead(404);return res.end();}
 if(!fs.existsSync(file)){res.writeHead(404);return res.end();}
 const data=fs.readFileSync(file),type=file.endsWith('.js')?'text/javascript':file.endsWith('.css')?'text/css':file.endsWith('.mp4')?'video/mp4':file.endsWith('.wav')?'audio/wav':'image/png';
 const range=req.headers.range?.match(/bytes=(\d+)-(\d*)/);
 if(range){const start=Number(range[1]),end=Math.min(data.length-1,range[2]?Number(range[2]):data.length-1);res.writeHead(206,{'Content-Type':type,'Accept-Ranges':'bytes','Content-Range':`bytes ${start}-${end}/${data.length}`,'Content-Length':end-start+1});return res.end(data.subarray(start,end+1));}
 res.writeHead(200,{'Content-Type':type,'Content-Length':data.length,'Accept-Ranges':'bytes'});res.end(data);
});
(async()=>{
 await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
 const browser=await chromium.launch({headless:true,executablePath:'C:/Program Files/Google/Chrome/Application/chrome.exe',args:['--autoplay-policy=no-user-gesture-required']});
 try{
  const page=await browser.newPage({viewport:{width:1440,height:1100}});page.setDefaultTimeout(15000);const errors=[],externalRequests=[];page.on('pageerror',error=>errors.push(error.message));page.on('request',request=>{if(/^https?:/.test(request.url())&&new URL(request.url()).host!=='127.0.0.1:'+server.address().port)externalRequests.push(request.url());});page.on('dialog',dialog=>dialog.accept());
  await page.goto('http://127.0.0.1:'+server.address().port+'/');await page.waitForFunction(()=>window.mountDone&&document.querySelector('#finish-caption').textContent);await page.waitForTimeout(100);
  const draft=()=>page.evaluate(()=>JSON.parse(sessionStorage.getItem('finishing-draft:fixture-production'))?.model);
  await page.locator('#finish-wrap-all').click();await page.waitForFunction(()=>document.querySelector('#finish-message').textContent.includes('换行已加入草稿'));
  let current=await draft();assert.deepEqual(current.captions.map(x=>[x.start,x.end]),captions.map(x=>[x.start,x.end]));assert.equal(current.captions.filter(x=>x.text.includes('\n')).length,2);assert.equal(current.captions[2].text,captions[2].text);assert.equal(savedBodies.length,0);assert.equal(await page.locator('[data-wrap-cue]').count(),1);
  assert.equal(await page.locator('#finish-layout-handles').isVisible(),true);
  await page.locator('[data-wrap-cue]').click();assert.match(await page.locator('#finish-inspector h3').innerText(),/S003/);
  await page.locator('#finish-segment').selectOption('0');
  const handle=page.locator('[data-layout-drag="captions"]');await handle.waitFor({state:'visible'});const box=await handle.boundingBox();
  await page.mouse.move(box.x+box.width/2,box.y+box.height/2);await page.mouse.down();await page.mouse.move(box.x+box.width/2+10,box.y+box.height/2+18,{steps:3});await page.mouse.up();
  current=await draft();assert.ok(current.style.margin_v<480,'drag should move subtitle down');assert.notEqual(current.style.margin_l,50);
  await page.locator('#finish-save').click();await page.waitForFunction(()=>document.querySelector('#finish-save-state').textContent==='已保存');assert.equal(await page.locator('#finish-layout-handles').isVisible(),true);assert.equal(savedBodies.length,1);
  await page.locator('[data-tab="packaging"]').click();await page.locator('#finish-packaging-seek').click();
  await page.locator('[data-layout-field="x"]').fill('10');await page.locator('[data-layout-field="x"]').press('Tab');
  await page.locator('[data-layout-field="y"]').fill('60');await page.locator('[data-layout-field="y"]').press('Tab');
  await page.locator('[data-layout-field="scale"]').fill('80');await page.locator('[data-layout-field="scale"]').press('Tab');
  current=await draft();assert.deepEqual(current.packaging.placements.images,{x:.1,y:.6,scale:.8});
  await page.locator('#finish-product-cutout').click();await page.waitForFunction(()=>document.querySelector('#finish-message').textContent.includes('透明商品图草稿'));current=await draft();assert.equal(current.packaging.image_variants[imageId],'cutout');assert.ok((await page.locator('.finish-image-choice img').getAttribute('src')).includes('cutout.png'));
  await page.locator('[data-product-image]').uncheck();current=await draft();assert.equal(current.packaging.image_ids.length,0);assert.equal(Object.keys(current.packaging.image_variants||{}).length,0);
  await page.locator('[data-product-image]').check();await page.locator('#finish-product-cutout').click();await page.waitForFunction(()=>document.querySelector('#finish-message').textContent.includes('透明商品图草稿'));
  const guardResult=await page.evaluate(()=>{const original=window.confirm;window.confirm=()=>false;const value=window.testGuard();window.confirm=original;return value;});assert.equal(guardResult,false);assert.ok(await draft());
  await page.reload();await page.waitForFunction(()=>window.mountDone);assert.match(await page.locator('#finish-save-state').innerText(),/未保存/);await page.locator('[data-tab="packaging"]').click();assert.equal(await page.locator('[data-layout-field="x"]').inputValue(),'10.0');assert.equal(await page.locator('[data-layout-field="scale"]').inputValue(),'80');
  await page.locator('#finish-save').click();await page.waitForFunction(()=>document.querySelector('#finish-save-state').textContent==='已保存');assert.equal(await draft(),undefined);assert.equal(savedBodies.length,2);assert.equal(savedBodies[1].packaging.image_variants[imageId],'cutout');
  await page.reload();await page.waitForFunction(()=>window.mountDone);await page.locator('[data-tab="packaging"]').click();assert.equal(await page.locator('[data-layout-field="x"]').inputValue(),'10.0');await page.locator('#finish-packaging-seek').click();
  await page.screenshot({path:path.join(artifacts,'desktop-packaging.png'),fullPage:true});
  await page.locator('[data-tab="captions"]').click();await page.locator('#finish-wrap-all').click();await page.waitForFunction(()=>document.querySelector('#finish-message').textContent.includes('换行已加入草稿'));await page.screenshot({path:path.join(artifacts,'desktop-captions.png'),fullPage:true});
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>window.innerWidth+1),false,'desktop horizontal overflow');
  await page.setViewportSize({width:390,height:844});await page.waitForTimeout(100);await page.screenshot({path:path.join(artifacts,'mobile-captions.png'),fullPage:true});
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>window.innerWidth+1),false,'narrow horizontal overflow');
  await page.setViewportSize({width:1440,height:1100});
  await page.locator('#finish-segment').selectOption('1');
  await page.evaluate(()=>{const scrub=document.querySelector('#finish-scrub');scrub.value='6';scrub.dispatchEvent(new Event('input',{bubbles:true}));const field=document.querySelector('#finish-text');const at=field.value.indexOf('\n');field.setSelectionRange(at,at);});
  await page.locator('#finish-split').click();
  current=await draft();assert.equal(current.captions.length,4);assert.equal(await page.locator('[data-wrap-cue]').count(),0,'split invalidates stale report indexes');
  await page.locator('#finish-merge').click();current=await draft();assert.equal(current.captions.length,3);assert.equal(savedBodies.length,2,'split and merge remain local drafts');
  assert.deepEqual(errors,[]);assert.deepEqual(externalRequests,[]);
  fs.writeFileSync(path.join(artifacts,'result.json'),JSON.stringify({passed:true,assertions:['batch reflow preserves times and long original','single long-cue review target','save restores drag handle','drag changes caption margins','numeric packaging placement and scale','cutout selection and deselect prune','dirty navigation guard and reload draft','saved layout persists after reload','desktop and narrow no overflow','split and merge invalidate stale report indexes','no pageerror'],saved_requests:savedBodies.length,external_requests:externalRequests.length},null,2));
  console.log('PASS finishing fixes UI: '+artifacts);
 }finally{await browser.close();server.close();}
})().catch(error=>{console.error(error);console.error('Artifacts: '+artifacts);server.close();process.exitCode=1;});
