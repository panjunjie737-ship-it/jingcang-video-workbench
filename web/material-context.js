// Original context is read-only. Playing or seeking never submits a review decision.
export function playbackWindow(d,duration,mode){
  if(!Number.isFinite(duration)||duration<=0||![d.clip_start,d.clip_end,d.context_start,d.context_end].every(Number.isFinite)
    ||d.clip_start<0||d.clip_end<=d.clip_start||d.context_start<0||d.context_start>d.clip_start||d.context_end<d.clip_end||d.clip_end>duration+.05)
    throw new Error('原片时长或切分区间不一致，不能按旧位置核对');
  return mode==='clip'?[d.clip_start,Math.min(d.clip_end,duration)]:[d.context_start,Math.min(d.context_end,duration)];
}
export function frameScope(time,d){return time<d.clip_start?'片段之前':time>=d.clip_end?'片段之后':'当前片段';}
export function cutWindow(d,duration,time){
  const [start,end]=playbackWindow(d,duration,'clip');
  if(!Number.isFinite(time)||time<=start||time>=end)throw new Error('跳变位置不属于当前片段，请重新核验');
  return [Math.max(start,Math.round((time-.6)*1e6)/1e6),Math.min(end,Math.round((time+.6)*1e6)/1e6)];
}
export function stopAtBoundary(video,window){
  if(!window||video.seeking||video.currentTime<window[1])return false;
  video.pause();video.currentTime=window[1];return true;
}

export async function openSourceContext(ctx,endpoint,runId,sample,button){
  const original=button.textContent;button.disabled=true;button.textContent='正在核对原片…';
  let data;
  try{
    data=await ctx.api(endpoint+'/context/'+encodeURIComponent(sample.id)+'?run_id='+encodeURIComponent(runId));
    if(!button.isConnected||!ctx.isCurrent())return;
    const {esc}=ctx;
    const cuts=Array.isArray(data.cut_points)?data.cut_points:[];
    const cutControls=cuts.length?`<p>检测到 ${cuts.length} 处画面变化，点击核对前后各最多 0.6 秒。画面变化不等于错切或不合格。</p><div class="actions">${cuts.map((c,i)=>`<button data-cut-play="${i}" disabled>核对跳变 ${i+1} · 片内 ${Number(c.relative_time).toFixed(2)} 秒</button>`).join('')}</div>`:`<p class="muted">${data.cut_evidence_status==='available'?'未检测到片内跳变；仍需核对动作完整性。':'暂无与当前片段匹配的跳变证据，仍可播放原片核对。'}</p>`;
    ctx.openDialog('原片前后对照',`<section data-source-context><p>切割区间 <strong>${data.clip_start.toFixed(2)}–${data.clip_end.toFixed(2)} 秒</strong>。默认播放前后各最多 2 秒；标记“片段之前/之后”的内容不属于当前素材。</p><video class="evaluation-preview-video" controls preload="metadata" src="${esc(data.video_url)}"></video><p role="status">正在定位原片…</p><div class="actions"><button data-context-play disabled>播放前后画面</button><button data-clip-play disabled>只播放切割区间</button></div>${cutControls}<p class="muted">这里只核对画面与动作；关闭后仍在原位置，分类、备注和审核状态保持原样。</p></section>`);
    const panel=document.querySelector('#dialog [data-source-context]');if(!panel)return;
    const dialog=panel.closest('dialog'),video=panel.querySelector('video'),status=panel.querySelector('[role=status]');
    const buttons=[...panel.querySelectorAll('button')];let active=null,closed=false,frameId=null,finished=false,focusCut=null;
    const fail=message=>{video.pause();active=null;status.textContent=message;buttons.forEach(b=>b.disabled=true);};
    const stop=()=>{if(closed)return;closed=true;video.pause();if(frameId!==null)video.cancelVideoFrameCallback?.(frameId);video.removeAttribute('src');video.load();};
    dialog.addEventListener('close',stop,{once:true});
    const update=()=>{
      if(closed)return;
      if(stopAtBoundary(video,active)){active=null;finished=true;}
      status.textContent=`原片 ${video.currentTime.toFixed(2)} 秒 · ${frameScope(video.currentTime,data)} · 切割区间 ${data.clip_start.toFixed(2)}–${data.clip_end.toFixed(2)} 秒`;
      if(focusCut!==null)status.textContent+=` · 跳变${video.currentTime<focusCut?'前':'后'}`;
      if(finished)status.textContent+=' · 本次对照播放结束';
    };
    const tick=()=>{update();if(!closed&&video.requestVideoFrameCallback)frameId=video.requestVideoFrameCallback(tick);};
    const play=(mode,cut=null)=>{
      try{active=mode==='cut'?cutWindow(data,video.duration,cut):playbackWindow(data,video.duration,mode);}catch(error){fail(error.message);return;}
      focusCut=mode==='cut'?cut:null;
      finished=false;video.currentTime=active[0];video.play().catch(()=>{status.textContent='已定位，请点击视频播放键继续。';});
    };
    video.addEventListener('loadedmetadata',()=>{
      if(closed)return;
      try{playbackWindow(data,video.duration,'context');buttons.forEach(b=>b.disabled=false);play('context');tick();}
      catch(error){fail(error.message);}
    },{once:true});
    video.addEventListener('timeupdate',update);
    video.addEventListener('error',()=>{if(!closed)fail('原片暂不可播放，请检查磁盘或视频格式；现有审核保留。');});
    panel.querySelector('[data-context-play]').onclick=()=>play('context');
    panel.querySelector('[data-clip-play]').onclick=()=>play('clip');
    panel.querySelectorAll('[data-cut-play]').forEach(b=>{b.onclick=()=>play('cut',cuts[Number(b.dataset.cutPlay)].source_time);});
  }catch(error){
    if(button.isConnected){const message=button.parentElement.querySelector('[data-context-error]');if(message)message.textContent=error.message;}
  }finally{if(button.isConnected){button.disabled=false;button.textContent=original;}}
}
