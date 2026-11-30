const esc=v=>String(v??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;').replaceAll("'",'&#39;');
const num=v=>Number.isFinite(v)?v.toFixed(2):'—';
const gapLabel=v=>v>0&&v<.01?v.toFixed(4):num(v);
const labels={pending:'等待处理',running:'正在处理',ready:'可对齐 · 待试听',gap:'仍超长 · 需调整',failed:'处理失败'};
export async function mountCandidateBatch({root,api,base,query,data,blocked=()=>false,onPlay=()=>{},onChanged=async()=>{}}){
  let disposed=false,busy=false,refreshing=false,state={job:null,history:null},selected=new Set(),timer=null,playing=false,playlist=[],playIndex=0;
  const signal=new AbortController(),alive=()=>!disposed&&root.isConnected,find=s=>root.querySelector(s);
  const eligible=row=>Boolean(data.can_review&&row.candidate&&!row.candidate.stale&&!row.candidate.applied&&row.candidate.status!=='rejected'&&!row.candidate.blocking_issues?.length&&row.candidate.th?.length<=180);
  const candidates=data.slots.filter(r=>r.candidate&&!r.candidate.applied);
  const locked=()=>busy||refreshing||blocked()||state.job?.status==='running';
  const approvable=()=>state.job?.status==='adopted'?[]:(state.job?.items||[]).filter(r=>r.status==='ready'&&r.auditioned&&!r.rejected&&!r.stale);
  function stop(){const video=find('[data-batch-player]');if(video){video.pause();video.removeAttribute('src');video.load();}playing=false;playlist=[];}
  function notice(message,error=false){if(alive()){find('[data-batch-notice]').textContent=message;find('[data-batch-notice]').classList.toggle('error-text',error);}}
  function render(){
    stop();
    const job=state.job,items=job?.items||[];
    root.innerHTML=`<section class="master-candidate"><h4>精简候选 · 批量重配与对齐</h4>
      <p class="master-review-help">选择候选 → 生成并对齐 → 连续试听 → 确认采用。口播最高 1.5×，画面最低 0.8×；按每句对白窗口计算，试听前保留正式母版。</p>
      <div class="actions"><button type="button" data-batch-all>全选待重配</button><button type="button" class="primary" data-batch-start>生成口播并自动对齐</button><button type="button" data-batch-adopt>确认采用已试听的 ${approvable().length} 段</button></div>
      <details><summary>候选选择 · 已选 <span data-batch-count>${selected.size}</span> / ${candidates.filter(eligible).length} 段</summary>${candidates.map(r=>`<label><input type="checkbox" data-batch-select="${esc(r.id)}" ${selected.has(r.id)?'checked':''} ${eligible(r)?'':'disabled'}>${esc(r.id+' · '+r.speaker+' · '+r.candidate.zh)}${eligible(r)?'':'（请先处理过期、含义保护或长度问题）'}</label>`).join('')||'<p>当前没有待重配候选。</p>'}</details>
      ${job?`<p role="status">${job.status==='running'?'处理中，可离开后回来查看':job.status==='adopted'?'此批次已采用到当前工程':job.status==='interrupted'?'处理已中断，可复用缓存续跑':'批次结果'} · 已处理 ${items.filter(r=>['ready','gap','failed'].includes(r.status)).length} / ${items.length} 段</p><div class="actions"><button type="button" data-batch-play-all>连续试听本次结果</button><button type="button" data-batch-retry>仅重试失败项</button></div>`:''}
      <div data-batch-preview></div><div class="master-review-list">${items.map(r=>`<article data-batch-result="${esc(r.slot_id)}"><div><strong>${esc(r.slot_id+' · '+(r.stale?'依据已变化':r.rejected?'已标记需调整':r.approved?'已确认通过':r.auditioned?'已试听 · 待确认':labels[r.status]||r.status))}</strong><p>${esc(r.zh||r.message||'')}</p>${r.row?`<small>去停顿 ${num(r.row.removed_seconds)} 秒 · 口播 ${num(r.row.voice_speed)}× · 画面 ${num(r.row.picture_speed)}× · 缺口 ${gapLabel(Math.max(r.row.gap_seconds||0,r.row.speech_overrun_seconds||0))} 秒</small>`:''}</div><div class="actions"><button type="button" data-batch-listen="${esc(r.slot_id)}" ${r.stale||!['ready','gap'].includes(r.status)||job.status==='adopted'?'disabled':''}>音画试听</button><button type="button" data-batch-approve="${esc(r.slot_id)}" ${r.stale||!r.auditioned||r.status!=='ready'||job.status==='adopted'?'disabled':''}>本段通过</button><button type="button" data-batch-reject="${esc(r.slot_id)}" ${r.stale||!['ready','gap'].includes(r.status)||job.status==='adopted'?'disabled':''}>需调整</button></div></article>`).join('')}</div>
      <div class="actions"><button type="button" data-batch-refresh>刷新处理进度</button>${state.history?`<button type="button" data-batch-restore>${state.history.action==='undo'?'撤销本次采用':'恢复本次采用'}</button>`:''}</div><output role="status" data-batch-notice></output></section>`;
    syncLock();
  }
  function syncLock(){
    if(!alive())return;
    find('[data-batch-all]').disabled=locked()||!candidates.some(eligible);
    find('[data-batch-start]').disabled=locked()||!selected.size;
    find('[data-batch-adopt]').disabled=locked()||!approvable().length;
    find('[data-batch-refresh]').disabled=busy||refreshing||blocked();
    root.querySelectorAll('[data-batch-select]').forEach(el=>el.disabled=locked()||!eligible(candidates.find(r=>r.id===el.dataset.batchSelect)));
    for(const name of ['play-all','retry','restore']){const b=find('[data-batch-'+name+']');if(b)b.disabled=locked()||(name==='retry'&&!state.job?.items.some(r=>['failed','pending','running'].includes(r.status)))||(name==='play-all'&&(state.job?.status==='adopted'||!state.job?.items.some(r=>!r.stale&&['ready','gap'].includes(r.status))));}
    root.querySelectorAll('[data-batch-listen],[data-batch-approve],[data-batch-reject]').forEach(b=>{
      const r=state.job.items.find(r=>r.slot_id===(b.dataset.batchListen||b.dataset.batchApprove||b.dataset.batchReject));
      b.disabled=locked()||r.stale||!['ready','gap'].includes(r.status)||state.job.status==='adopted'||(b.hasAttribute('data-batch-approve')&&(!r.auditioned||r.status!=='ready'));
    });
    if(blocked()||busy||state.job?.status==='running')stop();
  }
  function schedule(){clearTimeout(timer);if(alive()&&state.job?.status==='running')timer=setTimeout(()=>void refresh(),2000);}
  async function refresh(){
    if(!alive()||busy||refreshing)return;
    refreshing=true;syncLock();
    try{const next=await api(base+'/master/candidate-batch'+query);if(!alive())return;state=next;render();schedule();}
    catch(e){if(alive()){notice(e.message+'；已有结果保留，可刷新重试。',true);clearTimeout(timer);}}
    finally{refreshing=false;if(alive())syncLock();}
  }
  async function mutate(fn){
    if(locked())return;busy=true;syncLock();notice('正在处理…');
    try{await fn();if(alive())render();}
    catch(e){notice(e.message,true);}
    finally{busy=false;if(alive()){syncLock();schedule();}}
  }
  async function decide(sid,action){
    const value=await api(base+'/master/candidate-batch/'+state.job.id+'/review'+query,'POST',{slot_id:sid,action});
    if(alive())state.job=value;
  }
  function play(sid,continuous=false){
    if(locked())return;
    stop();onPlay();
    playlist=continuous?state.job.items.filter(r=>!r.stale&&['ready','gap'].includes(r.status)).map(r=>r.slot_id):[sid];
    playIndex=0;void playNext();
  }
  async function playNext(){
    if(!alive()||locked()||playIndex>=playlist.length){playing=false;return;}
    const sid=playlist[playIndex],r=state.job.items.find(x=>x.slot_id===sid),jobId=state.job.id;
    if(!r||!/^\/(?!\/)/.test(r.preview_url)||/[\\\x00-\x1f]/.test(r.preview_url)){notice('试听地址无效',true);return;}
    playing=true;
    find('[data-batch-preview]').innerHTML=`<h4>${esc(sid)} · 音画对照</h4><video style="display:block;width:100%;max-height:60vh;background:var(--ink,#111827)" data-batch-player controls playsinline preload="metadata" src="${esc(r.preview_url)}"></video><p>${esc(r.zh)}</p><p lang="th">${esc(r.th)}</p><p class="master-review-help">${r.status==='gap'?'本段仍超长，缺画面部分显示黑屏，不可采用。':'完整播放只记录已试听；点击确认采用才会更新正式工程。'} 检测到的低音量停顿已缩短，仍需听辨词尾和语气。</p>`;
    const video=find('[data-batch-player]');let ranges=[],last=null;
    const active=()=>alive()&&playing&&find('[data-batch-player]')===video&&state.job?.id===jobId&&!blocked();
    video.addEventListener('seeking',()=>{last=null;});
    video.addEventListener('playing',()=>{last={t:video.currentTime,w:performance.now()};});
    video.addEventListener('pause',()=>{last=null;});
    video.addEventListener('timeupdate',()=>{
      if(!active()){video.pause();return;}
      const now=video.currentTime,wall=performance.now();
      if(last&&now>=last.t&&now-last.t<1&&wall-last.w>=0&&(now-last.t)<=((wall-last.w)/1000+.15)&&video.playbackRate<=1.01)ranges.push([last.t,now]);
      last={t:now,w:wall};
    });
    video.addEventListener('error',()=>notice('本段音画试听加载失败，请刷新重试；不会记录为已试听。',true));
    video.addEventListener('ended',async()=>{
      if(!active())return;
      ranges.sort((a,b)=>a[0]-b[0]);let covered=0,end=0;
      for(const [a,b]of ranges){covered+=Math.max(0,b-Math.max(a,end));end=Math.max(end,b);}
      if(!Number.isFinite(video.duration)||covered<video.duration-.35||covered<video.duration*.9){notice('存在跳播或未完整播放，请完整试听后再确认。',true);return;}
      try{await decide(sid,'audition');if(!active())return;playIndex++;if(playIndex<playlist.length)await playNext();else{playing=false;render();notice('本次已完整试听。请标记异常；确认采用只包含无差值且未标记异常的已试听片段。');}}
      catch(e){notice(e.message,true);}
    });
    try{await video.play();}catch{notice('点击播放器播放即可开始试听。');}
  }
  root.addEventListener('change',e=>{const sid=e.target.dataset.batchSelect;if(!sid||locked())return;if(e.target.checked)selected.add(sid);else selected.delete(sid);find('[data-batch-count]').textContent=selected.size;syncLock();},{signal:signal.signal});
  root.addEventListener('click',e=>{
    const b=e.target.closest('button');if(!b||!root.contains(b)||b.disabled)return;
    if(b.hasAttribute('data-batch-refresh')){void refresh();return;}
    if(locked())return;
    if(b.hasAttribute('data-batch-all')){selected=new Set(candidates.filter(eligible).map(r=>r.id));render();return;}
    if(b.hasAttribute('data-batch-refresh')){void refresh();return;}
    if(b.hasAttribute('data-batch-play-all')){play(null,true);return;}
    if(b.dataset.batchListen){play(b.dataset.batchListen);return;}
    if(b.dataset.batchApprove||b.dataset.batchReject){void mutate(()=>decide(b.dataset.batchApprove||b.dataset.batchReject,b.dataset.batchApprove?'approve':'reject'));return;}
    if(b.hasAttribute('data-batch-start')||b.hasAttribute('data-batch-retry')){
      const retry=b.hasAttribute('data-batch-retry');
      const rows=retry?state.job.items.map(r=>({slot_id:r.slot_id,candidate_id:r.body.candidate_id,revision:r.body.revision})):candidates.filter(r=>selected.has(r.id)&&eligible(r)).map(r=>({slot_id:r.id,candidate_id:r.candidate.candidate_id,revision:r.candidate.revision}));
      const body={plan_id:retry?state.job.items[0].body.plan_id:data.plan_id,document_digest:retry?state.job.items[0].body.document_digest:data.document_digest,items:rows};
      void mutate(async()=>{const job=await api(base+'/master/candidate-batch'+query,'POST',body);if(alive())state.job=job;});return;
    }
    if(b.hasAttribute('data-batch-adopt')){
      const ids=approvable().map(r=>r.slot_id);
      void mutate(async()=>{for(const sid of ids)if(!state.job.items.find(r=>r.slot_id===sid).approved)await decide(sid,'approve');await api(base+'/master/candidate-batch/'+state.job.id+'/adopt'+query,'POST',{slot_ids:ids});await onChanged();});return;
    }
    if(b.hasAttribute('data-batch-restore'))void mutate(async()=>{await api(base+'/master/candidate-batch/restore'+query,'POST',{operation_id:state.history.operation_id,direction:state.history.action});await onChanged();});
  },{signal:signal.signal});
  render();await refresh();
  return {isBusy:()=>busy||refreshing||playing||state.job?.status==='running',syncLock,dispose(){stop();disposed=true;clearTimeout(timer);signal.abort();}};
}
