import {mountAudioImport} from './audio-import.js';
import {protectDraft} from './navigation-guard.js';
export function syncSummary(value){
  if(!value?.counts)return {label:'飞书回流状态暂不可读',tone:'muted'};
  const {pending=0,failed=0,synced=0}=value.counts;
  if(value.configured===false)return {label:`飞书尚未配置，本地已保留 ${pending+failed} 条`,tone:'muted'};
  if(value.items?.some(item=>item.status==='pending'&&item.last_error?.includes('个人账号完成一次真实框架保存')))
    return {label:'等待个人账号保存后回流飞书',tone:'muted'};
  if(failed)return {label:`飞书同步失败 ${failed} 条`,tone:'error-text'};
  if(pending)return {label:`飞书待同步 ${pending} 条`,tone:'muted'};
  if(synced)return {label:`飞书已同步 ${synced} 条`,tone:'success-text'};
  return {label:'尚无飞书回流里程碑',tone:'muted'};
}
export async function renderProduction(ctx,product,identifier,{view='audio'}={}){
  const {root,api,esc,navigate,isCurrent}=ctx;
  const base='/browser/production/'+encodeURIComponent(identifier),query='?product_id='+encodeURIComponent(product.product_id);
  const back='products/source/'+encodeURIComponent(product.product_id);
  let state=await api(base+query),sync=await api(base+'/feishu-sync'+query).catch(()=>null),voices=[],catalog=null,timer,dirty=false,filter='custom',previewBusy=false,clipEnd=null;
  voices=state.registered_voices||[];
  const alive=()=>isCurrent()&&root.isConnected;
  protectDraft(ctx,()=>dirty,'音色安排尚未保存，确定离开？');
  const file=name=>'/api'+base+'/files/'+name+query;
  const names={voice_cloning:'自建克隆',voice_generation:'自建设计',system_voice:'系统音色'};
  const statusLabels={saving:'正在保存框架',save_failed:'框架保存失败',voice_setup:'安排口播音色',generating:'正在生成口播',failed:'口播需要重试',audio_ready:'口播与分镜时轴已生成'};
  const clock=s=>s==null?'无时码':`${Math.floor(s/60).toString().padStart(2,'0')}:${(s%60).toFixed(1).padStart(4,'0')}`;
  const chosen=()=>voices.filter(v=>filter==='all'||(filter==='custom'?v.kind!=='system_voice':v.kind==='system_voice'));
  const option=v=>`<option value="${esc(v.id)}">${esc(v.name)} · ${names[v.kind]}${v.created_time?' · '+esc(v.created_time):''}</option>`;
  function message(value,error=false){if(alive()){const el=root.querySelector('#production-message');el.textContent=value;el.classList.toggle('error-text',error);}}
  async function refreshSync(){sync=await api(base+'/feishu-sync'+query).catch(()=>null);if(alive())draw();}
  function stopMedia(except){root.querySelectorAll('audio,video').forEach(el=>{if(el!==except)el.pause();});}
  function sourcePlay(row){
    const player=root.querySelector('#production-source');if(!player)return;
    stopMedia(player);clipEnd=row.end;player.currentTime=Number(row.start)||0;
    root.querySelector('#source-caption').textContent=`${row.speaker} · ${clock(row.start)}–${clock(row.end)} · ${row.zh}`;
    player.scrollIntoView({block:'nearest',behavior:'smooth'});player.play().catch(()=>message('请点击原片播放器的播放按钮。'));
  }
  async function saveArrangement(){
    const result=await api(base+'/voices'+query,'POST',{voices:state.voices,revision:state.voice_revision});
    state=result;dirty=false;return result;
  }
  function draw(){
    if(!alive())return;
    const old=root.querySelector('#production-source'),position=old?.currentTime||0,playing=old&&!old.paused;
    const busy=state.stage==='generating'||state.stage==='saving',ready=state.stage==='audio_ready';
    const rows=state.segments,labels=[...new Set(rows.map(r=>r.speaker))],available=chosen();
    const syncState=syncSummary(sync),failedSync=(sync?.items||[]).filter(item=>item.status==='failed');
    root.innerHTML=`<nav class="product-breadcrumb"><button id="production-back">← 返回${esc(product.name)}框架库</button><span>/ ${view==='voices'?'角色音色':'口播与字幕'}</span></nav>
    <div class="page-head"><div><h1>${view==='voices'?'角色音色':'口播与字幕'}</h1><p>${esc(state.name)}</p><p>${state.saved?'框架已保存':'框架尚未保存成功'} · ${rows.length} 段文案 · ${labels.length} 位说话人</p></div><span class="badge">${esc(statusLabels[state.stage]||state.stage)}</span></div>
    <div class="notice success"><p>${view==='voices'?'先保存各角色音色，并对照原片试听。音色已安排不代表已试听确认。':'按已保存角色音色制作口播，或导入已有分段录音。分镜与双语字幕以真实音轨时长为准。'}</p></div><section class="panel" data-feishu-sync><h2>飞书管理回流</h2><p class="${syncState.tone}">${esc(syncState.label)}。飞书断线不会影响本地制作；当前表仅回传剪辑人员、验收结果和退回原因，不会改写文案或制作内容。</p><div class="actions">${sync?.configured&&sync?.counts?.synced?'<button type="button" data-sync-pull>读取飞书管理字段</button>':''}${failedSync.map(item=>`<button type="button" data-sync-retry="${esc(item.id)}">重试 ${esc(item.event_type)}</button>`).join('')}</div></section><div class="actions workflow-mode-link"><button id="production-switch">${view==='voices'?'下一步：口播与字幕':'查看或调整角色音色'}</button></div>
    <section class="panel" data-production-view="materials"><h2>分镜素材可先准备</h2><p>按这 ${rows.length} 段文案整理画面分类、导入原素材、挑选候选镜头；不需要先生成口播。</p><button id="prepare-materials" class="primary" ${!state.saved?'disabled':''}>进入分镜素材准备 →</button></section>
    <section class="panel" id="audio-import-panel" data-production-view="audio"></section>
    <section class="panel" data-production-view="voices"><h2>MiniMax 连接与我的音色</h2><p>当前连接：<strong>${esc(state.connection?.name||'MiniMax 官方')}</strong> · 泰语 · speech-2.8-hd。${state.key_configured?'凭据已加密保存；可先试听验证额度和音色。':'请先保存此连接的凭据。'}</p>
    <form id="minimax-config" class="actions"><label>连接方式<select name="provider" ${busy?'disabled':''}><option value="official" ${state.connection?.provider!=='hashsight'?'selected':''}>MiniMax 官方</option><option value="hashsight" ${state.connection?.provider==='hashsight'?'selected':''}>HashSight 网关</option></select></label><label>API Key / 网关访问码<input type="password" name="key" autocomplete="off" minlength="20" maxlength="8192" placeholder="更新时填写；留空使用该连接已存凭据" ${busy?'disabled':''}></label><button ${busy?'disabled':''}>保存连接配置</button></form>
    <p class="muted" id="speech-endpoint">${esc(state.connection?.base_url||'https://api.minimax.io/v1')} · 两种连接分别加密保存。网关使用其访问码额度，不读取官方订阅余额。</p>
    ${state.voice_samples?.length?`<div class="voice-role"><h3>自建音色短句试听</h3><p>已有 ${state.voice_samples.length} 个泰语短句样音，可直接播放，不新增计费。确认音色后，在下方分配给角色。</p><label>选择样音<select id="saved-voice-sample">${state.voice_samples.map(s=>`<option value="${esc(s.id)}">${esc(s.name)}</option>`).join('')}</select></label><audio id="saved-voice-audio" controls preload="none" src="/api/browser/minimax/previews/${esc(state.voice_samples[0].id)}"></audio><p lang="th">${esc(state.voice_samples[0].text)}</p></div>`:''}
    <div class="actions"><button id="load-voices" ${busy||!state.key_configured?'disabled':''}>检查连接并同步我的音色</button><label>显示音色<select id="voice-filter"><option value="custom" ${filter==='custom'?'selected':''}>我的自建音色</option><option value="system" ${filter==='system'?'selected':''}>系统音色</option><option value="all" ${filter==='all'?'selected':''}>全部音色</option></select></label></div>
    <p id="connection-result" role="status">${catalog?`音色读取成功：自建克隆 ${catalog.counts.voice_cloning}，自建设计 ${catalog.counts.voice_generation}，系统 ${catalog.counts.system_voice}。${esc(catalog.entitlement.message)}`:'同步查询当前连接的音色列表，不生成音频。已选角色音色会保留，自建音色是否可用请通过短句试听核对。'}</p>
    ${catalog&&catalog.counts.voice_cloning+catalog.counts.voice_generation===0?'<p>接口未返回自建音色：请核对创建音色的账号；官方说明未启用的克隆音色需使用一次后才能列出。也可直接填写已知 Voice ID 试听。</p>':''}
    ${catalog?`<details><summary>给音色起一个便于辨认的名称</summary><p>有些自建音色的 API 返回没有名称。按 Voice ID 对照或试听确认后，可在本工作台保存别名，不修改 MiniMax 原音色。</p><form id="voice-alias" class="actions"><label>音色<select name="identifier" required>${voices.map(option).join('')}</select></label><label>本地名称<input name="name" maxlength="80" placeholder="例如：女1／房东" required></label><button>保存名称</button></form></details>`:''}
    </section>
    <p id="production-message" role="status" class="voice-feedback"></p>
    <div class="voice-review-layout" data-production-view="voices"><section class="voice-role-list"><div class="panel-head"><h2>逐角色对照与试听</h2><button id="save-voices" ${busy?'disabled':''}>保存音色安排${dirty?'（未保存）':''}</button></div>
    ${labels.map((label,i)=>{const first=rows.find(r=>r.speaker===label),assigned=voices.find(v=>v.id===state.voices[label]);return `<article class="panel voice-role" data-role="${i}"><h3>${esc(label)}</h3><label>选择音色<select data-select="${i}" ${busy?'disabled':''}><option value="">${assigned?esc(assigned.name):'选择已同步的音色'}</option>${available.map(option).join('')}</select></label><label>Voice ID<input data-voice="${i}" value="${esc(state.voices[label])}" aria-label="${esc(label)}音色" maxlength="200" placeholder="也可填写已有自建音色 ID" ${busy?'disabled':''}></label>
    <p class="voice-script"><strong>中文理解：</strong>${esc(first?.zh||'')}</p><p lang="th" class="voice-script"><strong>试听泰文：</strong>${esc((first?.th||'').slice(0,180))}</p><small>取该角色首句，最多180字符。新试听会调用 MiniMax；相同内容与音色直接复用缓存。</small><div class="actions"><button data-original="${rows.indexOf(first)}" ${!state.reference?'disabled':''}>听这位角色的原声</button><button data-audition="${i}" ${busy||!state.key_configured?'disabled':''}>生成短句试听</button></div><p data-preview-status="${i}" role="status"></p><audio data-preview="${i}" controls preload="none" hidden aria-label="${esc(label)}泰语试听"></audio></article>`;}).join('')}
    </section>
    <aside class="voice-source-panel panel"><h2>原片对照</h2>${state.reference?`<video id="production-source" controls playsinline preload="metadata" src="/api/browser/intake/${encodeURIComponent(state.reference.intake_id)}/media${query}"></video><p id="source-caption">点击左侧“听这位角色的原声”，或下方任一台词定位播放。</p><div class="source-lines">${rows.map((row,i)=>`<button data-original="${i}"><strong>${esc(row.speaker)} · ${clock(row.start)}–${clock(row.end)}</strong><span>${esc(row.zh)}</span></button>`).join('')}</div>`:'<p>此框架没有可用的原片提取记录。可返回产品文案整理页核对来源。</p>'}</aside></div>
    <div class="panel" data-production-view="audio"><button id="start-production" class="primary" ${busy||!state.saved||!state.key_configured?'disabled':''}>${ready?'按当前音色重新制作':'保存安排并生成整条泰语口播'}</button><p>生成中泰字幕与分镜时轴；失败重试会复用相同文案和音色已完成的片段。</p></div>
    <section class="panel" data-production-view="audio" aria-live="polite"><h2>口播制作进度</h2><p id="production-progress">${state.stage==='failed'?'上次整条生成的结果（切换连接后不会自动重试，也不代表新连接测试结果）：':''}${esc(state.message)}${state.stage==='generating'?`（${state.completed_segments}/${rows.length}）`:''}</p>${ready?`<audio controls preload="metadata" src="${file('voiceover.wav')}"></audio><div class="actions"><button id="open-voiced-batches" class="primary">进入视频母版核对</button><a href="${file('production-package.zip')}">下载口播与分镜制作包</a><a href="${file('zh.srt')}">中文 SRT</a><a href="${file('th.srt')}">泰文 SRT</a></div><p>包含实际音轨、中泰字幕和分镜素材槽位；请先进入视频母版核对剧情、原片覆盖与替换范围，再准备分镜素材。</p>`:''}</section>`;
    root.querySelectorAll('[data-production-view]').forEach(el=>el.hidden=el.dataset.productionView!==view);
    root.querySelector('#production-switch').onclick=async()=>{try{if(dirty)await saveArrangement();clearTimeout(timer);navigate(back+'/production/'+encodeURIComponent(identifier)+(view==='voices'?'/audio':'/voices'));}catch(e){message(e.message,true);}};
    root.querySelectorAll('[data-sync-retry]').forEach(button=>button.onclick=async()=>{button.disabled=true;try{await api(base+'/feishu-sync/'+encodeURIComponent(button.dataset.syncRetry)+'/retry'+query,'POST',{});await refreshSync();message('飞书回流记录已重新进入待同步队列。');}catch(e){message(e.message,true);button.disabled=false;}});
    const pullFeedback=root.querySelector('[data-sync-pull]');if(pullFeedback)pullFeedback.onclick=async()=>{pullFeedback.disabled=true;try{const result=await api(base+'/management-feedback/pull'+query,'POST',{});await refreshSync();const value=result.feedback;message(`已读取飞书管理字段：${value.owner||'未指定负责人'} · ${value.review_status||'未设置审核状态'}。`);}catch(e){message(e.message,true);pullFeedback.disabled=false;}};
    if(view==='audio')mountAudioImport({host:root.querySelector('#audio-import-panel'),api,esc,base,query,isDirty:()=>dirty,navigate,materialRoute:back+'/production/'+encodeURIComponent(identifier)+'/materials',onReady:async()=>{const pending=state.voices;state=await api(base+query);if(dirty)state.voices=pending;if(alive()){draw();if(dirty)message('录音已导入；未保存的音色修改仍保留，请核对后保存。');}}});
    const player=root.querySelector('#production-source');if(player){player.currentTime=position;player.ontimeupdate=()=>{if(clipEnd!=null&&player.currentTime>=clipEnd){player.pause();clipEnd=null;}};player.onplay=()=>stopMedia(player);if(playing)player.play().catch(()=>{});}
    root.querySelectorAll('audio').forEach(p=>p.onplay=()=>stopMedia(p));
    root.querySelectorAll('[data-original]').forEach(button=>button.onclick=()=>sourcePlay(rows[Number(button.dataset.original)]));
    const batchButton=root.querySelector('#open-voiced-batches');if(batchButton)batchButton.onclick=async()=>{try{if(dirty)await saveArrangement();clearTimeout(timer);navigate(back+'/production/'+encodeURIComponent(identifier)+'/master');}catch(e){message(e.message,true);}};
    root.querySelector('#production-back').onclick=()=>{clearTimeout(timer);navigate(back);};
    root.querySelector('#prepare-materials').onclick=async()=>{try{if(dirty)await saveArrangement();clearTimeout(timer);navigate(back+'/production/'+encodeURIComponent(identifier)+'/materials');}catch(e){message(e.message,true);}};
    root.querySelector('#minimax-config').onsubmit=async event=>{
      event.preventDefault();const input=event.currentTarget.elements.key,value=input.value,provider=event.currentTarget.elements.provider.value,button=event.currentTarget.querySelector('button');input.value='';button.disabled=true;
      try{state.connection=await api('/browser/minimax','POST',{key:value||null,provider});const next=await api(base+query);state.connection=next.connection;state.key_configured=next.key_configured;state.registered_voices=next.registered_voices;state.voice_samples=next.voice_samples;voices=next.registered_voices||[];catalog=null;draw();message('连接已保存，原角色音色安排保持。请同步音色并试听，核对新连接。');}catch(e){message(e.message,true);button.disabled=false;}
    };
    root.querySelector('#minimax-config select').onchange=event=>{root.querySelector('#speech-endpoint').textContent=(event.target.value==='hashsight'?'https://ai.hashsight.org/v1':'https://api.minimax.io/v1')+' · 保存后才切换连接；留空凭据表示使用该连接原来保存的凭据。';};
    const sampleSelect=root.querySelector('#saved-voice-sample');if(sampleSelect)sampleSelect.onchange=()=>{const audio=root.querySelector('#saved-voice-audio');stopMedia(audio);audio.src='/api/browser/minimax/previews/'+sampleSelect.value;audio.load();};
    root.querySelector('#voice-filter').onchange=event=>{filter=event.target.value;draw();};
    root.querySelectorAll('[data-voice]').forEach(input=>input.oninput=()=>{state.voices[labels[Number(input.dataset.voice)]]=input.value;dirty=true;root.querySelector('#save-voices').textContent='保存音色安排（未保存）';});
    root.querySelectorAll('[data-select]').forEach(select=>select.onchange=()=>{if(!select.value)return;const input=root.querySelector(`[data-voice="${select.dataset.select}"]`);input.value=select.value;input.dispatchEvent(new Event('input'));});
    root.querySelector('#load-voices').onclick=async event=>{const button=event.target;button.disabled=true;message('正在检查账号并同步自建音色…');try{catalog=await api('/browser/minimax/voices');voices=catalog.items;draw();message('已同步音色。请对照原声选择并试听；整条配音仍需有效 API 额度。');}catch(e){message(e.message,true);button.disabled=false;}};
    const aliasForm=root.querySelector('#voice-alias');if(aliasForm)aliasForm.onsubmit=async event=>{event.preventDefault();const id=aliasForm.elements.identifier.value,name=aliasForm.elements.name.value;try{await api('/browser/minimax/alias','POST',{identifier:id,name});voices.find(v=>v.id===id).name=name;draw();message('音色名称已在本工作台保存。');}catch(e){message(e.message,true);}};
    root.querySelector('#save-voices').onclick=async event=>{event.target.disabled=true;try{await saveArrangement();draw();message('7位角色的音色安排已保存，刷新后可继续。'.replace('7',String(labels.length)));}catch(e){message(e.message,true);event.target.disabled=false;}};
    root.querySelectorAll('[data-audition]').forEach(button=>button.onclick=async()=>{
      if(previewBusy)return;const i=Number(button.dataset.audition),speaker=labels[i],voice=state.voices[speaker].trim(),note=root.querySelector(`[data-preview-status="${i}"]`),audio=root.querySelector(`[data-preview="${i}"]`);
      if(!voice){note.textContent='请先选择或填写该角色的音色 ID。';return;}
      audio.pause();audio.removeAttribute('src');audio.load();audio.hidden=true;note.classList.remove('error-text');
      previewBusy=true;root.querySelectorAll('[data-audition],#load-voices,#voice-filter,#save-voices,#start-production,#minimax-config button,#voice-alias button').forEach(b=>b.disabled=true);note.textContent='正在生成短句试听，原片仍可播放…';
      try{const result=await api(base+'/audition'+query,'POST',{speaker,voice});if(!alive())return;audio.src='/api/browser/minimax/previews/'+result.id;audio.hidden=false;note.textContent=(result.cached?'已读取历史试听缓存，本次未请求网关，不能据此确认当前连接可用。':'真实泰语试听已生成。')+(result.usage_characters!=null?` 原请求计费 ${result.usage_characters} 字符。`:'')+' 试听音色：'+(voices.find(v=>v.id===voice)?.name||voice);stopMedia(audio);await audio.play().catch(()=>{note.textContent+=' 点击播放器播放。';});}
      catch(e){if(!alive())return;note.textContent=e.message+' 本次未生成新试听；已保存音频不受影响。';note.classList.add('error-text');}
      finally{previewBusy=false;if(alive())root.querySelectorAll('[data-audition],#load-voices,#voice-filter,#save-voices,#start-production,#minimax-config button,#voice-alias button').forEach(b=>b.disabled=false);}
    });
    root.querySelector('#start-production').onclick=async event=>{event.target.disabled=true;message('正在保存音色安排并提交口播…');try{await saveArrangement();state=await api(base+'/start'+query,'POST',{voices:state.voices,revision:state.voice_revision});draw();poll();}catch(e){message(e.message,true);event.target.disabled=false;}};
    if(state.stage==='save_failed'){
      root.querySelector('#production-progress').insertAdjacentHTML('afterend','<button id="retry-framework-save">重试这一次保存</button>');
      root.querySelector('#retry-framework-save').onclick=async event=>{event.target.disabled=true;try{state=await api(base+'/retry-save'+query,'POST',{});draw();poll();}catch(e){message(e.message,true);event.target.disabled=false;}};
    }
  }
  async function poll(){clearTimeout(timer);if(!alive()||!['saving','generating'].includes(state.stage))return;timer=setTimeout(async()=>{try{const previous=state.stage;state=await api(base+query);if(!alive())return;if(previous!==state.stage)draw();else root.querySelector('#production-progress').textContent=state.message;poll();}catch(e){message(e.message+'；稍后自动重试。',true);poll();}},1800);}
  draw();poll();
}
