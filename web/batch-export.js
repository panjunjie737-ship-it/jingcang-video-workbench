export function renderExportPanel(ctx){
 const {root,api,esc,base,query,alive,batch,note}=ctx;let state=null,stopped=false,timer=null,working=false;
 const active=()=>!stopped&&alive();
 function draw(){
  if(!active())return;const el=root.querySelector('#batch-export');if(!el)return;
  const busy=['running','cancelling'].includes(state?.status),outputs=state?.outputs||[];
  el.innerHTML=`<h3>批量导出画面检查片</h3><p>自动把每套镜头拼接成720×1280、30帧的MP4，并去除素材原声。同一片段复用转码缓存，不变速、不循环凑长度。此入口仅导出静音画面检查片，不包含口播和字幕。</p><p role="status">${esc(state?.message||'正在读取导出状态…')}${busy?` · 片段 ${state.clips_done||0}/${state.clips_total||0} · 视频 ${state.done}/${state.total}`:''}</p>${state?.stale?'<p class="error-text">素材安排已变化，这批文件仅供历史核对。</p>':''}<div class="actions"><button id="start-batch-export" ${!state||busy||working||batch.stale||!batch.variants.length||state.status==='ready'?'disabled':''}>${['failed','cancelled'].includes(state?.status)?'重试导出（复用缓存）':`导出全部 ${batch.actual_count} 条检查片`}</button><button id="cancel-batch-export" ${!busy||state.status==='cancelling'?'disabled':''}>停止导出</button><button id="refresh-batch-export">刷新</button>${state?.status==='ready'?`<a href="/api${base}/render/files/picture-checks.zip${query}" download>下载整批 ZIP</a><a href="/api${base}/render/files/manifest.json${query}" download>导出检查片时间轴</a>`:''}</div><div id="export-list">${outputs.map(o=>`<p>${esc(o.id)} · ${o.duration.toFixed(2)}秒 · ${(o.bytes/1024/1024).toFixed(1)}MB <button data-export-play="${esc(o.name)}">播放检查片</button> <a href="/api${base}/render/files/${o.name}${query}" download="${o.name}">下载 MP4</a></p>`).join('')}</div><div id="export-preview"></div>`;
  el.querySelector('#start-batch-export').onclick=async()=>{working=true;draw();try{state=await api(base+'/render'+query,'POST');draw();poll();}catch(e){note(e.message,true);}finally{working=false;draw();}};
  el.querySelector('#cancel-batch-export').onclick=async()=>{try{state=await api(base+'/render/cancel'+query,'POST');draw();poll();}catch(e){note(e.message,true);}};
  el.querySelector('#refresh-batch-export').onclick=load;
  el.querySelectorAll('[data-export-play]').forEach(button=>button.onclick=()=>{root.querySelectorAll('video').forEach(v=>v.pause());el.querySelector('#export-preview').innerHTML=`<p>静音画面检查片 · 未配新口播</p><video controls playsinline preload="metadata" src="/api${base}/render/files/${button.dataset.exportPlay}${query}" class="export-video"></video>`;el.querySelector('video').play().catch(()=>note('请点击视频播放。'));});
 }
 function poll(){clearTimeout(timer);if(active()&&['running','cancelling'].includes(state?.status))timer=setTimeout(load,2000);}
 async function load(){try{state=await api(base+'/render'+query);if(active()){draw();poll();}}catch(e){if(active())note(e.message,true);}}
 load();return {stop(){stopped=true;clearTimeout(timer);}};
}
