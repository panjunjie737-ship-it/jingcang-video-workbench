export function batchGenerationContext(audio,master,finish){
  const bound=master?.batch_generation?.requires_master_binding===true;
  const axis=bound?master?.master_audio:audio;
  const validHash=value=>typeof value==='string'&&/^[a-f0-9]{64}$/.test(value);
  let reason=master?.batch_generation?.reason||(master?.batch_generation?.blocked===false?'当前母版规则已就绪，可生成组合。':'正在核对母版策略…');
  let ready=Boolean(audio?.ready&&axis?.ready&&master?.batch_generation?.blocked===false);
  const binding={audio_signature:audio?.signature};
  if(bound){
    binding.master_signature=axis?.signature;
    binding.picture_signature=master?.picture_plan?.signature;
    binding.finishing_signature=finish?.saved?finish.signature:null;
    if(!validHash(binding.audio_signature)||!validHash(binding.master_signature)||!validHash(binding.picture_signature)){
      ready=false;reason='完整母版版本尚未就绪，请刷新母版与批次。';
    }else if(!finish||finish.error||finish.stale||finish.needs_review||(finish.saved&&!validHash(finish.signature))){
      ready=false;reason=finish?.error||'字幕、配乐或包装需要重新核对保存后再批量生成。';
    }else if(finish.saved&&(finish.binding?.master_signature!==axis.signature||finish.current_binding?.master_signature!==axis.signature)){
      ready=false;reason='字幕与声音设置尚未对应当前母版，请重新核对。';
    }
  }
  return{bound,ready,reason,binding,duration:axis?.duration,slotCount:audio?.slots?.length||0};
}

export function mountVoicedBatches({host,api,esc,base,query,material,navigate,back}){
  let audio=null,master=null,finish=null,history=[],batch=null,state=null,stopped=false,timer=null,working=false;
  const active=()=>!stopped&&host.isConnected, enc=encodeURIComponent;
  const generation=()=>batchGenerationContext(audio,master,finish);
  const canGenerate=()=>generation().ready;
  const endpoint=base+'/voiced-batches', seconds=n=>Number(n||0).toFixed(2)+'秒';
  const report=(text,error=false)=>{if(active()){const p=host.querySelector('[data-voiced-message]');p.textContent=text;p.classList.toggle('error-text',error);}};
  const files=name=>'/api'+endpoint+'/'+batch.id+'/render/files/'+enc(name)+query;
  function draw(){
    if(!active())return;
    host.innerHTML=`<h2>有声组合与内部检查片</h2><p>${audio?.ready?`${generation().bound?'完整母版':'当前口播'} ${seconds(generation().duration)} · ${generation().slotCount} 段口播 · 素材安排 v${material.revision}。${generation().bound?'每套保留剧情与无台词动作，复用当前已保存字幕、配乐和包装。':'请以对应口播版本和母版策略核对每套画面。'}`:esc(audio?.message||'正在读取口播…')}</p>
    <div class="notice" role="status">${esc(generation().reason)}</div><div class="actions workflow-mode-link"><button data-open-master>查看视频母版</button><button data-open-policy>查看锁定与替换</button></div><form data-voiced-form class="actions batch-settings"><label>视频数量<input name="count" type="number" min="1" max="100" value="3" required></label><label>至少替换镜头<select name="difference"><option value="0.4">40%</option><option value="0.6">60%</option><option value="0.8">80%</option><option value="1">100%</option></select></label><label>单一来源最多占比<select name="share"><option value="0.4">40%</option><option value="0.5">50%</option><option value="1">不限</option></select></label><label>镜头最短秒数<input name="minimum" type="number" min="0.1" max="30" step="0.1" value="1" required></label><label>组合编号<input name="seed" type="number" min="0" max="2147483647" value="1" required></label><label>相邻镜头来源<select name="adjacent"><option value="story">允许同来源连续剧情</option><option value="strict">必须不同来源</option></select></label><button class="primary" ${!canGenerate()||working?'disabled':''}>生成有声组合</button></form>
    <p class="muted">音轨只生成一次，每套复用。不循环、不慢放镜头凑时长；缺素材会显示具体段落。内部镜头差异要求不代表平台审核结果。</p><p data-voiced-message role="status"></p>
    <div class="actions"><label>有声批次<select data-voiced-history><option value="">请选择</option>${history.map(h=>`<option value="${h.id}" ${batch?.id===h.id?'selected':''}>${esc(h.created)} · ${h.actual_count}/${h.requested_count}套 · ${seconds(h.audio_duration)}</option>`).join('')}</select></label><button data-voiced-refresh ${working?'disabled':''}>刷新口播与批次</button><button data-voiced-materials>查看或补充素材</button></div><div data-voiced-result></div>`;
    const productionRoute=back.replace(/\/materials$/,'');
    host.querySelector('[data-open-master]').onclick=()=>navigate(productionRoute+'/master');
    host.querySelector('[data-open-policy]').onclick=()=>navigate(productionRoute+'/policy');
    host.querySelector('[data-voiced-materials]').onclick=()=>navigate(back);
    host.querySelector('[data-voiced-refresh]').onclick=load;
    host.querySelector('[data-voiced-history]').onchange=async e=>{if(!e.target.value)return;clearTimeout(timer);try{batch=await api(endpoint+'/'+e.target.value+query);state=null;drawResult();await loadRender();}catch(e){report(e.message,true);}};
    host.querySelector('[data-voiced-form]').onsubmit=async event=>{
      event.preventDefault();if(working||!canGenerate())return;const form=event.currentTarget,data=new FormData(form);working=true;
      [...form.elements].forEach(e=>e.disabled=true);host.querySelector('[data-voiced-history]').disabled=true;host.querySelector('[data-voiced-refresh]').disabled=true;
      report('正在按真实音轨检查时长、镜头占用和多套差异…');
      try{batch=await api(endpoint+query,'POST',{revision:material.revision,...generation().binding,count:Number(data.get('count')),seed:Number(data.get('seed')),minimum_clip_seconds:Number(data.get('minimum')),minimum_difference:Number(data.get('difference')),max_source_share:Number(data.get('share')),avoid_adjacent_source:data.get('adjacent')==='strict'});history=(await api(endpoint+query)).items;state=null;working=false;draw();await loadRender();report(batch.actual_count?`已保存 ${batch.actual_count}/${batch.requested_count} 套按口播时长匹配的组合，可继续批量导出。`:'当前候选尚不能组成完整视频，请查看下面逐段缺口。',!batch.actual_count);}
      catch(e){report(e.message,true);}finally{working=false;if(active()){[...form.elements].forEach(e=>e.disabled=false);host.querySelector('[data-voiced-form] button').disabled=!canGenerate();host.querySelector('[data-voiced-history]').disabled=false;host.querySelector('[data-voiced-refresh]').disabled=false;}}
    };
    drawResult();
  }
  function drawResult(){
    if(!active())return;const result=host.querySelector('[data-voiced-result]');
    if(!batch){result.innerHTML='<p class="muted">还没有有声批次。生成后会保存，刷新仍可继续。</p>';return;}
    result.innerHTML=`<div class="notice ${batch.stale?'error-text':''}"><strong>${batch.stale?'历史有声检查批次 · 已过期':master?.batch_generation?.blocked?'历史有声检查批次 · 未应用当前母版策略':'有声组合 · 待检查画面'}</strong>${batch.warnings.map(w=>`<p>${esc(w)}</p>`).join('')}</div>
    <p>${batch.actual_count}/${batch.requested_count} 套 · ${batch.kind==='master_bound'?'完整母版':'口播'} ${seconds(batch.audio_duration)} · ${batch.minimum_difference_actual==null?'尚无两套可比较':`两两镜头差异至少 ${(batch.minimum_difference_actual*100).toFixed(1)}%`}${batch.minimum_frame_difference_actual==null?'':` · 全片画面差异至少 ${(batch.minimum_frame_difference_actual*100).toFixed(1)}%`}</p><p class="muted">${esc(batch.difference_scope)}</p>
    <details ${!batch.actual_count?'open':''}><summary>查看各段口播与素材容量</summary><p class="muted">${esc(batch.capacity_note)}</p><div class="audio-fit-rows">${batch.rows.map(r=>`<article><strong>${esc(r.id)} · ${esc(r.speaker)}</strong><span>口播 ${seconds(r.audio_seconds)} · ${r.candidate_count} 个候选</span><span>${r.missing_seconds_lower_bound>0?`至少还缺 ${seconds(r.missing_seconds_lower_bound)}`:r.fit_found?'本段有可用拼接；整条还需检查占用和差异':'本次未找到拼接，请补充候选或调整约束'}</span><p>${esc(r.zh)}</p></article>`).join('')}</div></details>
    <div data-voiced-render></div>`;
    drawRender();
  }
  function drawRender(){
    if(!active()||!batch)return;host.querySelectorAll('[data-voiced-form] input,[data-voiced-form] select,[data-voiced-history],[data-voiced-refresh]').forEach(e=>e.disabled=working);host.querySelector('[data-voiced-form] button').disabled=working||!canGenerate();const el=host.querySelector('[data-voiced-render]');if(!el)return;
    const busy=['running','cancelling'].includes(state?.status),outputs=state?.outputs||[];
    el.innerHTML=`<h3>有声检查片文件</h3><p>已导出的检查 MP4 包含泰语口播和泰文字幕；资料包含双语 SRT、音轨和时间轴清单。它们仍需核对剧情与品牌，不是可编辑的剪映工程。素材原声静音。</p><p role="status">${esc(state?.message||'正在读取导出状态…')}${busy?` · 片段 ${state.clips_done||0}/${state.clips_total||0} · 视频 ${state.done||0}/${state.total||0}`:''}</p><div class="actions"><button data-voiced-start ${!state||busy||working||batch.stale||!batch.actual_count||master?.batch_generation?.blocked!==false||state.status==='ready'?'disabled':''}>${['failed','cancelled'].includes(state?.status)?'重试导出（复用缓存）':`批量导出 ${batch.actual_count} 条`}</button><button data-voiced-cancel ${!busy||state?.status==='cancelling'?'disabled':''}>停止导出</button>${state?.status==='ready'?`<a href="${files('voiced-videos.zip')}" download>下载检查片与制作清单</a><a href="${files('zh.srt')}" download>中文SRT</a><a href="${files('th.srt')}" download>泰文SRT</a>`:''}</div><div>${outputs.map(o=>`<p>${esc(o.id)} · ${seconds(o.duration)} · ${(o.bytes/1048576).toFixed(1)}MB <button data-voiced-play="${esc(o.name)}">播放内部检查片</button> <a href="${files(o.name)}" download>下载MP4</a></p>`).join('')}</div><div data-voiced-preview></div>`;
    el.querySelector('[data-voiced-start]').onclick=async()=>{working=true;drawRender();try{state=await api(endpoint+'/'+batch.id+'/render'+query,'POST',{});}catch(e){report(e.message,true);}finally{working=false;drawRender();poll();}};
    el.querySelector('[data-voiced-cancel]').onclick=async()=>{try{state=await api(endpoint+'/'+batch.id+'/render/cancel'+query,'POST',{});drawRender();poll();}catch(e){report(e.message,true);}};
    el.querySelectorAll('[data-voiced-play]').forEach(button=>button.onclick=()=>{document.querySelectorAll('audio,video').forEach(v=>v.pause());el.querySelector('[data-voiced-preview]').innerHTML=`<p>内部有声检查片 · 原批次画面，剧情与品牌尚待核对</p><video class="export-video" controls playsinline preload="metadata" src="${files(button.dataset.voicedPlay)}"></video>`;el.querySelector('video').play().catch(()=>report('点击播放器播放。'));});
  }
  function poll(){clearTimeout(timer);if(active()&&['running','cancelling'].includes(state?.status))timer=setTimeout(loadRender,4000);}
  async function loadRender(){if(!batch||!active())return;const id=batch.id;try{const value=await api(endpoint+'/'+id+'/render'+query);if(!active()||batch.id!==id)return;state=value;drawRender();poll();}catch(e){report(e.message,true);}}
  async function load(){if(working)return;clearTimeout(timer);try{const [a,h,m,p,f]=await Promise.all([api(base+'/audio/timeline'+query),api(endpoint+query),api(base+'/materials'+query),api(base+'/master'+query).catch(error=>({batch_generation:{blocked:true,reason:'母版状态读取失败：'+error.message}})),api(base+'/finishing'+query).catch(error=>({error:'字幕与声音设置读取失败：'+error.message}))]);if(!active())return;audio=a;master=p;finish=f;history=h.items;material=m;batch=history.length?await api(endpoint+'/'+history[0].id+query):null;state=null;draw();await loadRender();}catch(e){if(active()){host.innerHTML='<h2>有声批量混剪</h2><p data-voiced-message role="status"></p>';report(e.message,true);}}}
  load();return{stop(){stopped=true;clearTimeout(timer);}};
}
