import {rememberWorkflowContext} from './workflow-context.js';

export const pathSteps=[
  ['source','原片与文案','核对原画面、角色和中泰文案'],
  ['voice','分段口播','逐段听处理前泰语，确认角色音色'],
  ['process','气口与倍速','对听处理前后，查看实际减掉的停顿'],
  ['alignment','音画对齐','查看对应画面、语音和局部慢放'],
  ['project','工程与验收','打开可编辑工程，完成应用内验收']
];
export function pathStep(value){return pathSteps.some(([key])=>key===value)?value:'source';}
export function pathStatus(data,key){
  const stage=data.progress?.stages?.[key];
  if(stage){
    const tone=stage.status==='complete'?'ready':stage.status==='blocked'||stage.status==='error'?'warning':'pending';
    return {text:stage.message||({ready:'已完成',warning:'需要处理',pending:'处理中'})[tone],tone};
  }
  if(data.status==='incomplete')return {text:'记录不完整 · 待恢复',tone:'warning'};
  if(!data.available)return {text:'尚未接入工程记录',tone:'pending'};
  if(data.current===false)return {text:'历史记录 · 需重新核对',tone:'warning'};
  if(key==='project')return {text:'已生成 · 待 CapCut 验收',tone:'pending'};
  return {text:({source:'已整理 · 可核对',voice:'已分段 · 可试听',process:'已处理 · 待听感核对',alignment:'已对齐 · 待画面核对'})[key],tone:'ready'};
}
export const seconds=value=>Number.isFinite(Number(value))?Number(value).toFixed(2):'—';
export function progressElapsed(stage){
  const value=stage?.elapsed_seconds;
  if(typeof value!=='number'||!Number.isFinite(value))return '未记录';
  const total=Number(value);const minutes=Math.floor(total/60);const rest=(total-minutes*60).toFixed(2).padStart(5,'0');
  return minutes?`${minutes}分${rest}秒`:`${rest}秒`;
}
export function progressHeadline(progress){
  if(!progress?.measured_full_run)return '全流程用时尚未形成连续计时';
  return `机器耗时 ${progressElapsed({elapsed_seconds:progress.machine_elapsed_seconds})} · 排队 ${progressElapsed({elapsed_seconds:progress.queue_seconds})} · ${progress.target_met?'达标':'未达标'}`;
}
export function clock(value){const n=Math.max(0,Number(value)||0);return `${String(Math.floor(n/60)).padStart(2,'0')}:${(n%60).toFixed(2).padStart(5,'0')}`;}
export function selectedRow(rows,id){return rows.find(row=>row.id===id)||rows[0]||null;}

export async function renderFrameworkPath(ctx,product,id){
  const {root,api,esc,navigate}=ctx,alive=()=>ctx.isCurrent()&&root.isConnected;
  const base=`products/source/${encodeURIComponent(product.product_id)}/production/${encodeURIComponent(id)}`;
  const params=new URLSearchParams(String(ctx.route||'').split('?')[1]||'');
  const step=pathStep(params.get('step'));
  if(!document.querySelector('link[data-framework-path-style]')){
    const link=document.createElement('link');link.rel='stylesheet';link.href='/static/framework-path.css';link.dataset.frameworkPathStyle='';document.head.append(link);
  }
  root.innerHTML='<section class="panel" role="status">正在读取这条框架的制作过程…</section>';
  let data;
  try{data=await api(`/browser/production/${encodeURIComponent(id)}/path?product_id=${encodeURIComponent(product.product_id)}`);}
  catch(error){if(alive()){root.innerHTML=`<section class="panel"><h2>制作路径暂时无法读取</h2><p class="error-text" role="alert">${esc(error.message)}</p><button data-path-retry>重新读取</button></section>`;root.querySelector('[data-path-retry]').onclick=()=>navigate(base+'/path');}return;}
  if(!alive())return;
  rememberWorkflowContext({productId:product.product_id,productName:product.name,productionId:id,frameworkName:data.name});
  const rows=data.rows||[],summary=data.summary||{},artifacts=data.artifacts||{};
  let row=selectedRow(rows,params.get('segment'));
  const goStep=key=>navigate(base+'/path?'+new URLSearchParams({step:key,...(row?{segment:row.id}:{})}));
  const button=(text,destination,primary=false)=>`<button type="button" ${primary?'class="primary"':''} data-path-nav="${esc(destination)}">${text}</button>`;
  const pair=(label,value)=>`<div><dt>${label}</dt><dd>${esc(value)}</dd></div>`;
  const stepIndex=pathSteps.findIndex(([key])=>key===step);
  const progress=data.progress;
  const progressPanel=progress?`<section class="path-live-progress" aria-labelledby="path-live-title"><header><div><p class="eyebrow">CURRENT PRODUCTION</p><h2 id="path-live-title">当前任务的真实进度</h2></div><span class="path-status ${progress.target_met===true?'ready':progress.measured_full_run?'warning':'pending'}">${esc(progressHeadline(progress))}</span></header><div class="path-progress-grid">${pathSteps.map(([key,title])=>{const stage=progress.stages?.[key]||{};const state=pathStatus(data,key);const count=Number.isFinite(stage.completed)?`${stage.completed}/${stage.total}`:Number.isFinite(stage.confirmed)?`${stage.confirmed}/${stage.total}`:'';return `<article><span class="path-status ${state.tone}">${esc(state.text)}</span><strong>${esc(title)}</strong><small>${count?esc(count)+' · ':''}耗时 ${esc(progressElapsed(stage))}</small><button type="button" data-path-nav="${esc(base+'/'+(stage.route||'path'))}">打开处理位置</button></article>`;}).join('')}</div><p class="path-measurement-warning">${esc(progress.measurement_message)}</p></section>`:'';
  root.innerHTML=`<section class="framework-path"><header class="path-head"><div><p class="eyebrow">${esc(product.name)} · 原片口播框架</p><h1>${esc(data.name||'框架制作路径')}</h1><p>按顺序查看每一步怎样得到下一步；本次保留原片画面，交付分段口播与可编辑工程。</p></div>${button('返回产品框架库','products/source/'+encodeURIComponent(product.product_id))}</header>
    <ol class="path-steps" aria-label="框架制作路径">${pathSteps.map(([key,title],i)=>{const status=pathStatus(data,key);return `<li><button type="button" data-path-step="${key}" ${key===step?'aria-current="step"':''}><span class="path-number">${i+1}</span><span><strong>${title}</strong><small class="path-status ${status.tone}">${status.text}</small></span></button></li>`;}).join('')}</ol>
    ${progressPanel}
    ${(data.issues||[]).length?`<div class="notice path-notice" role="status">${data.issues.map(issue=>`<p>${esc(typeof issue==='string'?issue:issue.message||issue.code)}</p>`).join('')}</div>`:''}
    ${data.available?`<div class="path-overview"><span>原片 <strong>${seconds(summary.source_seconds)} 秒</strong></span><span>原口播 <strong>${seconds(summary.original_voice_seconds)} 秒</strong></span><span>处理后口播 <strong>${seconds(summary.processed_voice_seconds)} 秒</strong></span><span>工程时长 <strong>${seconds(summary.timeline_seconds)} 秒</strong></span><span class="path-pending">当前：等待听感、慢放画面与 CapCut 验收</span></div>`:''}
    <section class="panel path-stage" aria-labelledby="path-stage-title"><header class="path-stage-head"><div><p class="eyebrow">第 ${stepIndex+1} 步 / 共 5 步</p><h2 id="path-stage-title">${pathSteps[stepIndex][1]}</h2><p>${pathSteps[stepIndex][2]}</p></div><span class="path-status ${pathStatus(data,step).tone}">${pathStatus(data,step).text}</span></header><div data-path-detail></div></section>
    <footer class="path-footer">${stepIndex?`<button data-path-step="${pathSteps[stepIndex-1][0]}">← 上一步：${pathSteps[stepIndex-1][1]}</button>`:'<span>从原片开始，逐段核对。</span>'}${stepIndex<4?`<button class="primary" data-path-step="${pathSteps[stepIndex+1][0]}">下一步：${pathSteps[stepIndex+1][1]} →</button>`:'<span>应用内打开、编辑、保存并重新打开后，才算完成工程验收。</span>'}</footer>
  </section>`;
  const detail=root.querySelector('[data-path-detail]');
  function stopMedia(){root.querySelectorAll('video,audio').forEach(media=>media.pause());}
  function wire(){
    root.querySelectorAll('[data-path-nav]').forEach(el=>el.onclick=()=>{stopMedia();navigate(el.dataset.pathNav);});
    root.querySelectorAll('[data-path-step]').forEach(el=>el.onclick=()=>{stopMedia();goStep(el.dataset.pathStep);});
  }
  const script=()=>`<div class="path-script"><section><h3>中文理解稿</h3><p>${esc(row.zh||'未填写')}</p></section><section><h3>泰文口播</h3><p lang="th">${esc(row.th||'未填写')}</p></section></div>`;
  const audio=(label,url)=>`<div class="path-audio"><h3>${label}</h3>${url?`<audio controls preload="none" aria-label="${esc(row.id+' '+label)}" src="${esc(url)}"></audio>`:'<p class="error-text">此段音频暂不可用；请先核对记录。</p>'}</div>`;
  const video=(url,label)=>url?`<figure class="path-video"><video controls playsinline preload="metadata" aria-label="${label}" src="${esc(url)}"></video><figcaption>${label}</figcaption><p data-path-video-error class="error-text" role="alert" hidden>视频加载失败，请刷新重试；不会用其他版本代替。</p></figure>`:'<div class="path-no-video">该记录尚无可播放视频。</div>';
  function draw(){
    if(!data.available){
      if(data.status==='incomplete')detail.innerHTML=`<div class="path-empty"><h3>已有工程记录暂时不完整</h3><p>上方列出了缺失或无法核对的资料。原文案和口播不因此作废，请先恢复交付资料，再刷新核对。</p>${button('重新读取制作记录',base+'/path?step='+step)}</div>`;
      else if(progress){const stage=progress.stages?.[step]||{};detail.innerHTML=`<div class="path-empty"><h3>${esc(pathSteps[stepIndex][1])}：${esc(stage.message||'状态未记录')}</h3><p>这是当前任务状态。详细逐段媒体证据仍按交付登记保留，不会拿其他框架的记录补齐。</p><dl class="path-measures">${pair('本阶段耗时',progressElapsed(stage))}${pair('连续全流程计时',progress.measured_full_run?progressElapsed({elapsed_seconds:progress.machine_elapsed_seconds}):'未建立')}${pair('下一操作','打开对应工作区')}</dl><div class="actions">${button('打开当前处理位置',base+'/'+(stage.route||'master'),true)}${button('刷新状态',base+'/path?step='+step)}</div></div>`;}
      else detail.innerHTML=`<div class="path-empty"><h3>这条制作记录还没有接入原片工程</h3><p>先核对这条记录自己的文案和分段口播。其他框架的工程不会计入当前进度。</p><div class="actions">${button('核对文案',base+'/copy')}${button('安排角色与口播',base+'/voices',true)}</div></div>`;wire();return;
    }
    if(step==='project'){
      const download=(label,url)=>url?`<a class="button" href="${esc(url)}" download>${label}</a>`:`<span class="muted">${label}暂不可用</span>`;
      detail.innerHTML=`<div class="path-project-grid"><section><h3>原生工程保存位置</h3><p>在本机 CapCut 草稿列表中找到下方项目。压缩包是当前电脑路径对应的备份。</p><p>草稿名称：<strong>${esc(artifacts.project_name||'待核对')}</strong></p><label>工程文件夹<input readonly aria-label="工程文件夹" value="${esc(artifacts.save_path||'未登记')}" data-project-path></label><div class="actions"><button data-copy-project ${artifacts.save_path?'':'disabled'}>复制工程路径</button>${download('下载工程备份 ZIP',artifacts.project_url)}</div><p data-copy-status role="status"></p><h3>工程内包含</h3><ul><li>原视频按段保留，原声音轨静音</li><li>${rows.length} 段独立泰语口播，处理前音频另有备份</li><li>可编辑泰文字幕与隐藏的中文参考字幕</li><li>对应画面的分段速度和时间轴</li></ul></section><section class="path-checklist"><h3>验收还差什么</h3><p class="path-status pending">尚未完成 CapCut 应用内验收</p><ol><li>打开工程，确认所有媒体可用。</li><li>听完整口播，检查气口和局部慢放。</li><li>核对泰文字体、字幕位置和分段。</li><li>修改一处，保存，再重新打开确认。</li></ol><p>文件结构检查：${data.checks?.static_export===true?'已通过':'待核对'}；核对视频解码：${data.checks?.preview_decode===true?'已通过':'待核对'}。这些检查不能代替应用内打开验证。</p>${download('下载核对视频',artifacts.preview_url)}</section></div>`;
      const copy=detail.querySelector('[data-copy-project]');copy.onclick=async()=>{const status=detail.querySelector('[data-copy-status]');try{await navigator.clipboard.writeText(artifacts.save_path);status.textContent='已复制交付时记录的工程路径。';}catch{detail.querySelector('[data-project-path]').select();status.textContent='路径已选中，请按 Ctrl+C 复制。';}};wire();return;
    }
    if(!row){detail.innerHTML='<p>没有可检查的分段，请先返回文案整理。</p>';return;}
    const rowSelect=`<label class="path-row-select">当前段落<select aria-label="选择核对段落">${rows.map(r=>`<option value="${esc(r.id)}" ${r.id===row.id?'selected':''}>${esc(r.id+' · '+r.speaker)}${step==='alignment'&&Number(r.video_speed)<.999?' · 画面 '+Number(r.video_speed).toFixed(2)+'×':''}</option>`).join('')}</select></label>`;
    const report=step==='source'?`<dl class="path-measures">${pair('输入','只读原片')}${pair('输出',rows.length+' 段中泰文案')}${pair('本段原画面',clock(row.source_start)+' – '+clock(row.source_end))}</dl>`:step==='voice'?`<dl class="path-measures">${pair('说话人',row.speaker)}${pair('原口播时长',seconds(row.original_seconds)+' 秒')}${pair('输出','独立音频片段')}</dl>`:step==='process'?`<dl class="path-measures">${pair('去除停顿',seconds(row.removed_pause_seconds)+' 秒')}${pair('口播速度',(row.tempo||1.2)+'×（本地保音调）')}${pair('处理后时长',seconds(row.processed_seconds)+' 秒')}</dl>`:`<dl class="path-measures">${pair('原片画面',clock(row.source_start)+' – '+clock(row.source_end))}${pair('工程时间',clock(row.target_start)+' – '+clock(row.target_end))}${pair('画面速度',Number(row.video_speed||1).toFixed(3)+'×')}</dl>`;
    const media=step==='source'?video(data.source?.url,'原片对照 · 保留原声 · 本段结束暂停'):step==='alignment'?video(artifacts.preview_url,'工程核对预览 · 处理后口播 · 本段结束暂停'):'';
    const operation=step==='source'?'这里展示本次工程采用的文案。原片烧录文字保留不变。修改文案后，需要重新核对下游口播与工程版本。':step==='voice'?'每段保持独立，先听角色和表达。下方是处理气口与倍速前的真实口播。':step==='process'?`先去除确认的多余停顿，再按 1.2× 处理已有口播。全片实际去除 ${seconds(summary.removed_pause_seconds)} 秒；这里只裁了静音候选，并未识别、删除所有呼吸声；其余段落保留完整，仍需逐段试听。`:`口播优先去气口和 1.2×；仍超长的段落仅放慢对应原画面。共 ${summary.slowed_count??'—'} 段慢放。原片时码与工程时码分别显示。`;
    detail.innerHTML=`<div class="path-input-output"><span>输入：${({source:'原视频',voice:'已整理的泰文与角色',process:'分段原口播',alignment:'原片＋处理后分段口播'})[step]}</span><span aria-hidden="true">→</span><span>输出：${({source:'中泰文案与参考时码',voice:'每段独立音频',process:'减停顿、1.2× 的音频',alignment:'对齐后的工程时间轴'})[step]}</span></div><p>${operation}</p>${rowSelect}
      <div class="path-inspection ${media?'has-video':''}">${media}<div><h3>${esc(row.id+' · '+row.speaker)}</h3>${report}${script()}${step==='voice'?audio('处理前泰语口播',row.original_audio_url):step==='process'?audio('处理前泰语口播',row.original_audio_url)+audio('处理后泰语 · 减停顿＋1.2×',row.processed_audio_url):''}${step==='alignment'?`<p class="path-note">本段口播 ${seconds(row.processed_seconds)} 秒；对应画面 ${seconds(Number(row.target_end)-Number(row.target_start))} 秒。动作区间可以保留安静画面。${row.id==='S003'?' 本段包含完整收拾房间动作，口播结束后约 11.19 秒继续保留动作。':''}</p>`:''}<div class="actions">${step==='source'?button('编辑文案',base+'/copy'):step==='voice'?button('调整角色与音色',base+'/voices'):media?'<button data-play-segment>从本段开始播放</button>':''}</div><p data-media-feedback role="status"></p></div></div>
      ${step==='process'||step==='alignment'?`<details class="path-segment-table"><summary>查看全部 ${rows.length} 段的${step==='process'?'处理记录':'对齐时间'}</summary><div class="path-table-scroll"><table><thead><tr><th>段落</th><th>说话人</th>${step==='process'?'<th>原口播</th><th>去除停顿</th><th>处理后</th>':'<th>原画面</th><th>工程时段</th><th>画面速度</th>'}<th>查看</th></tr></thead><tbody>${rows.map(r=>`<tr><td>${esc(r.id)}</td><td>${esc(r.speaker)}</td>${step==='process'?`<td>${seconds(r.original_seconds)} 秒</td><td>${seconds(r.removed_pause_seconds)} 秒</td><td>${seconds(r.processed_seconds)} 秒</td>`:`<td>${clock(r.source_start)}–${clock(r.source_end)}</td><td>${clock(r.target_start)}–${clock(r.target_end)}</td><td>${Number(r.video_speed||1).toFixed(3)}×</td>`}<td><button data-select-row="${esc(r.id)}" aria-label="查看 ${esc(r.id)}">查看</button></td></tr>`).join('')}</tbody></table></div></details>`:''}`;
    const change=id=>{stopMedia();row=selectedRow(rows,id);draw();};
    detail.querySelector('select').onchange=e=>change(e.target.value);
    detail.querySelectorAll('[data-select-row]').forEach(el=>el.onclick=()=>change(el.dataset.selectRow));
    detail.querySelectorAll('audio,video').forEach(el=>el.onplay=()=>{root.querySelectorAll('audio,video').forEach(other=>{if(other!==el)other.pause();});});
    const player=detail.querySelector('video');
    if(player){
      const start=step==='source'?Number(row.source_start)||0:Number(row.target_start)||0;
      const end=step==='source'?Number(row.source_end):Number(row.target_end);
      player.onloadedmetadata=()=>{if(player.isConnected)player.currentTime=Math.min(start,player.duration||start);};
      player.onplay=()=>{root.querySelectorAll('audio,video').forEach(other=>{if(other!==player)other.pause();});if(player.currentTime<start||player.currentTime>=end-.002)player.currentTime=start;detail.querySelector('[data-media-feedback]').textContent='';};
      player.ontimeupdate=()=>{if(Number.isFinite(end)&&player.currentTime>=end&&!player.paused){player.pause();player.currentTime=Math.max(start,end-.001);detail.querySelector('[data-media-feedback]').textContent='本段播放结束。请选择下一段继续核对。';}};
      player.onerror=()=>{detail.querySelector('[data-path-video-error]').hidden=false;};
      const play=detail.querySelector('[data-play-segment]');if(play)play.onclick=async()=>{player.currentTime=start;try{await player.play();}catch{detail.querySelector('[data-media-feedback]').textContent='请点击视频播放器中的播放按钮。';}};
    }
    wire();
  }
  draw();wire();window.scrollTo(0,0);
}
