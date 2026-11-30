import {mountVoicedBatches} from '/static/voiced-batches.js';
import {renderExportPanel} from '/static/batch-export.js';
import {playRange} from '/static/range-player.js';
export async function renderBatches(ctx,product,identifier){
  const {root,api,esc,navigate,isCurrent}=ctx,enc=encodeURIComponent;
  const base='/browser/production/'+enc(identifier),query='?product_id='+enc(product.product_id),back='products/source/'+enc(product.product_id)+'/production/'+enc(identifier)+'/materials';
  let material,materialError='';
  try{material=await api(base+'/materials'+query);}catch(e){if(e.status!==409)throw e;materialError=e.message;material={name:'历史框架方案',slots:[],revision:'已变化'};}
  let exportPanel=null,voicedPanel=null;
  let history=await api(base+'/batches'+query),batch=null,variant=0,shot=0,playing=false,loading=false;
  const alive=()=>isCurrent()&&root.isConnected;
  if(history.items.length)batch=await api(base+'/batches/'+history.items[0].id+query);
  function note(value,error=false){if(!alive())return;const el=root.querySelector('#batch-message');el.textContent=value;el.classList.toggle('error-text',error);}
  function draw(){
    if(!alive())return;playing=false;voicedPanel?.stop();exportPanel?.stop();
    root.innerHTML=`<nav class="product-breadcrumb"><button id="batch-back">← 返回分镜素材</button><span>/ 批量混剪与导出</span></nav><div class="page-head"><div><h1>${esc(product.name)} · 批量混剪与导出</h1><p>${esc(material.name)} · ${material.slots.length} 段</p></div><span class="badge warning">内部检查 · 尚待核对</span></div>
    <section id="voiced-batches" class="panel workflow-current-result"></section><details class="workflow-history"><summary>历史静音检查片与方案 · ${history.items.length} 个批次</summary><div class="notice"><strong>历史画面检查，未按当前口播时轴对齐</strong><p>这里保留早期静音方案。画面合计时长不代表当前母版时长，不能作为当前母版或合格成片的验收结果。展开后可查看原有记录与文件。</p></div>
    <section class="panel" hidden><h2>旧版静音组合工具</h2><form id="batch-form" class="actions batch-settings"><label>方案数量<input name="count" type="number" min="1" max="100" value="12" required></label><label>至少替换镜头比例<select name="difference"><option value="0.4">40%</option><option value="0.6">60%</option><option value="0.8">80%</option><option value="1">100%</option></select></label><label>单一来源最多占比<select name="share"><option value="0.4">40%</option><option value="0.3">30%</option><option value="0.5">50%</option><option value="1">不限</option></select></label><label>镜头最短秒数<input name="minimumSeconds" type="number" min="0" max="30" step="0.1" value="${batch?.options.minimum_clip_seconds??1}" required></label><label>组合编号<input name="seed" type="number" min="0" max="2147483647" value="1" required></label><label>相邻镜头来源<select name="adjacent"><option value="strict" ${batch?.options.avoid_adjacent_source!==false?'selected':''}>必须不同来源</option><option value="story" ${batch?.options.avoid_adjacent_source===false?'selected':''}>允许同来源连续剧情</option></select></label><button class="primary">生成并保存方案</button></form><p class="muted">同一方案不重复使用同内容或同源重叠片段，连续剧情可允许同来源相邻，仍禁止同内容、重叠片段和已检出的近似画面重复。短于所设秒数的选用区间不会进入本批组合，原候选仍保留。两套方案单纯调换镜头顺序，不计作替换。最多生成100套排列方案，凑不足会如实显示。</p></section>
    <p id="batch-message" role="status" class="voice-feedback"></p><section class="panel"><div class="panel-head"><h2>历史静音批次</h2><label>选择批次<select id="batch-history"><option value="">请选择</option>${history.items.map(h=>`<option value="${h.id}" ${batch?.id===h.id?'selected':''}>${esc(h.created)} · ${h.actual_count}/${h.requested_count} 套 · 素材 v${h.material_revision}</option>`).join('')}</select></label></div><div id="batch-results"></div></section></details>`;
    root.querySelector('#batch-back').onclick=()=>navigate(back);
    voicedPanel=mountVoicedBatches({host:root.querySelector('#voiced-batches'),api,esc,base,query,material,navigate,back});
    if(materialError){root.querySelectorAll('#batch-form input,#batch-form select,#batch-form button').forEach(el=>el.disabled=true);note(materialError+'；可在下面查看历史方案，或返回产品框架库打开最新版本。',true);}
    root.querySelector('#batch-form').onsubmit=async e=>{e.preventDefault();if(loading)return;loading=true;playing=false;root.querySelector('video')?.pause();const fields=[...e.currentTarget.elements],data=new FormData(e.currentTarget);fields.forEach(el=>el.disabled=true);root.querySelector('#batch-history').disabled=true;note('正在检查镜头重复、来源分布和方案差异…');
      try{const result=await api(base+'/batches'+query,'POST',{revision:material.revision,count:Number(data.get('count')),seed:Number(data.get('seed')),minimum_clip_seconds:Number(data.get('minimumSeconds')),minimum_difference:Number(data.get('difference')),max_source_share:Number(data.get('share')),avoid_adjacent_source:data.get('adjacent')==='strict'});history=await api(base+'/batches'+query);batch=result;variant=0;draw();note(`已保存 ${result.actual_count}/${result.requested_count} 套组合方案。${result.actual_count?'可逐套预览镜头顺序。':'请增加候选来源或调整来源占比后再试。'}`);}
      catch(e){note(e.message,true);}finally{loading=false;fields.forEach(el=>{if(el.isConnected)el.disabled=false;});if(alive())root.querySelector('#batch-history').disabled=false;}};
    root.querySelector('#batch-history').onchange=async e=>{if(!e.target.value)return;try{batch=await api(base+'/batches/'+e.target.value+query);variant=0;drawResults();}catch(e){note(e.message,true);}};
    drawResults();
  }
  function drawResults(){
    playing=false;exportPanel?.stop();if(!alive())return;const container=root.querySelector('#batch-results');
    if(!batch){container.innerHTML='<p class="muted">尚无历史静音方案。当前制作请使用上方有声流程。</p>';return;}
    container.innerHTML=`<div class="notice ${batch.stale?'error-text':''}"><strong>${batch.stale?'历史静音方案 · 版本已过期':'历史静音检查方案 · 未对齐当前口播'}</strong>${batch.warnings.map(w=>`<p>${esc(w)}</p>`).join('')}</div><div class="actions"><span>${batch.actual_count}/${batch.requested_count} 套 · ${batch.minimum_changed_shots==null?'仅1套或无方案，无法计算两两差异':`两两至少更换 ${batch.minimum_changed_shots}/${batch.slots.length} 个镜头（${Math.round(batch.minimum_difference_actual*100)}%）`}</span><a href="/api${base}/batches/${batch.id}/export${query}" download>下载历史方案 JSON</a></div><p class="muted">${esc(batch.difference_scope)}</p><p>画面指纹覆盖 ${batch.visual_fingerprinted_candidates??0}/${batch.candidate_count??Object.keys(batch.assets).length} 个候选；这是抽样帧近似检查，不能替代完整画面审核。</p>
    <div id="batch-export" class="panel"></div>${batch.variants.length?`<div class="batch-layout"><div><label>选择方案<select id="variant-select">${batch.variants.map((v,i)=>`<option value="${i}" ${variant===i?'selected':''}>${v.id} · ${v.source_count} 个来源 · 选定画面合计 ${v.footage_seconds.toFixed(1)} 秒</option>`).join('')}</select></label><div class="batch-player"><video id="batch-video" controls muted playsinline preload="none"></video><p id="batch-caption"></p><div class="actions"><button id="play-batch" ${batch.stale?'disabled':''}>静音预览整套顺序</button><button id="stop-batch">停止</button></div><p class="muted">播放选定镜头区间，不代表最终视频时长。字幕栏显示文案对照，不是已对齐字幕。</p></div></div><div id="batch-shots" class="batch-shots"></div></div>`:'<p>本次约束下没有生成完整方案。不会用重复方案补足数量。</p>'}`;
    exportPanel=renderExportPanel({root,api,esc,base:base+'/batches/'+batch.id,query,alive,batch,note});
    if(!batch.variants.length)return;
    root.querySelector('#variant-select').onchange=e=>{variant=Number(e.target.value);shot=0;drawResults();};
    root.querySelector('#play-batch').onclick=()=>{playing=true;shot=0;playShot();};
    root.querySelector('#stop-batch').onclick=()=>{playing=false;root.querySelector('#batch-video').pause();};

    drawShots();
  }
  function drawShots(){const current=batch.variants[variant];root.querySelector('#batch-shots').innerHTML=current.asset_ids.map((id,i)=>{const a=batch.assets[id],s=batch.slots[i];return `<button class="batch-shot ${playing&&shot===i?'selected':''}" data-shot="${i}" ${batch.stale?'disabled':''}><img src="/api/media/${id}/thumbnail" alt="${s.id}候选镜头" loading="lazy"><span><strong>${s.id} · ${esc(s.speaker)} · ${esc(a.category)}</strong><span>${esc(s.zh)}</span><small>${(current.clips?.[i]?.duration??a.actual_duration).toFixed(2)} 秒${current.clips?.[i]?.custom?` · 镜头内 ${current.clips[i].start.toFixed(2)}–${current.clips[i].end.toFixed(2)}`:''} · ${a.status==='approved'?'素材审核已通过':'素材待审核'} · 来源 ${esc(a.source_name||a.source_id.slice(0,8))}</small></span></button>`;}).join('');root.querySelectorAll('[data-shot]').forEach(b=>b.onclick=()=>{playing=false;shot=Number(b.dataset.shot);playShot();});}
  function playShot(){if(!alive()||batch.stale)return;const current=batch.variants[variant],id=current.asset_ids[shot],slot=batch.slots[shot],video=root.querySelector('#batch-video'),range=current.clips?.[shot]||{};video.muted=true;
    playRange(video,'/api/media/'+id,range,()=>{if(playing&&shot+1<batch.slots.length){shot++;playShot();}else{playing=false;note('选定画面顺序预览结束；尚未与真实口播对齐。');}},message=>{playing=false;note(message,true);});
    root.querySelector('#batch-caption').textContent=`${current.id} / ${slot.id} · ${slot.zh}${range.custom?` · 镜头内 ${range.start.toFixed(2)}–${range.end.toFixed(2)}秒`:''}`;drawShots();}

  draw();
}

