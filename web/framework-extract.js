const stages=[['queued','接收视频'],['transcribing','提取原文'],['translating','整理文案'],['ready','三列全文']];
export async function renderExtract(ctx,product,id){
  const {root,api,esc,navigate,isCurrent}=ctx;
  const back='products/source/'+encodeURIComponent(product.product_id),base=back+'/extract';
  const query='?'+new URLSearchParams({product_id:product.product_id});
  const endpoint=id?'/browser/intake/'+id:'';
  const alive=()=>isCurrent()&&root.isConnected;
  const title=`<nav class="product-breadcrumb"><button id="extract-back" type="button">← ${esc(product.name)}框架库</button><span>/ 视频提取框架</span></nav><div class="page-head"><div><div class="eyebrow">VIDEO TO FRAMEWORK · 第一步</div><h1>把对标视频变成可复用脚本</h1><p>${esc(product.name)} · 保留原文，对照中文，生成泰文口播稿</p></div></div>`;
  let state=null;
  function message(text,error=false){const el=root.querySelector('#extract-message');if(el){el.textContent=text;el.classList.toggle('error-text',error);}}
  function wireBack(){root.querySelector('#extract-back').onclick=()=>navigate(back);}
  function paint(html){if(!alive())return;root.innerHTML=title+html+'<p id="extract-message" role="status" aria-live="polite"></p>';wireBack();}
  if(!id){
    paint(`<div class="notice">支持 5 分钟（300 秒）以内、500 MB 以内的口播视频。自动识别源语言；没有原音、方言或配乐遮挡时，需要人工补充校对。</div><form id="intake-form" class="panel intake-form"><label>视频来源<select id="intake-kind"><option value="upload">上传视频文件</option><option value="local">本机视频路径</option><option value="url">视频分享链接</option></select></label><label id="file-field">选择原视频<input id="intake-file" type="file" accept="video/*,.mkv,.avi"></label><label id="value-field" hidden><span id="value-label">视频路径</span><input id="intake-value" maxlength="2000" placeholder="C:\\…\\视频.mp4"></label><p id="source-help" class="muted">视频只用于提取与对照，不改动你的原文件。</p><button class="primary" type="submit">开始提取框架</button></form><section class="panel"><h2>这个产品的提取记录</h2><div id="intake-history">正在读取…</div></section>`);
    const kind=root.querySelector('#intake-kind');
    kind.onchange=()=>{const url=kind.value==='url';root.querySelector('#file-field').hidden=kind.value!=='upload';root.querySelector('#value-field').hidden=kind.value==='upload';root.querySelector('#value-label').textContent=url?'视频分享链接':'本机视频路径';root.querySelector('#intake-value').placeholder=url?'https://…':'C:\\…\\视频.mp4';root.querySelector('#source-help').textContent=url?'支持抖音、TikTok、小红书、快手、YouTube 等平台链接；平台限制导致获取失败时，可上传原视频。':'视频只用于提取与对照，不改动你的原文件。';};
    root.querySelector('#intake-form').onsubmit=async e=>{
      e.preventDefault();const form=e.currentTarget,submit=form.querySelector('button');const inputKind=kind.value;submit.disabled=true;
      try{
        const file=root.querySelector('#intake-file').files[0];
        if(inputKind==='upload'&&!file)throw Error('请先选择视频文件');
        if(file&&file.size>500*1024*1024&&inputKind==='upload')throw Error('文件超过 500 MB');
        message(inputKind==='upload'?'正在上传视频…':'正在创建提取任务…');
        const job=await api('/browser/intake','POST',{product_id:product.product_id,kind:inputKind,value:root.querySelector('#intake-value').value.trim(),name:inputKind==='upload'?file?.name||'':'',size:inputKind==='upload'?file?.size||0:0});
        if(inputKind==='upload'){
          for(let offset=0;offset<file.size;offset+=768*1024){
            const response=await fetch('/api/browser/intake/'+job.id+'/chunk'+query+'&offset='+offset,{method:'POST',headers:{'X-Workbench':'1','Content-Type':'application/octet-stream'},body:file.slice(offset,offset+768*1024)});
            if(!response.ok){const error=await response.json();throw Error(error.detail||'上传中断，请重新选择文件');}
            message('上传视频 '+Math.min(100,Math.round((offset+768*1024)/file.size*100))+'%');
          }
          await api('/browser/intake/'+job.id+'/finish'+query,'POST',{});
        }
        if(alive())navigate(base+'/'+job.id);
      }catch(error){message(error.message,true);submit.disabled=false;}
    };
    try{
      const data=await api('/browser/intake'+query);if(!alive())return;
      root.querySelector('#intake-history').innerHTML=data.items.length?data.items.map(item=>`<button type="button" class="intake-history" data-intake="${esc(item.id)}"><strong>${esc(item.name)}</strong><span>${esc(item.message||item.status)}</span><small>${new Date(item.updated*1000).toLocaleString('zh-CN')}</small></button>`).join(''):'<p class="muted">还没有提取记录。上传第一条对标视频后，结果会保存在这里。</p>';
      root.querySelectorAll('[data-intake]').forEach(el=>el.onclick=()=>navigate(base+'/'+el.dataset.intake));
    }catch(error){message(error.message,true);}return;
  }
  async function draw(){
    if(state.status==='ready'){const module=await import('/static/copy-editor.js');if(alive())await module.renderCopy(ctx,product,id,state);return;}
    const currentStage=state.status==='failed'?(state.failure_stage||state.history?.at(-1)?.stage):state.status;
    const index=currentStage==='ready'?3:currentStage==='translating'?2:currentStage==='transcribing'?1:0;
    const progress=`<ol class="intake-steps" aria-label="提取进度">${stages.map(([key,label],i)=>`<li class="${i<index?'done':i===index?'current':''}" ${i===index?'aria-current="step"':''}>${i+1}. ${label}</li>`).join('')}</ol>`;
    if(state.status!=='ready'){
      paint(progress+`<section class="panel"><h2>${esc(state.name)}</h2><p role="status">${esc(state.message)}</p>${state.status==='failed'?'<button id="intake-retry" class="primary">从失败步骤继续</button>':state.status==='uploading'?'<p>文件尚未上传完整，请返回提取入口重新选择文件。</p>':'<p class="muted">可以离开页面，后台会继续；返回这个产品的提取记录可查看结果。</p>'}<button id="intake-list">返回提取记录</button></section>${state.raw_rows?`<details class="panel"><summary>已提取原文 · ${state.raw_rows.length} 行</summary><p class="intake-raw">${esc(state.raw_rows.map(s=>s.text).join('\n'))}</p></details>`:''}`);
      root.querySelector('#intake-list').onclick=()=>navigate(base);
      if(state.status==='failed')root.querySelector('#intake-retry').onclick=async e=>{e.target.disabled=true;try{state=await api(endpoint+'/retry'+query,'POST',{});draw();poll();}catch(error){message(error.message,true);e.target.disabled=false;}};
      return;
    }
  }

  async function poll(){
    if(!alive())return;
    try{state=await api(endpoint+query);if(!alive())return;await draw();if(!['ready','failed','uploading'].includes(state.status))setTimeout(poll,2000);}
    catch(error){message(error.message+'；稍后自动重试。',true);if(alive())setTimeout(poll,5000);}
  }
  paint('<section class="panel">正在读取提取结果…</section>');
  try{state=await api(endpoint+query);if(!alive())return;

    await draw();if(!['ready','failed','uploading'].includes(state.status))setTimeout(poll,2000);
  }catch(error){message(error.message,true);}
}
