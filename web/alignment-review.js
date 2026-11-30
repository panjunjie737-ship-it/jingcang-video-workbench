const labels={too_long:'仍超长 · 改句候选',speed_review:'调速与试听',ready:'时长可对齐 · 待确认',pending:'尚未处理',confirmed:'已确认'};
const esc=value=>String(value??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;').replaceAll("'",'&#39;');
const number=value=>Number.isFinite(value)?value.toFixed(2):'—';

// Loaded only when the reviewer expands this panel. Draft edits stay local
// until explicit save; text acceptance never invokes master/audio adoption.
export async function mountAlignmentReview({root,api,base,query,isCurrent=()=>true,onSelect=()=>{},isExternallyLocked=()=>false,enableCandidateBatch=false,onMasterChanged=async()=>{},onCandidatePlayback=()=>{}}){
  let disposed=false,busy=false,dirty=false,data=null,native=null,selected=null,filter='too_long';
  let batchPanel=null,batchLoading=false,localCapcut=null;
  let candidateAudio=null,audioLoading=false,audioRequest=0;
  const signal=new AbortController(),alive=()=>!disposed&&isCurrent()&&root.isConnected;
  const find=selector=>root.querySelector(selector);
  const current=()=>data?.slots.find(row=>row.id===selected);
  const audioKey=()=>{const c=current()?.candidate;return c?[data.plan_id,data.document_digest,selected,c.candidate_id,c.revision].join(':'):null;};
  const audioEligible=()=>{const c=current()?.candidate;return Boolean(data?.can_review&&c&&!c.stale&&c.status!=='rejected'&&!c.blocking_issues?.length);};
  const audioPlayable=()=>audioEligible()&&!dirty&&!busy&&!isExternallyLocked()&&candidateAudio?.key===audioKey()&&candidateAudio.status==='ready';
  function stopCandidateAudio(){const audio=find('[data-candidate-audio] audio');if(audio){audio.pause();audio.removeAttribute('src');audio.load();}}
  function clearCandidateAudio(){stopCandidateAudio();candidateAudio=null;audioLoading=false;audioRequest++;}
  const notice=(text,error=false)=>{if(alive()){find('[data-review-status]').textContent=text;find('[data-review-status]').classList.toggle('error-text',error);}};
  root.innerHTML='<p role="status">正在读取待审片段与工程导出条件…</p>';
  try {
    [data,native,localCapcut]=await Promise.all([api(base+'/master/review'+query),api(base+'/master/native-export'+query).catch(error=>({status:'blocked',readiness:{can_export:false,blocking_reasons:[error.message]}})),api(base+'/master/capcut-local'+query).catch(error=>({status:'blocked',message:error.message}))]);
  } catch(error){if(alive())root.innerHTML=`<p role="alert">${esc(error.message)}</p><p>关闭后重新打开可重试；已有母版保持原样。</p>`;return {failed:true,isDirty:()=>false,dispose(){disposed=true;signal.abort();}};}
  if(!alive())return {isDirty:()=>false,dispose(){disposed=true;signal.abort();}};
  if(!data.slots.some(row=>row.category===filter))filter=Object.keys(labels).find(key=>data.slots.some(row=>row.category===key))||'pending';
  function render(){
    stopCandidateAudio();batchPanel?.dispose();batchPanel=null;
    const rows=data.slots.filter(row=>row.category===filter);
    root.innerHTML=`<div data-candidate-batch></div><p class="master-review-help">先处理例外，再逐段试听确认。首条用于建立标准，文字认可后仍需重配和音画复核。</p>
      <div class="master-review-filters" role="group" aria-label="审核分类">${Object.entries(labels).map(([key,label])=>`<button type="button" data-review-filter="${key}" aria-pressed="${key===filter}" ${busy?'disabled':''}>${label} ${data.counts[key]||0}</button>`).join('')}</div>
      ${data.can_review?'':`<p class="notice">${esc(data.message||'方案已变化，请重新读取母版。')}</p>`}
      <div class="master-review-list">${rows.length?rows.map(row=>`<article><div><strong>${esc(row.id+' · '+row.speaker)}</strong><p>${esc(row.zh)}</p><small>口播 ${number(row.voice_speed)}× · 画面 ${number(row.picture_speed)}× · 缺口 ${number(Math.max(row.gap_seconds||0,row.speech_overrun_seconds||0))} 秒</small></div><div class="actions"><button type="button" data-review-jump="${esc(row.id)}">定位画面与试听</button>${row.category==='too_long'||row.candidate?`<button type="button" data-review-slot="${esc(row.id)}">${row.candidate?'查看精简候选':'编辑精简候选'}</button>`:''}</div></article>`).join(''):'<p>此分类暂无片段。</p>'}</div>
      <div data-review-editor></div><button type="button" data-review-refresh>重新读取当前方案</button><output role="status" data-review-status></output><div data-native-export></div>`;
    drawEditor();drawExport();updateButtons();if(enableCandidateBatch)void mountBatch();
  }
  async function mountBatch(){
    const box=find('[data-candidate-batch]');batchLoading=true;
    try{
      const {mountCandidateBatch}=await import('./candidate-batch.js');
      if(!alive()||box!==find('[data-candidate-batch]'))return;
      const panel=await mountCandidateBatch({root:box,api,base,query,data,
        blocked:()=>dirty||busy||isExternallyLocked(),onPlay:()=>{stopCandidateAudio();onCandidatePlayback();},onChanged:onMasterChanged});
      if(!alive()||box!==find('[data-candidate-batch]'))panel.dispose();else batchPanel=panel;
    }catch(e){if(alive()&&box===find('[data-candidate-batch]'))box.textContent=e.message;}
    finally{batchLoading=false;}
  }
  function drawEditor(){
    stopCandidateAudio();
    const row=current(),box=find('[data-review-editor]');if(candidateAudio?.key!==audioKey())clearCandidateAudio();if(!row){box.innerHTML='';return;}
    const c=row.candidate;
    const state=c?.stale?'依据已变化，请重新保存候选':c?.status==='accepted'?'文字已认可 · 待重配与音画复核':c?.status==='rejected'?'已退回修改':c?'候选待文字审核':'尚未保存候选';
    box.innerHTML=`<section class="master-candidate"><h4>${esc(row.id)} · 精简重配候选</h4><p>${esc(state)}</p><details><summary>对照原中文与泰文</summary><p>${esc(row.zh)}</p><p lang="th">${esc(row.th)}</p></details>
      <label>候选中文含义<textarea name="candidate-zh" rows="2" maxlength="4000">${esc(c?.zh??row.zh)}</textarea></label>
      <label>候选泰文<textarea name="candidate-th" lang="th" rows="3" maxlength="4000">${esc(c?.th??row.th)}</textarea></label>
      <label>调整说明<textarea name="candidate-notes" rows="2" maxlength="1000">${esc(c?.notes||'')}</textarea></label>
      ${(c?.blocking_issues||[]).length?`<ul class="error-text">${c.blocking_issues.map(item=>`<li>${esc(item.message)}</li>`).join('')}</ul>`:''}
      <p class="master-review-help">须保留品牌、数字、优惠与关键含义。这里保存待审文字，不会覆盖正式口播；候选试听也不代表音画验收通过。</p>
      <div class="actions"><button type="button" data-review-save>保存候选</button><button type="button" data-review-reset>还原未保存编辑</button><button type="button" data-review-decision="accept">认可文字，待重配</button><button type="button" data-review-decision="reject">退回修改</button></div><div data-candidate-audio></div><button type="button" data-candidate-audio-generate>生成候选试听</button></section>`;
    drawCandidateAudio();updateButtons();maybeReadCandidateAudio();
  }
  function drawCandidateAudio(){
    const box=find('[data-candidate-audio]');if(!box)return;
    stopCandidateAudio();
    const value=candidateAudio?.key===audioKey()?candidateAudio:null;
    let description=!current()?.candidate?'先保存候选，再生成单句试听。':!audioEligible()?'当前候选不可生成，请先处理文字、保护项或过期状态。':dirty?'有未保存编辑；旧试听已停播，请保存或还原编辑。':value?.message||'尚未生成候选试听。';
    if(value?.status==='ready'&&!dirty&&audioEligible()){
      const a=value.alignment,valid=a&&['fits','gap'].includes(a.status)&&Number.isFinite(a.voice_speed)&&a.voice_speed>=1&&a.voice_speed<=1.5&&Number.isFinite(a.picture_speed)&&a.picture_speed>=.8&&a.picture_speed<=1&&Number.isFinite(a.output_duration_sec)&&a.output_duration_sec>=0&&Number.isFinite(a.gap_sec)&&a.gap_sec>=0;
      description=`完整候选音频 ${number(value.duration_sec)} 秒。`+(valid?`按口播 ${number(a.voice_speed)}×、画面 ${number(a.picture_speed)}×：对齐后 ${number(a.output_duration_sec)} 秒，缺口 ${a.gap_sec>0&&a.gap_sec<.01?'<0.01':number(a.gap_sec)} 秒。`:'对齐评估待完成。');
    }
    box.innerHTML=`<p class="master-review-help" role="status">${esc(description)}</p><p class="master-review-help">完整候选试听，未剪气口；仅试听，未正式采用。</p>${audioPlayable()?`<audio controls preload="metadata" style="max-width:100%" src="${esc(value.audio_url)}" aria-label="完整候选口播试听"></audio><label>试听倍速<select data-candidate-audio-rate aria-label="候选试听倍速"><option value="1">1×</option><option value="1.2">1.2×</option><option value="1.5">1.5×</option></select></label><small>倍速只影响本次试听，不会正式采用。</small>`:''}`;
  }
  function maybeReadCandidateAudio(){if(alive()&&audioEligible()&&!dirty&&!busy&&!isExternallyLocked()&&candidateAudio?.key!==audioKey())void requestCandidateAudio(false);}
  async function requestCandidateAudio(generate){
    if(!alive()||busy||isExternallyLocked()||!audioEligible()||generate&&(dirty||audioLoading||candidateAudio?.status==='stale'))return;
    const row=current(),c=row.candidate,key=audioKey(),request=++audioRequest;
    candidateAudio={key,status:'loading',message:generate?'正在生成这一句的完整候选试听…':'正在读取已有候选试听…'};
    if(generate)busy=true;else audioLoading=true;
    drawCandidateAudio();updateButtons();
    try{
      const url=base+'/master/review/candidates/'+encodeURIComponent(row.id)+'/audio'+query;
      const value=generate?await api(url,'POST',{plan_id:data.plan_id,document_digest:data.document_digest,candidate_id:c.candidate_id,revision:c.revision}):await api(url);
      if(!alive()||request!==audioRequest||key!==audioKey())return;
      if((value.candidate_id&&value.candidate_id!==c.candidate_id)||(value.revision!=null&&value.revision!==c.revision)||value.status==='stale')candidateAudio={key,status:'stale',message:'候选依据已变化，试听已过期；请重新读取当前方案。'};
      else if(value.status==='ready'){
        if(value.candidate_id!==c.candidate_id||value.revision!==c.revision||!Number.isFinite(value.duration_sec)||value.duration_sec<=0||!/^\/[a-zA-Z0-9]/.test(value.audio_url)||/[\\\x00-\x1f]/.test(value.audio_url)||!/^[a-f0-9]{64}$/.test(value.audio_id)||value.preview_only!==true||value.committed!==false)throw new Error('候选试听数据不可用，请重新读取。');
        candidateAudio={...value,key};
      }else candidateAudio={key,status:'missing',message:'尚未生成候选试听。'};
    }catch(error){if(alive()&&request===audioRequest&&key===audioKey())candidateAudio={key,status:'error',message:error.message};}
    finally{if(request===audioRequest){audioLoading=false;if(generate)busy=false;if(alive()){drawCandidateAudio();updateButtons();}}}
  }
  function updateButtons(){
    const c=current()?.candidate,blocked=busy||isExternallyLocked()||Boolean(batchPanel?.isBusy()),locked=blocked||!data.can_review;
    if(find('[data-review-save]'))find('[data-review-save]').disabled=locked;
    if(find('[data-review-refresh]'))find('[data-review-refresh]').disabled=blocked;
    if(find('[data-review-reset]'))find('[data-review-reset]').disabled=blocked||!dirty;
    root.querySelectorAll('[data-review-decision]').forEach(button=>button.disabled=locked||dirty||!c||c.stale||button.dataset.reviewDecision==='accept'&&Boolean(c.blocking_issues?.length));
    root.querySelectorAll('[data-review-filter],[data-review-slot],[data-review-jump]').forEach(button=>button.disabled=blocked);
    root.querySelectorAll('textarea').forEach(input=>input.disabled=locked);
    if(find('[data-review-export]'))find('[data-review-export]').disabled=blocked||dirty||!native?.readiness?.can_export;
    if(find('[data-capcut-import]'))find('[data-capcut-import]').disabled=blocked||dirty||native?.status!=='ready'||!['available','imported'].includes(localCapcut?.status);
    root.querySelectorAll('[data-acceptance-action]').forEach(button=>button.disabled=blocked||dirty||native?.status!=='ready');
    if(find('[data-candidate-audio-generate]'))find('[data-candidate-audio-generate]').disabled=blocked||audioLoading||dirty||!audioEligible()||candidateAudio?.status==='stale';
    if(!audioPlayable())stopCandidateAudio();batchPanel?.syncLock();
  }
  function drawExport(){
    const ready=native?.status==='ready',can=Boolean(native?.readiness?.can_export),id=native?.export_id;
    const download=id&&/^[a-f0-9]{32}$/.test(id)?'/api'+base+'/master/native-export/'+id+'/files/framework-project.zip'+query:null;
    const acceptance=native?.application_acceptance||{status:'pending'};
    const acceptanceActions={pending:['opened','我已在 CapCut 打开'],opened:['saved','我已保存工程'],saved:['reopened','我已关闭并重新打开'],reopened:['accepted','确认工程验收通过']};
    const nextAcceptance=acceptanceActions[acceptance.status];
    const acceptanceBlock=!ready?'':acceptance.status==='accepted'?'<div class="notice"><strong>CapCut 应用内验收已完成</strong><p>已记录打开、保存、关闭后重开和最终确认。该记录绑定当前工程包；母版变化后必须重新验收。</p></div>':acceptance.status==='invalid'?`<div class="notice error-text"><strong>验收记录无效</strong><p>${esc(acceptance.message||'请重新生成当前工程包。')}</p></div>`:`<div class="notice"><strong>CapCut 实机验收</strong><p>请按真实操作逐步登记：打开工程 → 保存 → 关闭 CapCut 后重新打开 → 最终确认。静态校验不能代替这些操作。</p>${nextAcceptance?`<button type="button" data-acceptance-action="${nextAcceptance[0]}">${nextAcceptance[1]}</button>`:''}</div>`;
    find('[data-native-export]').innerHTML=`<section class="master-native-export"><h4>可编辑工程交付</h4><p>${native?.picture_review_required?'按当前已采用的原片与替换素材、独立分段口播、中文与泰文字幕生成待验收工程。':'原片、独立分段口播、中文与泰文字幕。全部试听确认并采用母版后，可生成工程包。'}当前适配 CapCut 9.4 格式，剪映兼容性待实机验证。</p>${native?.picture_review_required?`<p class="notice">${esc(native.explanation||'替换画面的用途、动作和品牌仍需复核，工程生成不代表内容验收通过。')}</p>`:''}${can?'':`<ul>${(native?.readiness?.blocking_reasons||['当前尚不满足导出条件']).map(reason=>`<li>${esc(reason)}</li>`).join('')}</ul>`}
      <button type="button" data-review-export ${!can||busy||dirty?'disabled':''}>${ready?'重新核验工程包':'生成 CapCut 原生工程包'}</button>
      ${ready&&download?`<a href="${esc(download)}" download>下载工程包</a><p>工程文件已生成；CapCut／剪映实机打开、保存和重开仍待验收。</p>`:''}
      ${ready?`<div><button type="button" data-capcut-import>导入本机 CapCut</button>${localCapcut?.target_root?`<p>草稿目录：${esc(localCapcut.target_root)}</p>`:''}${localCapcut?.status==='imported'?`<p role="status">已导入：${esc(localCapcut.draft_name)}</p><p>在 CapCut 首页的本地草稿中打开此名称；若列表未刷新，关闭 CapCut 后重新打开。重复导入会保留这份草稿及其中的编辑。</p><details><summary>已导入草稿位置</summary><p>${esc(localCapcut.draft_path)}</p></details>`:localCapcut?.message?`<p>${esc(localCapcut.message)}</p>`:'<p>复制素材并重建本机路径；不覆盖已有草稿。</p>'}</div>`:''}
      ${acceptanceBlock}
      ${ready&&native.draft_path?`<details><summary>本机工程位置</summary><p>${esc(native.draft_path)}</p><p>搬迁后按包内说明重建素材路径。</p></details>`:''}</section>`;
  }
  async function mutate(button){
    if(busy||isExternallyLocked())return;const row=current(),c=row?.candidate;
    if(button.dataset.acceptanceAction){
      if(dirty||native?.status!=='ready'||!native?.export_id)return;
      busy=true;updateButtons();notice('正在保存 CapCut 实机验收记录…');
      try{native=await api(base+'/master/native-export/'+native.export_id+'/application-acceptance'+query,'POST',{expected_signature:native.render_signature,action:button.dataset.acceptanceAction});if(!alive())return;drawExport();notice(native.app_open_verified?'CapCut 工程验收已完成。':'本步已记录，请完成下一项真实操作。');}
      catch(error){notice(error.message,true);}finally{busy=false;if(alive())updateButtons();}return;
    }
    if(button.hasAttribute('data-capcut-import')){
      if(dirty||native?.status!=='ready'||!['available','imported'].includes(localCapcut?.status))return;
      busy=true;updateButtons();notice('正在复制素材、重建路径并校验本机草稿…');
      try{localCapcut=await api(base+'/master/capcut-local'+query,'POST',{expected_signature:native.render_signature,expected_target:localCapcut.target_root});if(!alive())return;drawExport();notice(localCapcut.already_imported?'这份工程已导入，已有 CapCut 编辑保持不变。':'已导入本机 CapCut。请在 CapCut 首页按下方草稿名称打开核对。');}
      catch(error){notice(error.message,true);}finally{busy=false;if(alive())updateButtons();}return;
    }
    if(button.hasAttribute('data-review-export')){
      if(dirty||!native?.readiness?.can_export)return;
      busy=true;updateButtons();notice('正在校验素材并打包可编辑工程…');
      try{const result=await api(base+'/master/native-export'+query,'POST',{expected_signature:native.render_signature});if(!alive())return;native=result;localCapcut=await api(base+'/master/capcut-local'+query).catch(error=>({status:'blocked',message:error.message}));if(!alive())return;drawExport();notice(result.status==='ready'?'工程包已生成，可导入本机 CapCut。':'工程条件已变化，请重新核对。');}
      catch(error){notice(error.message,true);}finally{busy=false;if(alive())updateButtons();}return;
    }
    if(!row||!data.can_review)return;
    const decision=button.dataset.reviewDecision;
    if(decision&&(dirty||!c||c.stale||decision==='accept'&&c.blocking_issues?.length))return;
    const body={plan_id:data.plan_id,document_digest:data.document_digest,revision:c?.revision||0};
    let suffix='';
    if(decision){Object.assign(body,{candidate_id:c.candidate_id,decision,comment:'',acknowledged_warnings:[]});suffix='/decision';}
    else Object.assign(body,{zh:find('[name="candidate-zh"]').value,th:find('[name="candidate-th"]').value,notes:find('[name="candidate-notes"]').value});
    busy=true;updateButtons();notice('正在保存审核记录…');
    try{const result=await api(base+'/master/review/candidates/'+encodeURIComponent(row.id)+suffix+query,'POST',body);if(!alive())return;row.candidate=result.candidate;dirty=false;drawEditor();notice(decision?'已保存文字审核；正式口播未改变。':'候选已保存，请核对含义。');}
    catch(error){notice(error.message+'；当前输入仍保留。',true);}finally{busy=false;if(alive()){updateButtons();maybeReadCandidateAudio();}}
  }
  root.addEventListener('input',event=>{if(!busy&&!isExternallyLocked()&&event.target.matches('textarea')){dirty=true;drawCandidateAudio();updateButtons();}},{signal:signal.signal});
  root.addEventListener('click',event=>{
    const button=event.target.closest('button');if(!button||!root.contains(button)||button.disabled||busy||isExternallyLocked()||batchPanel?.isBusy())return;
    if(button.hasAttribute('data-review-refresh')){void reload();return;}
    if(button.hasAttribute('data-candidate-audio-generate')){void requestCandidateAudio(true);return;}
    if(button.dataset.reviewJump){onSelect(button.dataset.reviewJump);return;}
    if(button.hasAttribute('data-review-reset')){dirty=false;drawEditor();notice('已还原到最近保存的候选。');return;}
    if(button.dataset.reviewFilter||button.dataset.reviewSlot){
      if(dirty){notice('请先保存候选，或还原未保存编辑。',true);return;}
      if(button.dataset.reviewFilter){clearCandidateAudio();filter=button.dataset.reviewFilter;selected=null;render();}
      else{selected=button.dataset.reviewSlot;drawEditor();}return;
    }
    if(button.hasAttribute('data-review-save')||button.dataset.reviewDecision||button.hasAttribute('data-review-export')||button.hasAttribute('data-capcut-import')||button.dataset.acceptanceAction)void mutate(button);
  },{signal:signal.signal});
  async function reload(){
    if(busy||isExternallyLocked()||!alive())return;
    const fields=dirty?Object.fromEntries(['zh','th','notes'].map(key=>[key,find(`[name="candidate-${key}"]`).value])):null;
    busy=true;updateButtons();notice('正在读取最新方案，未保存文字会保留…');
    try{
      const values=await Promise.all([api(base+'/master/review'+query),api(base+'/master/native-export'+query),api(base+'/master/capcut-local'+query).catch(error=>({status:'blocked',message:error.message}))]);
      if(!alive())return;if(fields&&!values[0].slots.some(row=>row.id===selected))throw new Error('原片段已被删除或重新分段；请先复制当前候选，或还原编辑后重新读取');clearCandidateAudio();[data,native,localCapcut]=values;render();
      if(fields&&current()){for(const [key,value] of Object.entries(fields))find(`[name="candidate-${key}"]`).value=value;dirty=true;}
      notice(fields?'已读取当前方案，未保存文字仍保留；请对照当前原文再保存。':'已读取当前方案。');
    }catch(error){notice(error.message+'；当前输入仍保留。',true);}
    finally{busy=false;if(alive()){updateButtons();maybeReadCandidateAudio();}}
  }
  root.addEventListener('change',event=>{if(event.target.matches('[data-candidate-audio-rate]')&&audioPlayable()){const rate=Number(event.target.value);if([1,1.2,1.5].includes(rate)){const audio=find('[data-candidate-audio] audio');audio.playbackRate=rate;audio.preservesPitch=true;}}},{signal:signal.signal});
  root.addEventListener('play',event=>{if(event.target.matches('[data-candidate-audio] audio')&&!audioPlayable())event.target.pause();},{capture:true,signal:signal.signal});
  render();
  return {isDirty:()=>dirty,isBusy:()=>busy||audioLoading||batchLoading||Boolean(batchPanel?.isBusy()),syncLock(){if(alive()){drawCandidateAudio();updateButtons();maybeReadCandidateAudio();}},reload,dispose(){batchPanel?.dispose();stopCandidateAudio();disposed=true;audioRequest++;signal.abort();}};
}
