import {getWorkflowView, saveWorkflowView} from './workflow-context.js';
const modes = {locked: '保留原片', replaceable: '允许替换', review: '待确认'};
const AUDIO_RATE = 32000;
const finite = value => typeof value === 'number' && Number.isFinite(value);
const seconds = value => finite(value) ? `${value.toFixed(2)} 秒` : '等待音轨';
const clock = value => {
  if (!finite(value)) return '—';
  const tenths = Math.round(Math.max(0, value) * 10);
  return `${Math.floor(tenths / 600).toString().padStart(2, '0')}:${((tenths % 600) / 10).toFixed(1).padStart(4, '0')}`;
};
export const trackOrder = ['zh', 'th', 'reference', 'picture', 'voice', 'sfx', 'bgm'];
export function alignmentVisualState(row) {
  if(row?.status==='red'||row?.gap_seconds>.03)return 'red';
  if(row?.status==='pending')return 'pending';
  return row?.review_status==='confirmed'?'confirmed':row?.status||'green';
}
export function hasTiming(slot) {
  return finite(slot?.start) && finite(slot?.end) && slot.start >= 0 && slot.end > slot.start;
}
export function slotAt(slots, time) {
  if (!finite(time)) return -1;
  // HTMLMediaElement may report a requested boundary rounded to microseconds.
  // Compare the stored 32 kHz sample positions, not inconsistent float precision.
  const sample = Math.round(time * AUDIO_RATE);
  return slots.findIndex(slot => hasTiming(slot) && sample >= Math.round(slot.start * AUDIO_RATE) && sample < Math.round(slot.end * AUDIO_RATE));
}
export function safeAlignmentPlan(data) {
  const plan=data?.alignment?.plan;
  if (!plan || plan.version!=='anchored-master-alignment-v2' || plan.stale ||
      plan.source_signature!==data.audio_signature || plan.document_digest!==data.document_digest ||
      !Array.isArray(plan.slots) || !plan.slots.length ||
      plan.slots.some(row=>!finite(row.picture_speed)||row.picture_speed<.8||row.picture_speed>1||!finite(row.gap_seconds))) return null;
  return plan;
}
export function alignmentSlot(slot,row) {
  const covered=Math.min(row.duration,row.source_duration/row.picture_speed);
  return {...slot,start:row.start,end:row.end,duration:row.duration,
    master_reference_start:row.source_start,master_reference_end:row.source_end,
    master_covered_duration:covered,master_gap_duration:Math.max(0,row.gap_seconds),master_excess_duration:0,
    picture_playback_rate:row.picture_speed,speech_start:row.speech_start,speech_end:row.speech_end};
}
export function speechVisible(slot,time) {
  return !finite(slot.speech_start) || !finite(slot.speech_end) || time>=slot.speech_start && time<slot.speech_end;
}
export function pictureAt(slot, time, available = true) {
  const referenceStart = finite(slot.master_reference_start) ? slot.master_reference_start : slot.reference_start;
  const playbackRate = finite(slot.picture_playback_rate) ? slot.picture_playback_rate : 1;
  if (playbackRate < .8 || playbackRate > 1) return {gap:true,sourceTime:null};
  const valid = hasTiming(slot) && finite(referenceStart) && finite(time) && Math.round(time * AUDIO_RATE) >= Math.round(slot.start * AUDIO_RATE) && Math.round(time * AUDIO_RATE) < Math.round(slot.end * AUDIO_RATE);
  const offset = valid ? Math.max(0, (Math.round(time * AUDIO_RATE) - Math.round(slot.start * AUDIO_RATE)) / AUDIO_RATE) : 0;
  const covered = valid ? pictureCovered(slot) : 0;
  const result = {gap: !available || !valid || offset >= covered, sourceTime: available && valid && offset < covered ? referenceStart + offset * playbackRate : null};
  if (playbackRate !== 1) result.playbackRate = playbackRate;
  return result;
}
const mediaUrl = value => typeof value === 'string' && /^\/(?!\/)/.test(value) && !/[\x00-\x1f]/.test(value);
export function masterPictureAt(slot, time, reference, plan = {}) {
  const gap = (reason, blocked = false) => ({gap:true, blocked, kind:'gap', url:null, sourceTime:null, reason});
  const groupId = slot?.master_group_id || slot?.picture_group_id;
  const groupMedia = (plan.group_media || []).filter(row => row.group_id === groupId);
  if (groupMedia.length) {
    const media = groupMedia[0];
    if (groupMedia.length !== 1 || plan.stale || media.stale || !media.applied || !media.available || media.mapping !== 'identity-pts-v1' || !mediaUrl(media.url)) return gap('剧情净版绑定已失效，请重新核对。', true);
    const frame = pictureAt(slot, time, true);
    const sourceStart = finite(slot.master_reference_start) ? slot.master_reference_start : slot.reference_start;
    const sourceEnd = finite(slot.master_reference_end) ? slot.master_reference_end : sourceStart + pictureCovered(slot);
    if (!finite(media.source_start) || !finite(media.source_end) || sourceStart < media.source_start || sourceEnd > media.source_end + 1e-7) return gap('剧情净版区间与保留剧情不一致。', true);
    return frame.gap ? gap('当前位置没有剧情画面。') : {...frame, blocked:false, kind:'reference', url:media.url, sourceStart, sourceEnd, key:`group:${groupId}:${media.variant_sha256}:${media.mapping_signature}`, pendingReview:true};
  }
  const assigned = slot?.picture_plan;
  if (!isGroupLocked(slot) && assigned && !['unassigned','locked'].includes(assigned.status)) {
    if (assigned.stale || assigned.status === 'stale' || plan.stale) return gap('画面安排已过期，请重新核对后再播放。', true);
    if (assigned.status !== 'assigned' || !assigned.applied || !Array.isArray(assigned.segments)) return gap('画面安排尚未生效。', true);
    if (!hasTiming(slot) || slotAt([slot],time) < 0) return gap('当前位置没有画面。');
    const matches = assigned.segments.filter(segment => slotAt([segment],time) === 0);
    if (!matches.length) return gap('这段口播还缺画面。');
    if (matches.length !== 1) return gap('画面安排区间重叠，请重新核对。',true);
    const segment = matches[0];
    if (segment.kind === 'gap') return gap('这段口播还缺画面。');
    if (!['asset','reference'].includes(segment.kind) || !mediaUrl(segment.url) || !finite(segment.source_start) || !finite(segment.source_end) || segment.source_start < 0 || segment.source_end <= segment.source_start) return gap('画面文件或区间无效，请重新核对。',true);
    const offset = Math.max(0,(Math.round(time*AUDIO_RATE)-Math.round(segment.start*AUDIO_RATE))/AUDIO_RATE);
    if (offset >= segment.source_end-segment.source_start) return gap('当前素材时长不足。');
    return {gap:false, blocked:false, kind:segment.kind, url:segment.url, sourceTime:segment.source_start+offset,
      sourceStart:segment.source_start, sourceEnd:Math.min(segment.source_end,segment.source_start+segment.end-segment.start),
      key:`${plan.signature || ''}:${segment.kind}:${segment.url}:${segment.start}:${segment.end}:${segment.source_start}:${segment.source_end}`, pendingReview:segment.pending_review !== false};
  }
  const frame = pictureAt(slot,time,Boolean(reference?.available && mediaUrl(reference.url)));
  const sourceStart=finite(slot.master_reference_start)?slot.master_reference_start:slot.reference_start;
  const sourceEnd=finite(slot.master_reference_end)?slot.master_reference_end:sourceStart+pictureCovered(slot);
  return frame.gap ? gap('这段口播还缺原片画面。') : {...frame, sourceStart, sourceEnd, blocked:false, kind:'reference', url:reference.url, key:`reference:${reference.url}:${frame.playbackRate || 1}`, pendingReview:true};
}

function waitForPicture(video, predicate, signal, timeout) {
  return new Promise((resolve,reject) => {
    const events=['loadedmetadata','loadeddata','canplay','seeked','progress'];
    let timer;
    const clean=()=>{events.forEach(event=>video.removeEventListener(event,check));video.removeEventListener('error',fail);signal.removeEventListener('abort',abort);clearTimeout(timer);};
    const check=()=>{if(predicate()){clean();resolve();}};
    const fail=()=>{clean();reject(new Error('画面文件读取失败。'));};
    const abort=()=>{clean();reject(new Error('cancelled'));};
    if(signal.aborted)return abort();
    events.forEach(event=>video.addEventListener(event,check));video.addEventListener('error',fail);signal.addEventListener('abort',abort,{once:true});
    timer=setTimeout(()=>{clean();reject(new Error('画面加载超时，请重试。'));},timeout);
    if(video.error)fail();else check();
  });
}

// One picture element, one active narration clock. A media transition holds both
// clocks until metadata, seeking and decoded picture are ready. Older promises
// cannot restart playback after pause, navigation or a newer segment selection.
export function createPictureTransport(video, {mayPlay, onState=()=>{}, onError=()=>{}, timeout=15000} = {}) {
  let generation=0, pending=null, currentKey=null, latest=null, disposed=false, videoFrameId=null;
  const isRunning=clock=>!disposed && Boolean(mayPlay?.(clock));
  function cancel(){generation++;pending?.abort.abort();pending=null;if(videoFrameId!==null){video.cancelVideoFrameCallback?.(videoFrameId);videoFrameId=null;}}
  function stop(){cancel();video.pause();latest=null;}
  function fail(error, frame, clock){cancel();video.pause();clock?.pause();onState('error',frame);onError(error,frame);}
  function update(frame, clock, rate=1, force=false){
    if(disposed)return Promise.resolve(false);
    latest={frame,clock,rate};
    if(frame.blocked){fail(new Error(frame.reason),frame,clock);return Promise.resolve(false);}
    if(frame.gap){
      if(pending?.key==='gap' && pending.clock===clock && !force)return pending.promise;
      cancel();video.pause();onState('gap',frame);
      const token=generation;
      if(isRunning(clock) && clock.paused){
        const job={key:'gap',clock,abort:new AbortController(),promise:null};pending=job;
        job.promise=Promise.resolve(clock.play()).then(()=>{if(token!==generation)return false;if(!isRunning(clock)){clock.pause();return false;}return true;}).catch(error=>{if(token===generation)fail(error,frame,clock);return false;}).finally(()=>{if(pending===job)pending=null;});
        return job.promise;
      }
      return Promise.resolve(true);
    }
    const key=frame.key || `${frame.kind}:${frame.url}`;
    if(pending && pending.key===key && pending.clock===clock && !force)return pending.promise;
    const changed=currentKey!==key || video.getAttribute('src')!==frame.url || Boolean(video.error) || force && video.readyState===0 && !pending;
    // Keep explicit seeks inside the selected half-open source interval. The
    // 15 ms playback tolerance must never retain an excluded boundary frame.
    const target=finite(frame.sourceEnd)?Math.max(frame.sourceStart || 0,Math.min(frame.sourceTime,frame.sourceEnd-1/AUDIO_RATE)):frame.sourceTime;
    const outside=finite(frame.sourceEnd)&&video.currentTime>=frame.sourceEnd || finite(frame.sourceStart)&&video.currentTime<frame.sourceStart;
    const drift=Math.abs((video.currentTime || 0)-target);
    const ready=!changed && video.readyState>=2 && !video.seeking;
    video.playbackRate=rate*(finite(frame.playbackRate)?frame.playbackRate:1);video.preservesPitch=true;
    if(!force && !outside && ready && drift<=.18 && (!isRunning(clock) || !video.paused && !clock.paused)){
      // A segment-end pause can cancel a pending load after the picture has
      // decoded. Reconcile its mask even when this update needs no new seek.
      onState('ready',frame);return Promise.resolve(true);
    }
    cancel();const token=generation, abort=new AbortController();
    video.pause();clock.pause();onState('loading',frame);
    if(changed){video.setAttribute('src',frame.url);video.load();currentKey=key;}
    const job={key,clock,abort,promise:null};pending=job;
    const current=()=>!disposed && token===generation && !abort.signal.aborted;
    job.promise=(async()=>{
      try{
        await waitForPicture(video,()=>video.readyState>=1,abort.signal,timeout);
        if(!current())return false;
        if(force || outside || Math.abs(video.currentTime-target)>.015 || changed)video.currentTime=target;
        await waitForPicture(video,()=>video.readyState>=2 && !video.seeking,abort.signal,timeout);
        if(!current())return false;
        video.playbackRate=(latest?.rate || rate)*(finite(latest?.frame?.playbackRate)?latest.frame.playbackRate:finite(frame.playbackRate)?frame.playbackRate:1);
        if(isRunning(clock)){
          await video.play();
          if(!current())return false;
          if(!isRunning(clock)){video.pause();return false;}
          await clock.play();
          if(!current())return false;
          if(!isRunning(clock)){clock.pause();video.pause();return false;}
        }
        onState('ready',frame);if(isRunning(clock))watchFrame(token);return true;
      }catch(error){if(current())fail(error,frame,clock);return false;}
      finally{if(pending===job)pending=null;}
    })();
    return job.promise;
  }
  const buffer=()=>{if(latest && !pending && !latest.frame.gap && video.readyState<3 && isRunning(latest.clock))update(latest.frame,latest.clock,latest.rate,true);};
  const mediaError=()=>{if(latest && !pending && !latest.frame.gap)fail(new Error('画面文件读取失败。'),latest.frame,latest.clock);};
  // Frame callbacks can arrive before the next animation tick. Hold and hide
  // an out-of-range decoded frame; the next tick maps the held narration time.
  function watchFrame(token){
    if(disposed || token!==generation || videoFrameId!==null || !video.requestVideoFrameCallback)return;
    videoFrameId=video.requestVideoFrameCallback((now,metadata)=>{
      if(disposed || token!==generation)return;
      videoFrameId=null;
      if(latest && !pending && !latest.frame.gap && finite(latest.frame.sourceEnd) && metadata.mediaTime>=latest.frame.sourceEnd && isRunning(latest.clock)){
        video.pause();latest.clock.pause();onState('loading',latest.frame);
      }
      watchFrame(token);
    });
  }
  video.addEventListener('waiting',buffer);video.addEventListener('stalled',buffer);video.addEventListener('error',mediaError);
  return {update,stop,dispose(){stop();disposed=true;video.removeEventListener('waiting',buffer);video.removeEventListener('stalled',buffer);video.removeEventListener('error',mediaError);}};
}
export function pictureCovered(slot) {
  if (!isGroupLocked(slot) && slot.picture_plan && !['locked','unassigned'].includes(slot.picture_plan.status)) {
    const plan=slot.picture_plan;
    if(plan.stale || plan.status!=='assigned' || !plan.applied || !hasTiming(slot))return 0;
    const covered=(plan.segments || []).reduce((sum,segment)=>{
      if(!['asset','reference'].includes(segment.kind) || !hasTiming(segment) || !mediaUrl(segment.url) || !finite(segment.source_start) || !finite(segment.source_end))return sum;
      const duration=Math.max(0,Math.min(segment.end,slot.end)-Math.max(segment.start,slot.start));
      return sum+Math.min(duration,Math.max(0,segment.source_end-segment.source_start));
    },0);
    return Math.round(Math.min(slot.end-slot.start,covered)*AUDIO_RATE)/AUDIO_RATE;
  }
  const coverage = finite(slot.master_covered_duration) ? slot.master_covered_duration : slot.covered_duration;
  return hasTiming(slot) && finite(coverage) ? Math.min(slot.end - slot.start, Math.max(0, coverage)) : 0;
}
export function pictureGap(slot) {
  if (!hasTiming(slot)) return null;
  if (!isGroupLocked(slot) && slot.picture_plan && !['locked','unassigned'].includes(slot.picture_plan.status)) return Math.max(0,Math.round((slot.end-slot.start-pictureCovered(slot))*AUDIO_RATE)/AUDIO_RATE);
  if (finite(slot.master_gap_duration)) return Math.max(0, Math.round(slot.master_gap_duration * AUDIO_RATE) / AUDIO_RATE);
  return Math.max(0, Math.round((slot.end-slot.start-pictureCovered(slot))*AUDIO_RATE) / AUDIO_RATE);
}
export function isGroupLocked(slot) {
  return Boolean(slot.master_group_id || slot.picture_group_id);
}
const modeLabel = slot => isGroupLocked(slot) ? '连续剧情组保留' : modes[slot.mode];
export function waveformForSlot(peaks, slot, duration) {
  if (!Array.isArray(peaks) || !hasTiming(slot) || !finite(duration) || duration <= 0) return [];
  // These are actual peak bins from the source WAV, sliced by the real slot time.
  // They are an overview, not phoneme positions or generated decorative waves.
  const start = Math.max(0, Math.floor(slot.start / duration * peaks.length));
  const end = Math.min(peaks.length, Math.ceil(slot.end / duration * peaks.length));
  return peaks.slice(start, end).map(value => finite(value) ? Math.max(0, Math.min(1, value)) : 0);
}
export function sourceTimeForPreview(editMap, time) {
  if (!Array.isArray(editMap) || !finite(time) || time < 0) return null;
  const sample = Math.round(time * AUDIO_RATE);
  const region = editMap.find(piece => sample >= Math.round(piece.preview_start * AUDIO_RATE) && sample < Math.round(piece.preview_end * AUDIO_RATE));
  if (region) return region.source_start + (sample / AUDIO_RATE - region.preview_start) * (region.source_end - region.source_start) / (region.preview_end - region.preview_start);
  const last = editMap.at(-1);
  return last && sample === Math.round(last.preview_end * AUDIO_RATE) ? last.source_end : null;
}
export function masterSlots(data) {
  return data.slots.map(slot => ({...slot, voice_start: slot.start, voice_end: slot.end,
    start: finite(slot.master_start) ? slot.master_start : slot.start,
    end: finite(slot.master_end) ? slot.master_end : slot.end,
    ...(isGroupLocked(slot) ? {mode:'locked'} : {})}));
}
function waveMarkup(peaks, label) {
  if (!peaks.length) return '<span class="master-wave-empty">波形未就绪</span>';
  return `<svg viewBox="0 0 ${peaks.length} 32" preserveAspectRatio="none" role="img" aria-label="${label}">${peaks.map((peak, index) => `<path d="M${index + .5},${16 - peak * 14}v${Math.max(.4, peak * 28)}"/>`).join('')}</svg>`;
}

export function masterBgmState(finishing) {
  if (!finishing || typeof finishing.saved !== 'boolean' || (!Array.isArray(finishing.bgm_segments) && !finishing.bgm)) return {configured:false,regions:[],status:'配乐状态暂不可用',action:'到配乐页查看'};
  if (!finishing.saved) return {configured:false,regions:[],status:'尚未保存采用',action:'到配乐页设置'};
  const source=Array.isArray(finishing.bgm_segments)?finishing.bgm_segments:[finishing.bgm];
  const regions=source.filter(item=>item.enabled).map((item,index)=>({...item,
    name:finishing.music?.find(music=>music.id===item.asset_id)?.name||`配乐 ${index+1}`,
    validRange:finite(item.start)&&finite(item.end)&&item.start>=0&&item.end>item.start}));
  const validRange=regions.length>0&&regions.every(item=>item.validRange);
  return {configured:regions.length>0,regions,validRange,start:regions[0]?.start,end:regions.at(-1)?.end,
    status:finishing.stale?'设置需更新':!regions.length?'未启用配乐':validRange?`已安排 ${regions.length} 段`:'配乐区间需核对',action:'到配乐页试听'};
}
export function masterEffectState(finishing,catalog=[]) {
  if(!finishing||typeof finishing.saved!=='boolean')return {configured:false,regions:[],status:'音效状态暂不可用',action:'到声音页查看'};
  if(!finishing.saved)return {configured:false,regions:[],status:'尚未保存采用',action:'到声音页设置'};
  const regions=(finishing.effects||[]).filter(item=>item.enabled).map((item,index)=>{
    const definition=catalog.find(entry=>entry.id===item.asset_id),duration=definition?.duration;
    const end=finite(duration)&&duration>0&&finite(item.start)?item.start+duration:null;
    return {...item,end,name:definition?.name||`提示音 ${index+1}`,validRange:finite(item.start)&&item.start>=0&&finite(end)&&end>item.start};
  });
  return {configured:regions.length>0,regions,status:finishing.stale?'设置需更新':!regions.length?'未启用提示音':regions.every(item=>item.validRange)?`已安排 ${regions.length} 处`:'提示音时长待核对',action:'到声音页试听'};
}
export function masterPackagingSummary(finishing){
  if(!finishing?.saved||!finishing.packaging?.enabled)return '';
  const {start,end}=finishing.packaging_resolved||{};
  if(!finite(start)||!finite(end)||start<0||end<=start)return '商品与优惠：起点待核对';
  return `商品与优惠：${clock(start)}–${clock(end)}${finishing.stale?' · 设置需更新':''}`;
}

export async function renderMaster(ctx, product, identifier, options = {}) {
  if (!document.querySelector('link[data-master-style]')) {
    const css = document.createElement('link');
    css.rel = 'stylesheet'; css.href = '/static/master-workspace.css'; css.dataset.masterStyle = '';
    document.head.append(css);
  }
  const {root, api, esc, navigate, isCurrent} = ctx, enc = encodeURIComponent;
  const base = '/browser/production/' + enc(identifier), query = '?product_id=' + enc(product.product_id);
  const route = 'products/source/' + enc(product.product_id) + '/production/' + enc(identifier);
  const alive = () => isCurrent() && root.isConnected;
  root.innerHTML = '<p role="status">正在读取口播、原片区间和母版标记…</p>';
  let [data, finishing] = await Promise.all([
    api(base + '/master' + query),
    api(base + '/finishing' + query).catch(() => null)
  ]);
  if (!alive()) return;
  let referenceCandidates=[];
  if(!data.reference.available){
    const listing=await api('/browser/intake'+query).catch(()=>({items:[]}));
    if(!alive())return;
    referenceCandidates=(listing.items||[]).filter(item=>item.status==='ready');
  }
  let effectCatalog=[];
  if(finishing?.saved && finishing.effects?.some(item=>item.enabled)){
    const catalog=await api(base+'/finishing/effects'+query).catch(()=>null);
    if(!alive())return;
    effectCatalog=catalog?.items||[];
  }
  const alignment = data.alignment || {applied:false, plan:null};
  const alignmentPlan = safeAlignmentPlan(data);
  const alignmentSummary = alignment.applied ? alignment.summary : alignmentPlan?.summary;
  let alignmentReady = alignmentPlan?.status === 'ready' && !alignmentPlan?.summary?.red && alignmentPlan.slots.every(row=>row.review_status==='confirmed');
  const alignmentPreviewAvailable = Boolean(alignmentPlan?.preview_url && alignmentPlan?.slots?.length);
  const normalizedSlots = masterSlots(data); data.slots = normalizedSlots;
  let masterAudio = data.master_audio || data.audio;
  if (!alignment.applied && alignmentPreviewAvailable) {
    const planned = new Map(alignmentPlan.slots.map(row => [row.id, row]));
    data.slots.forEach(slot => {
      const row = planned.get(slot.id); if (!row) return;
      Object.assign(slot, alignmentSlot(slot,row));
    });
    masterAudio = {...masterAudio, url:alignmentPlan.preview_url, duration:alignmentPlan.summary.after_duration,
      total_samples:Math.round(alignmentPlan.summary.after_duration*AUDIO_RATE), waveform:alignmentPlan.waveform || [], planned:true,
      message:'正在预览尚未应用的整条对齐方案；原母版文件保持不变。'};
  }
  const alignmentSlots = new Map((alignment.applied ? alignment.slots : alignmentPlan?.slots || []).map(row => [row.id, row]));
  const alignmentFor = slot => slot?.alignment || alignmentSlots.get(slot?.id);
  const alignmentLabel = slot => {
    const item = alignmentFor(slot); if (!item) return '';
    return `气口 -${Number(item.removed_seconds || 0).toFixed(2)}秒｜口播 ${Number(item.voice_speed || 1).toFixed(2)}×｜画面 ${Number(item.picture_speed || 1).toFixed(2)}×｜${item.status==='pending' ? '未处理' : item.gap_seconds > .03 || item.status==='red' ? '仍需调整' : item.review_status === 'confirmed' ? '已试听确认' : item.requires_audition ? '高倍速待试听' : '待试听确认'}`;
  };
  const insertions = (data.timeline || []).filter(item => item.kind === 'reference_only');
  let selectedInsertion = null;
  let selected = 0, dirty = false, saving = false, playing = false, sourceMode = false;
  let alignmentBusy = false, auditionRun = null;
  let reviewPanel = null, reviewLoading = false, masterMutationBusy = false;
  const reviewUnavailable = () => reviewLoading || reviewPanel?.isDirty() || reviewPanel?.isBusy();
  const reviewBlockMessage = () => reviewLoading || reviewPanel?.isBusy() ? '集中审核正在读取或保存，请稍候。' : '请先保存精简候选，或还原未保存编辑。';
  function lockReview(locked) { masterMutationBusy = locked; reviewPanel?.syncLock(); }
  const heardSlots = new Set();
  const bulkSelection = new Set();
  let bulkQueue = null;
  const previousView = getWorkflowView(product.product_id, identifier);
  selected = Math.max(0, data.slots.findIndex(slot => slot.id === previousView.segmentId));
  let raf = 0, clipStop = null, referenceStop = null, lastSlot = -1, destroyed = false;
  let editRaf = 0, editPlayback = null;
  const audioEdits = new Map();
  const total = masterAudio.ready && finite(masterAudio.duration) ? masterAudio.duration : 0;
  const draftKey = 'master-policy-draft:' + identifier;
  const pct = value => total && finite(value) ? Math.max(0, Math.min(100, value / total * 100)) : 0;
  function cacheDraft() {
    try { sessionStorage.setItem(draftKey, JSON.stringify({revision: data.policy.revision, document_digest: data.document_digest, audio_signature: data.audio_signature, slots: data.slots.map(slot => ({id: slot.id, mode: slot.mode, note: slot.note}))})); } catch {}
  }
  let outdatedDraft = false;
  try {
    const draft = JSON.parse(sessionStorage.getItem(draftKey) || 'null');
    if (draft && draft.revision === data.policy.revision && draft.document_digest === data.document_digest && draft.audio_signature === data.audio_signature && Array.isArray(draft.slots) && draft.slots.length === data.slots.length && draft.slots.every((slot, index) => slot.id === data.slots[index].id && modes[slot.mode] && typeof slot.note === 'string')) {
      data.slots.forEach((slot, index) => {const locked=isGroupLocked(slot);Object.assign(slot,draft.slots[index]);if(locked)slot.mode='locked';}); dirty = true;
    } else if (draft) outdatedDraft = true;
  } catch {}
  const track = (kind, title, hint, content) => `<div class="master-track"><div class="master-track-label"><strong>${title}</strong><small>${hint}</small></div><div class="master-track-lane" data-lane="${kind}">${content}</div></div>`;
  function cells(kind) {
    return data.slots.filter(hasTiming).map(slot => {
      const index = data.slots.indexOf(slot);
      const label = kind === 'reference' ? `${clock(slot.reference_start)}–${clock(slot.reference_end)}` : kind === 'zh' ? slot.zh : kind === 'th' ? slot.th : kind === 'voice' ? `${slot.id} · ${slot.speaker}` : `${slot.id} · ${modeLabel(slot)}`;
      const aligned = alignmentFor(slot);
      return `<button type="button" class="master-cell ${kind === 'picture' ? slot.mode : ''} ${kind === 'voice' ? 'master-voice-cell' : ''} ${aligned ? `alignment-${alignmentVisualState(aligned)}` : ''}" data-slot="${index}" data-kind="${kind}" title="${esc(slot.id + ' · ' + label + (aligned ? ' · ' + alignmentLabel(slot) : ''))}" aria-label="定位 ${esc(slot.id + ' · ' + label)}"><span class="master-cell-text">${esc(label)}</span>${kind === 'voice' ? waveMarkup(waveformForSlot(masterAudio.waveform, slot, total), '真实口播波形概览') : ''}${kind === 'picture' && pictureGap(slot) > 0 ? '<span class="master-cell-gap" aria-hidden="true">缺画面</span>' : ''}</button>`;
    }).join('') + (['reference','picture'].includes(kind) ? insertions.map((item,index) => `<button type="button" class="master-cell master-insertion-cell locked" data-insertion="${index}" data-kind="${kind}" title="${esc(item.label)} · ${clock(item.reference_start)}–${clock(item.reference_end)}"><span class="master-cell-text">${item.id} · 保留无台词剧情</span></button>`).join('') : '');
  }
  const bgm=masterBgmState(finishing),effects=masterEffectState(finishing,effectCatalog);
  function soundCells(state){
    const valid=state.regions.filter(item=>item.validRange);
    return valid.length?valid.map(item=>`<button type="button" class="master-empty-track master-audio-region" data-go="sound" style="left:${pct(item.start)}%;right:auto;width:${Math.max(0,pct(item.end)-pct(item.start))}%" title="${esc(`${item.name} · ${clock(item.start)}–${clock(item.end)} · ${state.status} · ${state.action}`)}" aria-label="${esc(`${item.name} ${clock(item.start)} 至 ${clock(item.end)}，${state.action}`)}">${esc(item.name)}</button>`).join(''):`<button type="button" class="master-empty-track" data-go="sound">${esc(state.status)} · ${state.action}</button>`;
  }
  const packagingSummary=masterPackagingSummary(finishing);
  const alignmentDetail = alignmentSummary ? `${alignmentSummary.total || data.slots.length} 段 · 已确认 ${alignmentSummary.confirmed || 0} · 待确认 ${Math.max(0,(alignmentSummary.total || data.slots.length)-(alignmentSummary.confirmed || 0))} · 仍需调整 ${alignmentSummary.red || 0} · 未处理 ${alignmentSummary.pending || 0} · 调速提示 ${alignmentSummary.yellow || 0}（不等于未确认） · 减去气口 ${seconds(alignmentSummary.removed_seconds || 0)}` : '尚未执行整条分析；会先生成可复核方案，不直接覆盖母版。';
  const alignmentMessage = alignment.applied ? '已采用逐段确认的方案；可撤销后继续调整。' : '先对齐当前片段，再完整试听并确认。口播优先加速；超过1.25倍、最高1.5倍需试听确认，画面最低0.8倍。';
  const timeline = total ? `
    <div class="master-timeline-scroll"><div id="master-timeline-content">
      <div class="master-track master-ruler"><div class="master-track-label">时间 / 分:秒</div><div class="master-track-lane">${Array.from({length: Math.floor(total / 10) + 1}, (_, index) => `<span data-tick="${index * 10}">${clock(index * 10)}</span>`).join('')}</div></div>
      ${track('zh', '中文原稿对照', '口播整段时轴', cells('zh'))}
      ${track('th', '泰文口播原稿', '显示字幕请到字幕页', cells('th'))}
      ${track('reference', '原句参考', '原片逐句时码', cells('reference'))}
      ${track('picture', '母版画面', '已选素材 / 原片 · 待核对', cells('picture'))}
      ${track('voice', '分段口播', `${data.slots.length} 段 · 真实波形`, cells('voice'))}
      ${track('sfx', '提示音', effects.status, soundCells(effects))}
      ${track('bgm', 'BGM', bgm.status, soundCells(bgm))}
      <div class="master-playhead-area"><div id="master-playhead"></div></div>
    </div></div>` : '<div class="master-timeline-empty"><strong>口播时间轴尚未建立</strong><p>文案段仍可浏览。完成口播后，将按实际音频时长显示字幕、分段波形和画面缺口。</p></div>';
  root.innerHTML = `<section class="master-workspace" aria-label="框架母版工作区">
    <header class="master-heading"><div><h2>${options.policy ? '确认保留与替换' : '框架母版'}</h2><p>逐段对照声音、字幕与画面，保留完整剧情。</p></div><span class="master-state">${alignment.applied ? '已对齐 · 待整片验收' : masterAudio.ready ? '母版待对齐' : '等待口播'}</span></header>
    <div class="master-facts"><span>${!alignment.applied && alignmentPreviewAvailable ? '对齐预案' : '母版'} <strong>${seconds(masterAudio.duration)}</strong></span><span>口播 <strong>${seconds(data.audio.duration)}</strong></span><span>原片画面 <strong>${finite(data.reference.duration) ? seconds(data.reference.duration) : '未就绪'}</strong></span><span>${data.slots.length} 段口播 · ${insertions.length} 段无台词画面</span></div>
    ${data.stale ? `<div class="notice" role="alert">文案、口播或原片已变化，原有标记需重新核对。${esc((data.stale_reasons || []).join('；'))}</div>` : ''}
    ${!data.reference.available ? `<div class="notice master-reference-repair" role="alert"><strong>原片尚未关联</strong><p>${esc(data.reference.message || '可从本产品已完成的提取记录补齐，不会重建文案或口播。')}</p>${referenceCandidates.length ? `<div><label>选择原片<select id="master-reference-candidate">${referenceCandidates.map(item=>`<option value="${esc(item.id)}">${esc(item.name || '提取记录')} · ${finite(item.duration) ? seconds(item.duration) : '时长待核验'}</option>`).join('')}</select></label><button type="button" class="primary" data-bind-reference>补齐原片</button></div>` : '<p>本产品暂无已完成且可用的原片提取记录。</p>'}</div>` : ''}
    ${!masterAudio.ready ? `<div class="notice">${esc(masterAudio.message || data.audio.message || '当前母版口播尚未就绪。')}<button data-go="audio">前往口播制作</button></div>` : ''}
    <section class="master-alignment-panel" aria-label="逐段音画对齐">
      <div class="master-alignment-copy"><strong>逐段音画对齐</strong><p>${esc(alignmentMessage)}</p><small>${esc(alignmentDetail)}</small></div>
      <div class="master-alignment-actions">
        <button type="button" data-alignment-action="slot" ${!masterAudio.ready || !data.reference.available || alignment.applied ? 'disabled' : ''}>智能对齐本段</button>
        <button type="button" data-alignment-action="audition" disabled>对照试听本段</button>
        <button type="button" class="primary" data-alignment-action="confirm" disabled>确认并下一段</button>
        <button type="button" data-alignment-action="undo" ${!alignment.history?.can_undo && !alignment.applied ? 'disabled' : ''}>撤销</button>
        <button type="button" data-alignment-action="redo" ${!alignment.history?.can_redo && !alignment.redo_operation_id ? 'disabled' : ''}>恢复</button>
      </div>
      <details id="master-bulk-review" class="master-alignment-more"><summary>批量确认片段</summary>
        <p>全选待确认 → 连续对照试听 → 批量确认已试听片段。可取消勾选听感或画面不合适的片段；未试听、有缺口的片段不会被确认。</p>
        <div class="master-alignment-actions"><button type="button" data-bulk-action="all">全选待确认</button><button type="button" data-bulk-action="clear">取消选择</button><button type="button" data-bulk-action="audition">连续试听所选</button><button type="button" data-bulk-action="stop">停止试听</button><button type="button" class="primary" data-bulk-action="confirm">批量确认已试听的 0 段</button></div>
        <output id="master-bulk-status" role="status"></output><div id="master-bulk-slots"></div>
      </details>
      <details class="master-alignment-more"><summary>整条建议与采用</summary><div class="master-alignment-actions">
        <button type="button" data-alignment-action="plan" ${!masterAudio.ready || !data.reference.available || alignment.applied ? 'disabled' : ''}>为未确认片段生成建议</button>
        <button type="button" data-alignment-action="preview" ${!alignmentPreviewAvailable && !alignment.applied ? 'disabled' : ''}>播放整片对齐预览</button>
        <button type="button" class="primary" data-alignment-action="apply" ${!alignmentReady || alignment.applied ? 'disabled' : ''}>采用已确认母版</button>
      </div><small>逐段确认会保存进度，只有全部确认且无画面缺口后才能采用整条母版。</small></details>
      ${alignment.applied?`<details class="master-alignment-more"><summary>整片验收怎么做</summary><ol><li>点击“播放整片对齐预览”，以 1.0× 从头看到结尾，重点核对段与段衔接、人物对白、黑屏和尾音。</li><li>发现问题，记下片段编号；点击“撤销”退回对齐方案，调整受影响片段并重新试听确认后采用。</li><li>展开“集中审核与工程交付”，在“可编辑工程交付”生成并下载 CapCut 原生工程包。</li><li>在目标 CapCut／剪映中打开工程，检查素材、泰文字幕和音画，修改一处并保存、关闭后重新打开。剪映兼容性仍需实机验证。</li></ol><small>本页尚无独立的“整片验收通过”记录按钮。播放结束或文件生成不会自动标记验收完成；“待整片验收”也不代表需要重新确认这 40 个片段。</small></details>`:''}
      <output id="master-alignment-status" role="status">${alignmentPlan ? '当前为可撤销的对齐方案，正式母版和原片保留。' : '选择片段开始；旧版未验收方案不会自动播放。'}</output>
    </section>
    <details id="master-review-panel" class="master-review-panel"><summary>集中审核与工程交付</summary><div id="master-review-content"></div></details>
    <div class="master-editor">
      <nav class="master-segments" aria-label="母版分段"><div class="master-list-title">片段列表 <span>${data.slots.length + insertions.length}</span></div><div id="master-segment-list"></div></nav>
      <div class="master-preview-column">
        <div class="master-preview-tabs" role="group" aria-label="预览模式"><button id="master-show-map" class="selected" aria-pressed="true">母版对照</button><button id="master-show-source" aria-pressed="false" ${!data.reference.available ? 'disabled' : ''}>原片 · 听原声</button></div>
        <div class="master-monitor"><video id="master-picture" playsinline muted preload="metadata" ${data.reference.available ? `src="${esc(data.reference.url)}"` : ''} aria-label="母版画面对照"></video><video id="master-source" controls playsinline preload="none" hidden ${data.reference.available ? `src="${esc(data.reference.url)}"` : ''} aria-label="原视频与原声"></video><div id="master-gap"><strong>${total ? '画面对照加载中' : '等待口播建立时间轴'}</strong><span>画面、文案和新口播按对应段核对</span></div><div class="master-subtitle" id="master-overlay" aria-hidden="true"></div></div>
        <div class="master-transport"><button id="master-play" class="primary" ${!total ? 'disabled' : ''}>播放母版对照</button><button id="master-play-segment" ${!total ? 'disabled' : ''}>播放本段</button><output id="master-clock">00:00.0 / ${clock(total)}</output></div>
        <div class="master-playback-options"><label>试听倍速<select id="master-preview-rate"><option value="1" selected>1.0×</option><option value="1.25">1.25×</option><option value="1.5">1.5×</option></select></label><span>仅影响试听，不改变成片时长</span></div>
        <label class="master-scrub-label">定位口播<input id="master-scrub" type="range" min="0" max="${total || 1}" step="0.01" value="0" ${!total ? 'disabled' : ''}></label>
        <p id="master-picture-status" class="master-preview-note" role="status">${total ? '选择一个分段开始对照。' : '可切换原片预览，听原片对应角色的声音。'}</p><audio id="master-audio" preload="metadata" ${total ? `src="${esc(masterAudio.url)}"` : ''}></audio><audio id="master-edit-audio" preload="none"></audio>
      </div>
      <aside class="master-inspector" aria-label="当前分段设置"><div id="master-current-copy"></div>
        <div id="master-alignment-adjustments"></div><details><summary>气口逐处微调与原音频历史</summary><div id="master-audio-edit" class="master-audio-edit"><h4>气口与成片语速</h4><p>当前按已生成的文案段展示。气口细分和成片语速处理尚未应用，原始口播保留。</p></div></details>
        <fieldset><legend>本段画面安排</legend>${Object.entries(modes).map(([key, label]) => `<label class="master-mode"><input type="radio" name="master-mode" value="${key}"><span>${label}</span></label>`).join('')}</fieldset>
        <p class="master-policy-explain" id="master-policy-explain">保留原片会锁定对应镜头与区间；原片时长不足仍需对齐，不会自动填满。</p><button id="master-apply-suggestion" hidden>采用保留建议</button>
        <label>本段备注<textarea id="master-note" rows="2" maxlength="1000" placeholder="例如：保留人物对话，只更换产品使用画面"></textarea></label>
        <div class="master-segment-actions"><button id="master-prev">上一段</button><button id="master-next">下一段</button></div>
      </aside>
    </div>
    <section class="master-timeline" aria-label="完整工程时间轴"><div class="master-timeline-tools"><div><h3>完整工程时间轴</h3><small>本页对照口播原稿；显示字幕与混音在对应页面预览。${packagingSummary?`<br>${esc(packagingSummary)}`:''}</small></div><div class="master-toggles"><label><input id="master-zh-visible" type="checkbox" checked>中文原稿</label><label><input id="master-th-visible" type="checkbox" checked>泰文原稿</label><label>缩放<select id="master-zoom" ${!total ? 'disabled' : ''}><option value="1">适应宽度</option><option value="2">2 倍</option><option value="4">4 倍</option></select></label></div><div class="master-subtitle-downloads">${masterAudio.subtitle_urls?.zh && masterAudio.subtitle_urls?.th ? `<span>口播原稿对照 SRT</span><a href="${esc(masterAudio.subtitle_urls.zh)}" download>中文原稿</a><a href="${esc(masterAudio.subtitle_urls.th)}" download>泰文原稿</a>` : ''}<button type="button" data-go="captions">查看最终显示字幕</button></div></div>${timeline}</section>
    <footer class="master-footer"><div><strong id="master-save-status"></strong><p id="master-message" role="status">画面不足处显示缺口。保存标记不代表母版已完成音画对齐。</p></div><div class="actions"><button id="master-save" class="primary">保存画面标记</button><button data-go="materials">前往分镜选材 →</button></div></footer>
    <details class="master-history-note"><summary>已有视频与本母版的关系</summary><p>旧静音检查片与有声检查版本保留在批量成片页。它们尚未按本页的保留与替换规则重做，不能视作这条母版的验收结果。</p><button data-go="batches">查看历史检查结果</button></details>
  </section>`;
  const $ = selector => root.querySelector(selector), audio = $('#master-audio'), picture = $('#master-picture'), source = $('#master-source'), editAudio = $('#master-edit-audio');
  picture.muted = true;
  const signal = new AbortController();
  function on(target, type, handler, options = {}) { target.addEventListener(type, handler, {...options, signal: signal.signal}); }
  function message(text, error = false) { if (alive()) { $('#master-message').textContent = text; $('#master-message').classList.toggle('error-text', error); } }
  const transport = createPictureTransport(picture, {
    mayPlay: clock => alive() && !sourceMode && (clock === audio ? playing : Boolean(editPlayback?.compare)),
    onState(state, frame) {
      if (!alive() || sourceMode) return;
      picture.hidden = state !== 'ready'; $('#master-gap').hidden = state === 'ready';
      if (state === 'loading') $('#master-gap strong').textContent = '正在加载画面，口播已暂停等待';
      else if (state === 'error') $('#master-gap strong').textContent = frame.reason || '画面暂时无法播放';
      else if (state === 'gap') $('#master-gap strong').textContent = frame.reason || '这段口播还缺画面';
    },
    onError(error) {
      if (!alive()) return;
      if (editPlayback?.compare) { editFor(editPlayback.slot).error = error.message; stopEditPlayback(); drawAudioEditor(); }
      else pause();
      message(error.message + ' 口播已停止，请重试或重新核对素材。', true);
    }
  });
  function layoutTimeline() {
    root.querySelectorAll('[data-tick]').forEach(tick => tick.style.left = pct(Number(tick.dataset.tick)) + '%');
    root.querySelectorAll('.master-cell').forEach(cell => {
      const slot = cell.dataset.insertion !== undefined ? insertions[Number(cell.dataset.insertion)] : data.slots[Number(cell.dataset.slot)];
      cell.style.left = pct(slot.start) + '%'; cell.style.width = pct(slot.end - slot.start) + '%';
      const gap = cell.querySelector('.master-cell-gap');
      if (gap) gap.style.width = Math.min(100, pictureGap(slot) / (slot.end-slot.start) * 100) + '%';
    });
  }
  function saveStatus() {
    const counts = {locked: 0, replaceable: 0, review: 0}; data.slots.forEach(slot => counts[slot.mode]++);
    $('#master-save-status').textContent = `${dirty ? '有未保存标记 · ' : data.policy.saved ? '标记 v' + data.policy.revision + ' · ' : '尚未保存标记 · '}保留 ${counts.locked} · 可换 ${counts.replaceable} · 待确认 ${counts.review}`;
    $('#master-save').disabled = saving || !total || !data.slots.length;
    root.querySelectorAll('[name="master-mode"]').forEach(element => element.disabled = saving || !total || !data.slots.length || isGroupLocked(data.slots[selected]||{}));
    root.querySelectorAll('#master-note, #master-apply-suggestion').forEach(element => element.disabled = saving || !total || !data.slots.length);
  }
  function drawList() {
    const list = $('#master-segment-list'); const scroll = list.parentElement.scrollTop;
    const items = [...data.slots.map((slot,index)=>({slot,index,kind:'voice'})), ...insertions.map((slot,index)=>({slot,index,kind:'reference_only'}))].sort((a,b)=>(a.slot.start||0)-(b.slot.start||0));
    list.innerHTML = items.map(({slot,index,kind}) => kind === 'reference_only'
      ? `<button data-select-insertion="${index}" class="${selectedInsertion === index ? 'selected' : ''}" aria-current="${selectedInsertion === index ? 'true':'false'}"><span><strong>${slot.id} · 无台词</strong><small>${clock(slot.start)}–${clock(slot.end)}</small></span><span class="master-line-snippet">${esc(slot.label)}</span><small class="master-mode-status locked">保留原片 · ${seconds(slot.end-slot.start)}</small></button>`
      : `<button data-select-slot="${index}" class="${selectedInsertion === null && selected === index ? 'selected' : ''}" aria-current="${selectedInsertion === null && selected === index ? 'true' : 'false'}"><span><strong>${slot.id}</strong><small>${clock(slot.start)}–${clock(slot.end)}</small></span><b>${esc(slot.speaker)}</b><span class="master-line-snippet">${esc(slot.zh)}</span><small class="master-mode-status ${slot.mode}">${modeLabel(slot)}${pictureGap(slot) > .03 ? ' · 画面不足' : ''}</small>${alignmentFor(slot) ? `<small class="master-alignment-badge ${alignmentVisualState(alignmentFor(slot))}">${esc(alignmentLabel(slot))}</small>` : ''}</button>`).join('');
    list.parentElement.scrollTop = scroll;
  }
  function drawInspector() {
    $('.master-inspector').classList.toggle('master-insertion-selected',selectedInsertion !== null);
    if (selectedInsertion !== null) {
      const item=insertions[selectedInsertion];
      $('#master-current-copy').innerHTML=`<div class="master-segment-title"><h3>${item.id} · 保留无台词剧情</h3><small>${clock(item.start)}–${clock(item.end)}</small></div><p class="master-copy-zh">${esc(item.label)}</p><dl><dt>画面时长</dt><dd>${seconds(item.end-item.start)}</dd><dt>原片对应</dt><dd>${clock(item.reference_start)}–${clock(item.reference_end)}</dd><dt>声音</dt><dd>无口播 · 配乐与提示音以声音页已保存安排为准</dd></dl><p class="master-policy-explain">已按确认保留完整原片区间。这里没有台词，字幕与口播轨留空，原片原声不会自动加入母版。</p><button data-listen-source>听这段原片原声</button>`;
      return;
    }
    const slot = data.slots[selected];
    if (!slot) { $('#master-current-copy').innerHTML = '<p>当前没有可用文案分段。</p>'; return; }
    const arrangement = slot.picture_plan;
    const assignedPicture = !isGroupLocked(slot) && arrangement && !['unassigned','locked'].includes(arrangement.status);
    const arrangementText = assignedPicture ? arrangement.status === 'assigned' && arrangement.applied && !arrangement.stale && !data.picture_plan?.stale ? `已选素材 · ${(arrangement.segments || []).filter(segment => segment.kind === 'asset').length} 个镜头 · 内容待核对` : '画面安排已过期或尚未生效，请重新核对' : '';
    const remapped = finite(slot.master_reference_start) && (slot.master_reference_start !== slot.reference_start || slot.master_reference_end !== slot.reference_end);
    $('#master-current-copy').innerHTML = `<div class="master-segment-title"><h3>${slot.id} · ${esc(slot.speaker)}</h3><small>${clock(slot.start)}–${clock(slot.end)}</small></div><p class="master-copy-zh">${esc(slot.zh)}</p><p class="master-copy-th" lang="th">${esc(slot.th)}</p>${alignmentFor(slot) ? `<p class="master-alignment-badge ${alignmentVisualState(alignmentFor(slot))}">${esc(alignmentLabel(slot))}</p>` : ''}<dl><dt>实际口播</dt><dd>${seconds(alignmentFor(slot)?.preview_duration ?? slot.duration)}</dd><dt>原句时码</dt><dd>${slot.reference_start == null ? '待定位' : `${clock(slot.reference_start)}–${clock(slot.reference_end)}`}</dd>${assignedPicture?`<dt>母版画面</dt><dd>${esc(arrangementText)}</dd>`:remapped?`<dt>母版画面</dt><dd>${clock(slot.master_reference_start)}–${clock(slot.master_reference_end)}</dd>`:''}<dt>待补画面</dt><dd class="${pictureGap(slot) > .03 ? 'error-text' : ''}">${seconds(pictureGap(slot))}</dd></dl>${assignedPicture?'<p class="master-policy-explain">母版预览使用已选素材；原句时码和原声按钮仍用于对照原视频。素材含义仍需逐段核对。</p>':remapped?'<p class="master-policy-explain">句前动作画面保留，口播按对应原句位置进入。内容与口型仍需逐段核对。</p>':''}<button data-listen-source ${!data.reference.available || !finite(slot.reference_start) ? 'disabled' : ''}>听原句对应原声</button>${slot.requirement ? `<details><summary>本段画面要求</summary><p>${esc(slot.requirement)}</p></details>` : ''}`;
    root.querySelectorAll('[name="master-mode"]').forEach(element => { element.checked = element.value === slot.mode; element.disabled=saving||!total||isGroupLocked(slot); });
    $('#master-policy-explain').textContent=isGroupLocked(slot)?'连续剧情组保留：本段画面随整组锁定，备注仍可修改。保留安排不等于内容或口型已审核。':'保留原片会锁定对应镜头与区间；原片时长不足仍需对齐，不会自动填满。';
    $('#master-note').value = slot.note || ''; $('#master-prev').disabled = selected === 0; $('#master-next').disabled = selected === data.slots.length - 1;
    $('#master-apply-suggestion').hidden = isGroupLocked(slot) || slot.suggested_mode !== 'locked' || slot.mode === 'locked';
    $('#master-apply-suggestion').title = slot.suggestion_reason || '';
    drawAudioEditor();
    drawAlignmentControls();
    root.dispatchEvent(new CustomEvent('master:slot-selected', {detail: {slot, data}}));
  }
  function drawAlignmentControls() {
    const slot=data.slots[selected], row=alignmentFor(slot), controls=$('#master-alignment-adjustments');
    if (!slot || !controls) return;
    const heard=Boolean(row?.auditioned || heardSlots.has(slot.id));
    const button=action=>root.querySelector(`[data-alignment-action="${action}"]`);
    button('slot').disabled=alignmentBusy || alignment.applied || !masterAudio.ready || !data.reference.available;
    button('audition').disabled=alignmentBusy || !row || !alignmentPreviewAvailable || alignment.applied;
    button('confirm').disabled=alignmentBusy || !row || row.review_status==='confirmed' || row.gap_seconds>.03 || ['red','pending'].includes(row.status) || !heard || alignment.applied;
    drawBulkReview();
    controls.innerHTML=`<div class="master-alignment-slot"><h4>本段对齐</h4><p>${row ? `已缩短停顿 ${seconds(row.removed_seconds)} · ${heard ? '已完成试听，可确认' : '请完整播放对照试听本段'}` : '先生成本段建议，再对照试听。'}</p>
      ${row ? `<p>入声位置 ${clock(row.speech_start)} · 原片 ${clock(row.speech_source_start)}${row.gap_seconds>.03?`<br><span class="error-text">仍缺画面 ${seconds(row.gap_seconds)}，不能确认</span>`:''}</p>`:''}
      <button type="button" data-alignment-action="silence" ${alignmentBusy||alignment.applied?'disabled':''}>仅减去本段气口</button>
      <details><summary>手动细调本段</summary>
        <label>口播速度（超过1.25倍须试听）<select id="alignment-voice-speed"><option value="">智能计算</option>${[1,1.05,1.1,1.15,1.2,1.25,1.3,1.35,1.4,1.45,1.5].map(value=>`<option value="${value}" ${row?.voice_speed===value?'selected':''}>${value.toFixed(2)}×</option>`).join('')}</select></label>
        <label>画面速度（最低0.8倍）<select id="alignment-picture-speed"><option value="">智能计算</option>${[1,.95,.9,.85,.8].map(value=>`<option value="${value}" ${row?.picture_speed===value?'selected':''}>${value.toFixed(2)}×</option>`).join('')}</select></label>
        <label>起声微调（秒，负数提前）<input id="alignment-audio-offset" type="number" min="-2" max="2" step="0.05" value="${row?.audio_offset_seconds || 0}"></label>
        <button type="button" data-alignment-action="adjust" ${alignmentBusy||alignment.applied?'disabled':''}>生成本段调整试听</button>
      </details>
      ${row?.review_status==='confirmed'?'<small>本段已确认；再次调整会要求重新试听。</small>':''}
    </div>`;
  }
  function auditionComplete() {
    const run=auditionRun; auditionRun=null;
    if (!run || run.plan!==alignmentPlan?.plan_id || performance.now()-run.started < run.minimumMs) return false;
    heardSlots.add(run.id); drawAlignmentControls();
    $('#master-alignment-status').textContent=`${run.id} 已播放完；请核对听感和画面后点击“确认并下一段”。`;
    return true;
  }
  function bulkEligible(row) {
    return row && row.review_status!=='confirmed' && !['red','pending'].includes(row.status) && finite(row.gap_seconds) && row.gap_seconds<=.03;
  }
  function bulkHeardIds() {
    return (alignmentPlan?.slots || []).filter(row=>bulkSelection.has(row.id)&&bulkEligible(row)&&(row.auditioned||heardSlots.has(row.id))).map(row=>row.id);
  }
  function drawBulkReview() {
    const container=$('#master-bulk-slots'); if(!container)return;
    const rows=alignmentPlan?.slots || [], pending=rows.filter(row=>row.review_status!=='confirmed');
    for(const id of bulkSelection)if(!bulkEligible(rows.find(row=>row.id===id)))bulkSelection.delete(id);
    const locked=alignmentBusy||masterMutationBusy||dirty||saving||reviewUnavailable()||alignment.applied;
    const running=bulkQueue!==null, heard=bulkHeardIds();
    const button=name=>root.querySelector(`[data-bulk-action="${name}"]`);
    button('all').disabled=locked||running||!pending.some(bulkEligible);
    button('clear').disabled=locked||running||!bulkSelection.size;
    button('audition').disabled=locked||running||!bulkSelection.size||!alignmentPreviewAvailable;
    button('stop').disabled=!running;
    button('confirm').disabled=locked||running||!heard.length;
    button('confirm').textContent=`批量确认已试听的 ${heard.length} 段`;
    $('#master-bulk-status').textContent=`待确认 ${pending.length} 段 · 已选 ${bulkSelection.size} 段 · 可确认 ${heard.length} 段${running?' · 连续试听中':''}${dirty?' · 请先保存画面标记':''}`;
    container.innerHTML=pending.map(row=>`<label><input type="checkbox" data-bulk-slot="${esc(row.id)}" ${bulkSelection.has(row.id)?'checked':''} ${locked||running||!bulkEligible(row)?'disabled':''}> ${esc(row.id)} · ${!bulkEligible(row)?'需先处理差值':row.auditioned||heardSlots.has(row.id)?'已试听':row.requires_audition?'高倍速待试听':'待试听'}</label>`).join('');
  }
  async function startBulkNext() {
    if(!bulkQueue || !alive() || destroyed)return;
    const queue=bulkQueue, id=queue.shift();
    if(!id){bulkQueue=null;drawBulkReview();$('#master-alignment-status').textContent='所选片段已试听完。请取消不合适的片段，再点击批量确认。';return;}
    select(data.slots.findIndex(slot=>slot.id===id));
    bulkQueue=queue;
    await alignmentAction('audition');drawBulkReview();
  }
  function finishAuditionPlayback() {
    const queue=bulkQueue, end=clipStop, complete=auditionComplete();
    pause();clipStop=null;
    if(end!==null)seek(audio,Math.max(0,end-1/AUDIO_RATE));
    sync(true);
    if(complete&&queue!==null){bulkQueue=queue;void startBulkNext();}
  }
  async function updateReviewState(result) {
    if(!result?.plan)throw new Error('确认响应缺少最新方案，请重新读取后核对。');
    Object.assign(alignmentPlan,result.plan);
    alignment.history=result.history || alignment.history;
    alignmentSlots.clear();alignmentPlan.slots.forEach(row=>alignmentSlots.set(row.id,row));
    data.slots.forEach(slot=>{if(slot.alignment)slot.alignment=alignmentSlots.get(slot.id);});
    root.querySelectorAll('.master-cell[data-slot]').forEach(cell=>{
      const slot=data.slots[Number(cell.dataset.slot)], row=alignmentFor(slot);
      cell.classList.remove('alignment-green','alignment-yellow','alignment-red','alignment-pending','alignment-confirmed');
      if(row)cell.classList.add('alignment-'+alignmentVisualState(row));
      cell.title=slot.id+' · '+(cell.querySelector('.master-cell-text')?.textContent||'')+' · '+alignmentLabel(slot);
    });
    alignmentReady=alignmentPlan.status==='ready'&&!alignmentPlan.summary.red&&alignmentPlan.slots.every(row=>row.review_status==='confirmed');
    $('.master-alignment-copy small').textContent=`${alignmentPlan.slots.length} 段 · 已确认 ${alignmentPlan.slots.filter(row=>row.review_status==='confirmed').length} 段 · 待确认 ${alignmentPlan.slots.filter(row=>row.review_status!=='confirmed').length} 段`;
    root.querySelector('[data-alignment-action="apply"]').disabled=!alignmentReady||alignment.applied;
    root.querySelector('[data-alignment-action="undo"]').disabled=!alignment.history?.can_undo;
    root.querySelector('[data-alignment-action="redo"]').disabled=!alignment.history?.can_redo;
    root.querySelector('[data-alignment-action="plan"]').disabled=alignment.applied||!masterAudio.ready||!data.reference.available;
    root.querySelector('[data-alignment-action="preview"]').disabled=!alignmentPreviewAvailable&&!alignment.applied;
    drawList();drawInspector();highlight();
  }
  async function bulkAction(action) {
    if(action==='stop'){pause();return;}
    if(alignmentBusy||masterMutationBusy||bulkQueue!==null||alignment.applied)return;
    if(dirty||saving||reviewUnavailable()){message('请先保存当前编辑，再批量审核。',true);return;}
    if(action==='all'){(alignmentPlan?.slots||[]).filter(bulkEligible).forEach(row=>bulkSelection.add(row.id));drawBulkReview();return;}
    if(action==='clear'){bulkSelection.clear();drawBulkReview();return;}
    if(action==='audition'){bulkQueue=(alignmentPlan?.slots||[]).filter(row=>bulkSelection.has(row.id)&&bulkEligible(row)).map(row=>row.id);await startBulkNext();return;}
    if(action!=='confirm')return;
    const ids=bulkHeardIds();if(!ids.length)return;
    alignmentBusy=true;lockReview(true);pause();drawAlignmentControls();
    const status=$('#master-alignment-status');status.classList.remove('error-text');status.textContent=`正在保存 ${ids.length} 段确认…`;
    try {
      const result=await api(base+'/master/alignment/review-batch'+query,'POST',{plan_id:alignmentPlan.plan_id,slot_ids:ids,auditioned_slot_ids:ids.filter(id=>heardSlots.has(id))});
      if(!alive())return;
      await updateReviewState(result);
      ids.forEach(id=>bulkSelection.delete(id));
      status.textContent=`已批量确认 ${ids.length} 段；其余片段保留原状态。可用“撤销”撤回本批确认。`;
    } catch(error){if(alive()){status.textContent=error.message;status.classList.add('error-text');}}
    finally{alignmentBusy=false;lockReview(false);if(alive()){drawAlignmentControls();if(reviewPanel&&!reviewUnavailable())await reviewPanel.reload();}}
  }
  function editFor(slot = data.slots[selected]) {
    if (!audioEdits.has(slot.id)) audioEdits.set(slot.id, {analysis: null, ids: [], speed: 1, preview: null, impact:null, history:null, busy: false, error: ''});
    return audioEdits.get(slot.id);
  }
  function drawAudioEditor() {
    const slot = data.slots[selected], editor = $('#master-audio-edit');
    if (!slot || !editor || !alive() || selectedInsertion !== null) return;
    const edit = editFor(slot), analysis = edit.analysis;
    editor.innerHTML = `<h4>气口与成片语速</h4>
      <p class="master-edit-state">先试听，再查看影响并采用；其余口播保持原样</p>
      <div class="master-edit-actions"><button data-edit-action="analyze" ${edit.busy || !total ? 'disabled' : ''}>${edit.busy ? '处理中…' : analysis ? '重新分析气口' : '分析本段气口'}</button><button data-edit-action="original" ${edit.busy || !analysis ? 'disabled' : ''}>处理前试听</button></div>
      ${analysis ? `<div class="master-edit-wave">${waveMarkup(analysis.waveform || [],'本段原始音频真实波形')}</div><p>检测到 ${(analysis.candidates || []).length} 处停顿候选，默认保留。勾选要缩短的停顿，试听确认语气和字词完整。</p>
        <div class="master-pause-list">${(analysis.candidates || []).map(candidate => `<label class="master-pause-candidate"><input type="checkbox" data-pause-id="${esc(candidate.id)}" ${edit.ids.includes(candidate.id) ? 'checked' : ''} ${edit.busy ? 'disabled' : ''}><span>${clock(candidate.start)}–${clock(candidate.end)}<br>预计缩短 ${seconds(candidate.removable_seconds)}</span></label>`).join('')}</div>
        <label>本段语速预览 · 保持音高<select id="master-edit-speed" ${edit.busy ? 'disabled' : ''}>${[.8,.9,1,1.05,1.1,1.15,1.2,1.25].map(speed => `<option value="${speed}" ${edit.speed === speed ? 'selected' : ''}>${speed.toFixed(2)}×</option>`).join('')}</select></label>
        <div class="master-edit-actions"><button data-edit-action="preview" ${edit.busy ? 'disabled' : ''}>生成处理后试听</button><button data-edit-action="reset" ${edit.busy ? 'disabled' : ''}>恢复原声</button></div>
        ${edit.preview ? `<p>原声 ${seconds(analysis.source_duration)} → 试听 ${seconds(edit.preview.duration)}</p><div class="master-edit-actions"><button data-edit-action="after" ${edit.busy ? 'disabled' : ''}>处理后试听</button><button data-edit-action="compare" ${edit.busy ? 'disabled' : ''}>画面对照试听</button></div><p>画面对照使用音频区间映射，仅作检查，不代表口型或动作已对齐。</p>` : ''}` : '<p>现有口播按文案段展示。分析只读取本段音频，不重新调用配音 API。</p>'}
      ${edit.preview ? '<button data-edit-action="impact">查看采用后的影响</button>' : ''}
      ${edit.impact ? `<div class="master-edit-impact"><p>本段 ${seconds(edit.impact.before_duration)} → ${seconds(edit.impact.after_duration)}。${esc(edit.impact.message || '字幕与后续时轴将重新计算；受影响画面需要重新核对，历史成片保留。')}</p><button class="primary" data-edit-action="${edit.restoreBody ? 'restore' : 'apply'}" ${edit.busy ? 'disabled' : ''}>${edit.restoreBody ? '确认恢复这段音频' : '采用到母版'}</button></div>` : ''}
      ${edit.history?.items?.some(item=>item.can_restore) ? '<details><summary>本段历史与恢复</summary><button data-edit-action="restore-impact">恢复最近一次修改前的音频</button></details>' : ''}
      ${slot.audio_edit_review?.locked_picture ? '<button data-edit-action="confirm-review">已试听并核对本剧情组</button>' : ''}
      ${edit.error ? `<p class="error-text" role="alert">${esc(edit.error)}</p>` : ''}
      <div class="master-edit-actions"><button data-edit-action="stop" ${editPlayback?.id !== slot.id ? 'disabled' : ''}>停止试听</button><output id="master-edit-clock">${editPlayback?.id === slot.id ? '正在试听…' : ''}</output></div>`;
  }
  function stopEditPlayback() {
    editAudio.pause(); editPlayback = null; cancelAnimationFrame(editRaf); transport.stop();
    const rate = Number($('#master-preview-rate').value);
    picture.playbackRate = rate;
  }
  function editTick() {
    if (!alive() || !editPlayback) return;
    const context = editPlayback, edit = editFor(context.slot), time = editAudio.currentTime || 0;
    const output = $('#master-edit-clock'); if (output) output.textContent = `${clock(time)} / ${clock(context.processed ? edit.preview.duration : edit.analysis.source_duration)}`;
    if (context.compare) {
      const mapped = sourceTimeForPreview(edit.preview.edit_map, time, edit.analysis.source_duration);
      const frame = mapped === null ? {gap:true,blocked:false,sourceTime:null,reason:'试听对应位置缺少画面'} : masterPictureAt(context.slot, context.slot.start + mapped, data.reference, data.picture_plan);
      transport.update(frame, editAudio, edit.speed);
      $('#master-picture-status').textContent = `${context.slot.id} · 处理后试听 ${clock(time)} · 按源音频区间映射画面，未应用到母版。`;
      $('#master-overlay').innerHTML = ($('#master-zh-visible').checked ? `<span>${esc(context.slot.zh)}</span>` : '') + ($('#master-th-visible').checked ? `<span lang="th">${esc(context.slot.th)}</span>` : '');
    }
    if (editPlayback && (editPlayback.compare || !editAudio.paused)) editRaf = requestAnimationFrame(editTick);
  }
  async function listenEdit(processed, compare = false) {
    const slot = data.slots[selected], edit = editFor(slot);
    if (!edit.analysis || processed && !edit.preview) return;
    pause(); source.pause(); stopEditPlayback(); seek(audio,slot.start); showMode(false);
    editAudio.src = processed ? edit.preview.preview_url : edit.analysis.source_url;
    editAudio.playbackRate = 1; editAudio.preservesPitch = true;
    editPlayback = {id:slot.id, slot, processed, compare}; drawAudioEditor();
    try { if (compare) editTick(); else { await editAudio.play(); if (!alive()) { destroy(); return; } editRaf = requestAnimationFrame(editTick); } }
    catch { edit.error = '试听文件暂时无法播放，请重试。'; stopEditPlayback(); drawAudioEditor(); }
  }
  async function audioAction(action) {
    const slot = data.slots[selected], edit = editFor(slot);
    if (action === 'stop') { stopEditPlayback(); drawAudioEditor(); sync(true); return; }
    if (edit.busy) return;
    if (action === 'original') return listenEdit(false);
    if (action === 'after' || action === 'compare') return listenEdit(true, action === 'compare');
    if (action === 'reset') { stopEditPlayback(); edit.ids = []; edit.speed = 1; edit.preview = null; edit.impact = null; edit.restoreBody = null; edit.error = ''; drawAudioEditor(); return listenEdit(false); }
    if (!['analyze','preview','impact','apply','restore-impact','restore','confirm-review'].includes(action)) return;
    const mutatesMaster = ['apply','restore','confirm-review'].includes(action);
    if (mutatesMaster && masterMutationBusy) return;
    if (mutatesMaster && reviewUnavailable()) {edit.error=reviewBlockMessage();drawAudioEditor();return;}
    if (['apply','restore','confirm-review'].includes(action) && dirty) { edit.error='请先保存当前画面标记，再采用音频调整。';drawAudioEditor();return; }
    edit.busy = true; if(mutatesMaster)lockReview(true); edit.error = ''; stopEditPlayback(); drawAudioEditor();
    try {
      if (action === 'analyze') {
        [edit.analysis, edit.history] = await Promise.all([api(base + '/master/audio/' + enc(slot.id) + query),api(base + '/master/audio/' + enc(slot.id) + '/edits' + query)]);
        edit.ids = []; edit.speed = 1; edit.preview = null;
        edit.impact=null;edit.restoreBody=null;
      } else if(action === 'preview') {
        edit.preview = await api(base + '/master/audio/' + enc(slot.id) + '/preview' + query, 'POST', {source_signature:edit.analysis.source_signature,candidate_ids:edit.ids,speed:edit.speed});
        edit.impact=null;edit.restoreBody=null;
      } else if(action === 'impact') {
        edit.restoreBody=null;
        edit.impact=await api(base+'/master/audio/'+enc(slot.id)+'/impact'+query,'POST',{source_signature:edit.analysis.source_signature,preview_id:edit.preview.preview_id});
      } else if(action === 'restore-impact') {
        edit.analysis=await api(base+'/master/audio/'+enc(slot.id)+query);
        edit.restoreBody={source_signature:edit.analysis.source_signature,operation_id:edit.history.items.find(item=>item.can_restore).id};
        edit.impact=await api(base+'/master/audio/'+enc(slot.id)+'/restore-impact'+query,'POST',edit.restoreBody);
      } else {
        const endpoint=base+'/master/audio/'+enc(slot.id)+'/'+action+query;
        const body=action==='confirm-review'?{source_signature:(await api(base+'/master/audio/'+enc(slot.id)+query)).source_signature,operation_id:slot.audio_edit_review.operation_id}:action==='restore'?{...edit.restoreBody,impact_signature:edit.impact.impact_signature}:{source_signature:edit.analysis.source_signature,preview_id:edit.preview.preview_id,impact_signature:edit.impact.impact_signature};
        await api(endpoint,'POST',body);
        saveWorkflowView(product.product_id,identifier,{segmentId:slot.id,playbackTime:slot.start});
        destroy();await renderMaster(ctx,product,identifier,options);return;
      }
    } catch (error) { edit.error = error.message; }
    finally { edit.busy = false; if(mutatesMaster)lockReview(false); if (alive() && data.slots[selected].id === slot.id) drawAudioEditor(); }
  }
  function highlight() { root.querySelectorAll('.master-cell').forEach(cell => cell.classList.toggle('selected', cell.dataset.insertion !== undefined ? Number(cell.dataset.insertion) === selectedInsertion : selectedInsertion === null && Number(cell.dataset.slot) === selected)); }
  function pause() {
    bulkQueue=null; auditionRun=null; playing = false; audio.pause(); transport.stop(); cancelAnimationFrame(raf);
    if (alive()) $('#master-play').textContent = '播放母版对照';
    if(alive())drawBulkReview();
  }
  function seek(media, time) { if (finite(time)) { try { media.currentTime = time; } catch {} } }
  function showMode(original) {
    if (original) stopEditPlayback();
    sourceMode = original; if (original) pause(); else { source.pause(); referenceStop = null; }
    source.hidden = !original;
    $('#master-show-map').classList.toggle('selected', !original); $('#master-show-source').classList.toggle('selected', original);
    $('#master-show-map').setAttribute('aria-pressed', String(!original)); $('#master-show-source').setAttribute('aria-pressed', String(original));
    $('#master-overlay').hidden = original; $('#master-scrub').disabled = original || !total;
    if (original) { picture.hidden = true; $('#master-gap').hidden = true; $('#master-picture-status').textContent = '原片与原声使用原片自身时间；下方工程轨道仍使用新口播时间。'; }
    else sync(true);
  }
  function select(index, movePlayhead = true) {
    if (index < 0 || index >= data.slots.length) return;
    stopEditPlayback(); selectedInsertion = null;
    selected = index; drawList(); drawInspector(); highlight();
    if (movePlayhead) {
      pause(); source.pause(); clipStop = null; referenceStop = null;
      if (total && hasTiming(data.slots[index])) seek(audio, data.slots[index].start);
      if (sourceMode) seek(source, data.slots[index].reference_start); else sync(true);
    }
  }
  function selectInsertion(index, movePlayhead = true) {
    if (!insertions[index]) return; stopEditPlayback(); selectedInsertion = index;
    drawList(); drawInspector(); highlight();
    if (movePlayhead) { pause(); source.pause(); clipStop=null; referenceStop=null; seek(audio,insertions[index].start); if(sourceMode)seek(source,insertions[index].reference_start);else sync(true); }
  }
  function sync(force = false) {
    if (!alive()) { destroy(); return; }
    if (!total) { picture.hidden = true; $('#master-gap').hidden = sourceMode; return; }
    const time = Math.min(Math.max(0,total-1/AUDIO_RATE), audio.currentTime || 0);
    const index = slotAt(data.slots, Math.round(time*AUDIO_RATE) >= Math.round(total*AUDIO_RATE) ? Math.max(0, total - 1 / AUDIO_RATE) : time);
    $('#master-clock').textContent = `${clock(time)} / ${clock(total)}`; $('#master-scrub').value = time;
    $('#master-playhead').style.left = pct(time) + '%';
    if (sourceMode) return;
    if (index < 0) {
      const insertionIndex = slotAt(insertions,time), item=insertions[insertionIndex];
      if (!item) { transport.update({gap:true,blocked:false,reason:'此处尚未安排画面'},audio,Number($('#master-preview-rate').value));$('#master-overlay').innerHTML='';return; }
      if (selectedInsertion !== insertionIndex) { selectedInsertion=insertionIndex;drawList();drawInspector();highlight();force=true; }
      lastSlot=-1;const frame=masterPictureAt({...item,covered_duration:item.end-item.start},time,data.reference,data.picture_plan);
      transport.update(frame,audio,Number($('#master-preview-rate').value),force);$('#master-overlay').innerHTML='';
      $('#master-picture-status').textContent=`${item.id} · 保留无台词画面 ${seconds(item.end-item.start)} · 原片 ${clock(frame.sourceTime)} · 字幕与口播留空。`;return;
    }
    const slot = data.slots[index];
    if (index !== lastSlot || selectedInsertion !== null) { lastSlot = index; selectedInsertion=null; selected = index; drawList(); drawInspector(); highlight(); force = true; }
    const frame = masterPictureAt(slot, time, data.reference, data.picture_plan);
    transport.update(frame,audio,Number($('#master-preview-rate').value),force);
    if (frame.gap) {
      $('#master-picture-status').textContent = frame.blocked ? `${slot.id} · ${frame.reason}` : `${slot.id} · 口播 ${seconds(slot.duration)}，母版安排画面 ${seconds(pictureCovered(slot))}，缺 ${seconds(pictureGap(slot))}。`;
    } else {
      $('#master-picture-status').textContent = `${slot.id} · ${frame.kind === 'asset' ? '已选素材' : '原片'} ${clock(frame.sourceTime)} · ${modeLabel(slot)}。画面含义和口型仍待核对。`;
    }
    $('#master-overlay').innerHTML = speechVisible(slot,time) ? ($('#master-zh-visible').checked ? `<span>${esc(slot.zh)}</span>` : '') + ($('#master-th-visible').checked ? `<span lang="th">${esc(slot.th)}</span>` : '') : '';
  }
  function tick() {
    if (!alive()) { destroy(); return; }
    if (clipStop !== null && Math.round(audio.currentTime*AUDIO_RATE) >= Math.round(clipStop*AUDIO_RATE)) { finishAuditionPlayback(); return; }
    sync();
    if (playing) raf = requestAnimationFrame(tick);
  }
  async function play(segment = false) {
    if (!total || !data.slots.length) return;
    stopEditPlayback(); cancelAnimationFrame(raf); showMode(false);
    if (segment) { const item=selectedInsertion===null?data.slots[selected]:insertions[selectedInsertion];seek(audio, item.start);clipStop=item.end; }
    else { clipStop = null; if (audio.currentTime >= total - .01) seek(audio, 0); }
    playing = true; sync(true);
    if (playing) { $('#master-play').textContent = '暂停'; raf = requestAnimationFrame(tick); }
  }
  function dirtyChanged() {
    dirty = true; cacheDraft(); saveStatus(); drawList();
    drawBulkReview();
    root.querySelectorAll('[data-kind="picture"]').forEach(cell => {
      if(cell.dataset.insertion!==undefined)return;
      const slot = data.slots[Number(cell.dataset.slot)]; Object.keys(modes).forEach(mode => cell.classList.toggle(mode, slot.mode === mode));
      cell.querySelector('.master-cell-text').textContent = slot.id + ' · ' + modeLabel(slot);
    });
  }
  function canLeave() {
    if (!alive()) return true;
    if(reviewPanel?.isBusy()){message('审核记录正在保存，请稍候。',true);return false;}
    if(reviewPanel?.isDirty()){message('请先保存精简候选，或还原未保存编辑。',true);return false;}
    if (!dirty) return true;
    cacheDraft(); return window.confirm('本页有未保存的画面标记。离开后不会提交，草稿会暂存在当前浏览器。仍要离开吗？');
  }
  const removeNavigationGuard = ctx.setBeforeNavigate?.(canLeave);
  on(window, 'beforeunload', event => { if ((dirty || reviewPanel?.isDirty()) && alive()) { if(dirty)cacheDraft(); event.preventDefault(); event.returnValue = ''; } });
  // Protect nav buttons/links even when this module runs under an older shell.
  if (!ctx.setBeforeNavigate) on(document, 'click', event => {
    const target = event.target.closest?.('a,button');
    if ((dirty||reviewPanel?.isDirty()||reviewPanel?.isBusy()) && target && !root.contains(target) && !canLeave()) { event.preventDefault(); event.stopImmediatePropagation(); }
  }, {capture: true});
  async function alignmentAction(action) {
    if (alignmentBusy || masterMutationBusy) return;
    const slot=data.slots[selected], row=alignmentFor(slot);
    if (action==='preview') { seek(audio,0); return play(); }
    if (action==='audition') {
      $('#master-preview-rate').value='1'; audio.playbackRate=1;
      await play(true);
      auditionRun={id:slot.id,plan:alignmentPlan.plan_id,started:performance.now(),minimumMs:Math.max(0,(slot.end-slot.start)/Number($('#master-preview-rate').value)*1000-500)};
      return;
    }
    if(reviewUnavailable()){message(reviewBlockMessage(),true);return;}
    if (dirty) { message('请先保存当前画面标记，再调整对齐方案。',true); return; }
    alignmentBusy=true;lockReview(true);pause();source.pause();stopEditPlayback();
    const status=$('#master-alignment-status');
    root.querySelectorAll('[data-alignment-action]').forEach(button=>button.disabled=true);
    status.textContent=action==='confirm'?'正在保存本段试听确认…':action==='undo'||action==='redo'?'正在恢复操作记录…':'正在处理音画对齐，请稍候…';
    let next=slot;
    try {
      if (['slot','silence','adjust','plan'].includes(action)) {
        const body={mode:action==='silence'?'silence':'align',expected_plan_id:alignmentPlan?.plan_id || ''};
        if(action!=='plan')body.slot_id=slot.id;
        if(action==='adjust') {
          body.options={audio_offset_seconds:Number($('#alignment-audio-offset').value)};
          if($('#alignment-voice-speed').value)body.options.voice_speed=Number($('#alignment-voice-speed').value);
          if($('#alignment-picture-speed').value)body.options.picture_speed=Number($('#alignment-picture-speed').value);
        }
        await api(base+'/master/alignment/plan'+query,'POST',body);
      } else if(action==='confirm') {
        if(!row || row.gap_seconds>.03 || !row.auditioned&&!heardSlots.has(slot.id))throw new Error('请先完整试听本段，且解决画面缺口。');
        const body={plan_id:alignmentPlan.plan_id,slot_id:slot.id};
        const heard=await api(base+'/master/alignment/review'+query,'POST',{...body,action:'audition'});
        const confirmed=await api(base+'/master/alignment/review'+query,'POST',{...body,plan_id:heard.plan_id || heard.plan?.plan_id || body.plan_id,action:'confirm'});
        next=data.slots[Math.min(selected+1,data.slots.length-1)];
        if(!alive())return;
        await updateReviewState(confirmed);
        alignmentBusy=false;lockReview(false);select(data.slots.indexOf(next));
        status.classList.remove('error-text');status.textContent=`${slot.id} 已确认；已定位下一段，无需刷新页面。`;
        if(reviewPanel&&!reviewUnavailable())await reviewPanel.reload();
        return;
      } else if(action==='apply') {
        await api(base+'/master/alignment/apply'+query,'POST',{plan_id:alignmentPlan.plan_id});
      } else if(action==='undo' && alignment.applied) {
        await api(base+'/master/alignment/restore'+query,'POST',{operation_id:alignment.operation_id});
      } else if(action==='redo' && alignment.redo_operation_id) {
        await api(base+'/master/alignment/redo'+query,'POST',{operation_id:alignment.redo_operation_id});
      } else if(action==='undo'||action==='redo') {
        await api(base+'/master/alignment/history'+query,'POST',{direction:action,expected_plan_id:alignmentPlan?.plan_id || null});
      }
      if(!alive())return;
      destroy();
      saveWorkflowView(product.product_id,identifier,{segmentId:next.id,playbackTime:next.start});
      await renderMaster(ctx,product,identifier,options);
    } catch(error) {
      alignmentBusy=false; if(!alive())return;
      status.textContent=error.message;status.classList.add('error-text');
      root.querySelectorAll('[data-alignment-action]').forEach(button=>{const kind=button.dataset.alignmentAction;button.disabled=kind==='apply'?!alignmentReady||alignment.applied:kind==='preview'?!alignmentPreviewAvailable&&!alignment.applied:kind==='undo'?!alignment.history?.can_undo&&!alignment.applied:kind==='redo'?!alignment.history?.can_redo&&!alignment.redo_operation_id:false;});
      drawAlignmentControls();
    } finally { lockReview(false); }
  }
  on(root, 'click', async event => {
    const button = event.target.closest('button'); if (!button || button.disabled) return;
    if(button.dataset.bulkAction)await bulkAction(button.dataset.bulkAction);
    else if (button.dataset.alignmentAction) await alignmentAction(button.dataset.alignmentAction);
    else if (button.hasAttribute('data-bind-reference')) {
      if(masterMutationBusy)return;
      if(reviewUnavailable()){message(reviewBlockMessage(),true);return;}
      const select=$('#master-reference-candidate'); if(!select?.value)return;
      lockReview(true);button.disabled=true; button.textContent='正在补齐…';
      try { await api(base+'/reference'+query,'PUT',{intake_id:select.value,revision:data.reference_revision}); if(alive())await renderMaster(ctx,product,identifier,options); }
      catch(error){ button.disabled=false;button.textContent='补齐原片';message(error.message,true); }
      finally { lockReview(false); }
    }
    else if (button.dataset.editAction) await audioAction(button.dataset.editAction);
    else if (button.dataset.selectInsertion !== undefined) selectInsertion(Number(button.dataset.selectInsertion));
    else if (button.dataset.insertion !== undefined) selectInsertion(Number(button.dataset.insertion));
    else if (button.dataset.selectSlot !== undefined) select(Number(button.dataset.selectSlot));
    else if (button.dataset.slot !== undefined) select(Number(button.dataset.slot));
    else if (button.hasAttribute('data-listen-source')) {
      const slot = selectedInsertion===null?data.slots[selected]:insertions[selectedInsertion]; showMode(true); seek(source, slot.reference_start); referenceStop = Math.min(slot.reference_end, data.reference.duration);
      try { await source.play(); } catch { message('原片原声暂时无法播放，请重试。', true); }
    } else if (button.dataset.go) { if (!ctx.setBeforeNavigate && !canLeave()) return; pause(); source.pause(); navigate(route + '/' + button.dataset.go); }
  });
  on(root, 'change', event => {
    if(event.target.dataset.bulkSlot){
      if(event.target.checked)bulkSelection.add(event.target.dataset.bulkSlot);else bulkSelection.delete(event.target.dataset.bulkSlot);
      drawBulkReview();return;
    }
    const input = event.target;
    if (input.dataset.pauseId !== undefined || input.id === 'master-edit-speed') {
      const edit = editFor(); stopEditPlayback();
      if (input.id === 'master-edit-speed') edit.speed = Number(input.value);
      else if (input.checked) edit.ids = [...new Set([...edit.ids, input.dataset.pauseId])];
      else edit.ids = edit.ids.filter(id => id !== input.dataset.pauseId);
      edit.preview = null; edit.impact = null; edit.restoreBody = null; edit.error = ''; drawAudioEditor();
    }
  });
  root.querySelectorAll('[name="master-mode"]').forEach(element => on(element, 'change', () => { if(isGroupLocked(data.slots[selected]))return;data.slots[selected].mode = element.value; dirtyChanged(); }));
  on($('#master-note'), 'input', event => { data.slots[selected].note = event.target.value; dirtyChanged(); });
  on($('#master-apply-suggestion'), 'click', () => { data.slots[selected].mode = 'locked'; dirtyChanged(); drawInspector(); });
  on($('#master-prev'), 'click', () => select(selected - 1)); on($('#master-next'), 'click', () => select(selected + 1));
  on($('#master-show-map'), 'click', () => { stopEditPlayback(); showMode(false); drawAudioEditor(); });
  on($('#master-show-source'), 'click', () => { referenceStop=null;showMode(true);const item=selectedInsertion===null?data.slots[selected]:insertions[selectedInsertion];if(item)seek(source,item.reference_start); });
  on($('#master-play'), 'click', () => { if(playing){pause();sync(true);}else play(); }); on($('#master-play-segment'), 'click', () => play(true));
  on($('#master-scrub'), 'input', event => { stopEditPlayback(); pause(); clipStop = null; seek(audio, Number(event.target.value)); sync(true); });
  on($('#master-preview-rate'), 'change', event => { auditionRun=null;bulkQueue=null;drawBulkReview(); const rate = Number(event.target.value); [audio, picture, source].forEach(media => { media.playbackRate = rate; media.preservesPitch = true; }); if (!sourceMode && !editPlayback) sync(true); });
  on($('#master-zoom'), 'change', event => { $('#master-timeline-content')?.style.setProperty('--zoom', event.target.value); });
  ['zh', 'th'].forEach(language => on($('#master-' + language + '-visible'), 'change', () => sync()));
  on(source, 'play', () => { pause(); picture.hidden = true; });
  on(source, 'timeupdate', () => { if (referenceStop !== null && source.currentTime >= referenceStop) { source.pause(); seek(source, referenceStop); referenceStop = null; } });
  on(source, 'error', () => message('原片文件读取失败，请检查原片来源。', true));
  on(audio, 'error', () => { pause(); message('口播文件读取失败，请前往口播制作检查当前版本。', true); });
  on(audio, 'ended', finishAuditionPlayback);
  on(editAudio, 'ended', () => { stopEditPlayback(); drawAudioEditor(); sync(true); });
  on(editAudio, 'error', () => { if (editPlayback) { editFor(editPlayback.slot).error = '试听音频加载失败，请重新生成或重试。'; stopEditPlayback(); drawAudioEditor(); } });
  on($('#master-save'), 'click', async () => {
    if (saving || masterMutationBusy || !total) return;
    if(reviewUnavailable()){message(reviewBlockMessage(),true);return;}
    saving = true; lockReview(true); saveStatus(); message('正在保存画面标记…');
    try {
      const result = await api(base + '/master' + query, 'PUT', {revision: data.policy.revision, document_digest: data.document_digest, audio_signature: data.audio_signature, slots: data.slots.map(slot => ({id: slot.id, mode: slot.mode, note: slot.note || ''}))});
      if (!alive()) return; data = result; data.slots=masterSlots(data); dirty = false;
      try { sessionStorage.removeItem(draftKey); } catch {}
      message('画面标记已保存。请继续核对每段画面缺口；保存标记不会改写旧视频。'); drawList(); drawInspector(); sync(true);
      await ctx.workflow?.refresh?.();
      const currentSlot=data.slots[selected]; destroy();
      saveWorkflowView(product.product_id,identifier,{segmentId:currentSlot?.id,playbackTime:currentSlot?.start || 0});
      await renderMaster(ctx,product,identifier,options);
    } catch (error) { message(`${error.message}。当前修改仍留在本页，未覆盖其他版本。若版本已变化，请重新进入本页核对。`, true); }
    finally { saving = false; lockReview(false); if (alive() && !destroyed) saveStatus(); }
  });
  function destroy() {
    if (destroyed) return; destroyed = true; reviewPanel?.dispose(); saveWorkflowView(product.product_id,identifier,{segmentId:data.slots[selected]?.id,playbackTime:audio.currentTime || 0}); audio.pause(); transport.dispose(); source.pause(); editAudio.pause(); cancelAnimationFrame(raf); cancelAnimationFrame(editRaf); signal.abort(); observer.disconnect();
    if (typeof removeNavigationGuard === 'function') removeNavigationGuard();
  }
  const observer = new MutationObserver(() => { if (!alive()) destroy(); });
  observer.observe(document.getElementById('main') || document.body, {childList: true, subtree: true});
  on($('#master-review-panel'),'toggle',async()=>{
    if(!$('#master-review-panel').open || reviewLoading)return;
    if(reviewPanel){if(!reviewPanel.isDirty()&&!reviewPanel.isBusy())await reviewPanel.reload();return;}
    reviewLoading=true;$('#master-review-content').textContent='正在读取集中审核…';
    try{
      const {mountAlignmentReview}=await import('./alignment-review.js');
      if(!alive()||destroyed)return;
      const panel=await mountAlignmentReview({root:$('#master-review-content'),api,base,query,enableCandidateBatch:true,isCurrent:()=>alive()&&!destroyed,isExternallyLocked:()=>masterMutationBusy||dirty||saving,
        onCandidatePlayback:()=>{pause();stopEditPlayback();source.pause();},
        onMasterChanged:async()=>{if(alive()){pause();destroy();await renderMaster(ctx,product,identifier,options);}},
        onSelect:id=>{const index=data.slots.findIndex(slot=>slot.id===id);if(index>=0){select(index);$('#master-current-copy').scrollIntoView({block:'nearest'});}}});
      if(!alive()||destroyed||panel.failed)panel.dispose();else reviewPanel=panel;
    }catch(error){if(alive())$('#master-review-content').textContent=error.message+'；关闭后重新打开可重试。';}
    finally{reviewLoading=false;}
  });
  layoutTimeline(); drawList(); drawInspector(); saveStatus(); highlight(); sync(true);
  on(audio,'loadedmetadata',()=>{if(!playing){seek(audio,Math.min(previousView.playbackTime ?? data.slots[selected]?.start ?? 0,Math.max(0,total-1/AUDIO_RATE)));sync(true);}});
  if (dirty) message('已恢复本页未保存的标记，请核对后保存。');
  else if (outdatedDraft) message('浏览器中留有其他版本的未提交标记。本页显示最新已保存版本，旧草稿未自动覆盖。', true);
}
