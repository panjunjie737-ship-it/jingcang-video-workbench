import {createPictureTransport, masterPictureAt, masterSlots, slotAt} from './master-workspace.js';
import {getWorkflowView, saveWorkflowView} from './workflow-context.js';
import {selectedRange,bindMusicToCurrent,editMusicTime,editableMusicSegments,adoptEffectSuggestion,changeAudioAsset,packagingActive,imageUploadIssue,editablePackaging,samePackaging,selectProductImage,placementBases,placementValue,placedPackaging,changePlacement,moveCaption,productImageUrl,chooseProductImage} from './finishing-controls.js';

const enc = encodeURIComponent;
const clone = value => JSON.parse(JSON.stringify(value));
const time = value => `${Math.floor(Math.max(0, value || 0) / 60).toString().padStart(2, '0')}:${(Math.max(0, value || 0) % 60).toFixed(2).padStart(5, '0')}`;
export function splitCaption(cue, textOffset, at, id) {
  if (!Number.isFinite(at) || at <= cue.start + .08 || at >= cue.end - .08) throw new Error('请先把播放位置移到这条字幕内部，再确定拆分时间。');
  const text = cue.text || '';
  const before = text.slice(0, textOffset).trim(), after = text.slice(textOffset).trim();
  if (!before || !after || /^[\p{M}]/u.test(after)) throw new Error('请把文字光标放在两个完整词语之间，不能拆开泰文附加符号。');
  if (typeof Intl.Segmenter === 'function') {
    const boundaries = [...new Intl.Segmenter('th', {granularity:'word'}).segment(text)].map(part => part.index);
    if (!boundaries.includes(textOffset) && !/\s/.test(text[textOffset - 1] || '') && !/\s/.test(text[textOffset] || '')) throw new Error('这个位置位于词语中间，请在完整词语之间拆分。');
  }
  return [{...cue, text:before, end:at}, {...cue, id, text:after, start:at}];
}
export function captionAt(captions, currentTime) {
  const sample=Math.round(currentTime*32000);
  return captions.findIndex(cue => sample >= Math.round(cue.start*32000) && sample < Math.round(cue.end*32000));
}
export function packagingCueIndex(captions,resolved){
  const at=captionAt(captions,resolved?.start);
  return at>=0?at:captions.findIndex(cue=>cue.slot_id===resolved?.slot_id);
}
export function captionPreview(value,dirty=false){
  const calibrated=Boolean(value.saved&&!value.stale&&!dirty&&Array.isArray(value.display_captions));
  return {captions:calibrated?value.display_captions:value.captions,calibrated};
}
export function currentCaptionLayoutWarnings(value,slotId,dirty=false){
  if(!captionPreview(value,dirty).calibrated)return [];
  const warnings=value.caption_warnings||[],current=warnings.filter(warning=>warning.startsWith(slotId+' '));
  if(warnings.length>current.length)current.push(`另有 ${warnings.length-current.length} 条字幕需按真实气口细分，请逐句核对。`);
  return current;
}
export function readableThaiLines(text, maxLength = 28) {
  if (typeof Intl.Segmenter !== 'function') return text;
  const tokens = [...new Intl.Segmenter('th', {granularity:'word'}).segment(text.replace(/\n/g, ' '))].map(part => part.segment);
  const lines = []; let line = '';
  for (const token of tokens) {
    if (line.trim() && [...line + token].length > maxLength) { lines.push(line.trim()); line = ''; }
    line += token;
  }
  if (line.trim()) lines.push(line.trim());
  return lines.join('\n');
}
export function finishingState(value, {busy=false,dirty=false} = {}) {
  const current=value.current_binding || {}, bound=value.binding || {};
  const needsRebuild=Object.keys(current).some(key=>current[key] !== bound[key]);
  const needsReview=Boolean(value.needs_review);
  return {
    needsRebuild, needsReview,
    canSave:!busy && !needsRebuild,
    canExport:!busy && !dirty && Boolean(value.saved) && !value.stale,
    label:busy?'处理中…':dirty?'有未保存修改':needsRebuild?'时轴需要更新':needsReview?'等待核对确认':value.stale?'设置需要更新':value.saved?'已保存':'默认设置 · 尚未采用',
    saveLabel:needsReview?'已核对，保存采用':value.saved || dirty?'保存并采用':'保存并采用默认设置'
  };
}
export function exportedMasterFile(value) {
  return value?.outputs?.find(item=>typeof item.name==='string' && /^[A-Za-z0-9_.-]+\.mp4$/.test(item.name))?.name || null;
}
export function validateCaptionLines(text) {
  if (text.trim().split(/\r?\n/).length>2 || /\n\s*\n/.test(text)) throw new Error('每屏最多两行。请先把播放位置停在真实气口，再将较长字幕拆成多屏。');
  return text;
}

export async function mountFinishing(ctx, product, id, mode = 'captions') {
  if (!document.querySelector('link[data-finishing-style]')) {
    const link = document.createElement('link'); link.rel = 'stylesheet'; link.href = '/static/finishing-workspace.css'; link.dataset.finishingStyle = ''; document.head.append(link);
  }
  const {root, api, esc, navigate} = ctx;
  const base = `/browser/production/${enc(id)}`, query = `?product_id=${enc(product.product_id)}`;
  const route = `products/source/${enc(product.product_id)}/production/${enc(id)}`;
  const alive = () => ctx.isCurrent() && root.isConnected;
  root.innerHTML = '<p role="status">正在读取当前母版与已保存设置…</p>';
  let [master, saved] = await Promise.all([api(base + '/master' + query), api(base + '/finishing' + query)]);
  if (!alive()) return;
  master.slots = masterSlots(master);
  let model = clone(saved), dirty = false, busy = false, playing = false, disposed = false, raf = 0, stopAt = null, previewSignature = '', renderTimer = null;
  let music = saved.music || [], effectsCatalog = [], effectSuggestions = [], effectsLoaded = false, effectsLoading = false;
  let musicIndex=0,effectIndex=0,subtab = mode === 'sound' ? 'music' : 'captions', pendingSeek = null;
  let layoutTarget='captions',drag=null,wrapReport=null;
  let images=saved.images || [], productDefault=null, defaultsLoaded=false, defaultsLoading=false, overlaySignature='', overlayReady=false;
  const previous = getWorkflowView(product.product_id, id);
  let cueIndex = Math.max(0, model.captions.findIndex(cue => cue.slot_id === previous.segmentId));
  const duration = master.master_audio?.duration || master.audio?.duration || 0;
  const originalAudio = master.master_audio?.url || master.audio?.url || '';
  const draftKey = `finishing-draft:${id}`;
  try {
    const draft = JSON.parse(sessionStorage.getItem(draftKey) || 'null');
    if (draft?.revision === saved.revision && draft.master_signature === saved.master_signature) { model = {...model, ...draft.model}; dirty = true; }
  } catch {}
  model.bgm_segments=editableMusicSegments(model);model.effects=clone(model.effects || []);model.packaging=editablePackaging(model.packaging);
  const abort = new AbortController();
  const on = (element, event, fn) => element?.addEventListener(event, fn, {signal:abort.signal});
  const $ = selector => root.querySelector(selector);
  root.innerHTML = `<section class="finishing-workspace"><header class="finish-heading"><div><h2>${mode === 'sound' ? '配乐与音效' : '字幕与贴图'}</h2><p>${mode === 'sound' ? '按段安排配乐，听清口播，再保存采用。' : '对照真实口播调整字幕，保留清洁动作的观看空间。'}</p></div><span id="finish-save-state" role="status"></span></header>
    <nav class="finish-tabs" aria-label="当前工具">${(mode === 'sound' ? [['music','配乐'],['effects','音效']] : [['captions','字幕'],['packaging','商品与优惠']]).map(([key,label])=>`<button data-tab="${key}" aria-pressed="${key === subtab}">${label}</button>`).join('')}</nav>
    <div id="finish-stale" class="notice" hidden></div><div id="finish-warnings" class="notice" role="status" hidden></div>
    <div class="finish-layout"><div class="finish-preview"><div class="finish-stage"><div class="finish-portrait"><video id="finish-picture" playsinline muted preload="metadata"></video><div id="finish-gap" role="status"></div><div id="finish-packaging-draft" hidden></div><img id="finish-packaging-saved" alt="已保存的商品与优惠包装" hidden><div id="finish-caption" lang="th"></div><div id="finish-layout-handles" aria-label="拖动排版"></div><div id="finish-ad-guide"><span class="ad-top">顶部控件参考</span><span class="ad-side">互动区</span><span class="ad-bottom">用户名 · 广告说明<br>购买按钮区域</span></div></div></div>
      <div class="finish-transport"><button id="finish-play" class="primary">播放本段</button><button id="finish-play-all">播放全片</button><output id="finish-clock"></output><label class="finish-inline"><input type="checkbox" id="finish-guide" checked>广告遮挡参考</label></div>
      ${mode === 'captions' ? '<label class="finish-inline finish-drag-toggle"><input id="finish-drag-enabled" type="checkbox" checked>在画面中拖动调整位置（全片）</label>' : ''}<input id="finish-scrub" type="range" min="0" max="${duration}" step="0.01" aria-label="定位母版时间"><p class="finish-help">遮挡参考不进入成片；最终以实际广告预览核对。当前画面内容仍需验收。<span id="finish-caption-preview-state"></span><span id="finish-packaging-preview-state"></span></p>
      <div class="finish-segment-row"><button id="finish-prev" aria-label="上一条字幕">上一条</button><select id="finish-segment" aria-label="选择当前分段字幕"></select><button id="finish-next">下一条</button></div>
      <audio id="finish-audio" preload="metadata" src="${esc(originalAudio)}"></audio><audio id="finish-music-preview" preload="none" controls hidden></audio>
      <details class="finish-export"><summary>导出当前完整检查片</summary><p>使用已保存的字幕与声音设置。导出检查片不代表已通过内容验收。</p><div class="finish-actions"><button id="finish-export-refresh">检查导出条件</button><button id="finish-export-start" class="primary" disabled>导出检查片</button><button id="finish-export-cancel" hidden>停止导出</button></div><div id="finish-render-status" role="status"></div></details>
    </div><aside class="finish-inspector" id="finish-inspector"></aside></div><footer class="finish-footer"><p id="finish-message" role="status"></p><div class="finish-actions"><button id="finish-undo">撤销未保存修改</button><button id="finish-save" class="primary">保存并采用</button></div></footer></section>`;
  const audio = $('#finish-audio'), video = $('#finish-picture'), musicAudio = $('#finish-music-preview');
  const transport = createPictureTransport(video, {mayPlay:()=>playing && alive(), onState:(status,frame)=>{
    $('#finish-gap').hidden = status === 'ready'; if (status !== 'ready') $('#finish-gap').textContent = status === 'loading' ? '正在载入画面…' : frame?.reason || '当前画面需要核对';
  }, onError:error=>{ playing = false; message(error.message, true); }});
  function message(text, error=false) { if (!alive()) return; $('#finish-message').textContent = text; $('#finish-message').classList.toggle('error-text',error); }
  function remember() { saveWorkflowView(product.product_id,id,{segmentId:model.captions[cueIndex]?.slot_id,playbackTime:audio.currentTime || 0}); }
  function stash() { try { sessionStorage.setItem(draftKey,JSON.stringify({revision:saved.revision,master_signature:saved.master_signature,model:{captions:model.captions,style:model.style,bgm:model.bgm,bgm_segments:model.bgm_segments,effects:model.effects,packaging:model.packaging}})); } catch {} }
  function change() { dirty = true; pause(); if(previewSignature){pendingSeek=audio.currentTime;audio.src=originalAudio;audio.load();} previewSignature = ''; stash(); state(); sync(); }
  function state() {
    const status=finishingState(model,{busy,dirty});
    $('#finish-save-state').textContent = status.label;
    $('#finish-save').disabled = !status.canSave; $('#finish-save').textContent=status.saveLabel; $('#finish-undo').disabled = busy || !dirty;
    $('#finish-export-start').disabled = true;
    $('#finish-stale').hidden = !model.stale;
    if(model.stale) $('#finish-stale').innerHTML = `${(model.reasons || []).map(reason=>`<p>${esc(reason)}</p>`).join('')}${status.needsRebuild?'<button id="finish-rebuild">更新时轴并核对</button>':status.needsReview?'<p>核对真实气口、字幕内容与配乐区间后，点击下方“已核对，保存采用”。</p>':'<p>请处理以上原因后重新保存；无需重复重建已对齐的字幕。</p>'}`;
    root.querySelectorAll('[data-tab]').forEach(button=>button.setAttribute('aria-pressed',String(button.dataset.tab === subtab)));
    root.querySelectorAll('#finish-inspector input,#finish-inspector select,#finish-inspector textarea,#finish-inspector button').forEach(element=>{
      if(busy || status.needsRebuild){if(!element.hasAttribute('data-before-busy'))element.dataset.beforeBusy=String(element.disabled);element.disabled=true;}
      else if(element.hasAttribute('data-before-busy')){element.disabled=element.dataset.beforeBusy==='true';delete element.dataset.beforeBusy;}
    });
    root.querySelectorAll('[data-tab],#finish-rebuild').forEach(element=>element.disabled=busy);
    $('#finish-mix')?.toggleAttribute('disabled',busy || model.stale);
    $('#finish-default-save')?.toggleAttribute('disabled',busy || dirty || !model.saved || model.stale || !defaultsLoaded);
    drawWarnings();drawLayoutHandles();
  }
  function drawWarnings() {
    const id=model.captions[cueIndex]?.slot_id, slot=model.slots.find(row=>row.id===id);
    const text=model.captions.filter(cue=>cue.slot_id===id).map(cue=>cue.text).join('').replace(/\s/g,'');
    const differs=slot && text!==(slot.th || '').replace(/\s/g,'');
    const warnings=differs?(model.warnings || []).filter(warning=>warning.startsWith(id+' ')):[];
    if(differs && !warnings.length)warnings.push(`${id} 展示字幕与已配音原稿不同；保存字幕不会修改口播，请核对听感和含义。`);
    warnings.push(...currentCaptionLayoutWarnings(model,id,dirty));
    $('#finish-warnings').hidden=!warnings.length;
    $('#finish-warnings').textContent=warnings.join('；');
  }
  function drawSelect() {
    $('#finish-segment').innerHTML = model.captions.map((cue,index)=>`<option value="${index}" ${index === cueIndex ? 'selected' : ''}>${esc(cue.slot_id)} · ${time(cue.start)}–${time(cue.end)} · ${esc(cue.text.replace(/\n/g,' ').slice(0,40))}</option>`).join('');
    $('#finish-prev').disabled = cueIndex <= 0; $('#finish-next').disabled = cueIndex >= model.captions.length - 1;
  }
  function packagingLayout(){
    const resolved=model.packaging_resolved;
    if(!resolved)return null;
    const timing=model.packaging.timing,slot=model.slots.find(row=>row.id===(timing.slot_id || resolved.slot_id));
    return placedPackaging(model.packaging,{...resolved,start:slot?slot.start+Number(timing.offset || 0):resolved.start,end:duration});
  }
  function packagingMatchesSaved(){return model.saved && !model.stale && samePackaging(model.packaging,saved.packaging);}
  function drawPackagingPreview(){
    const resolved=packagingLayout(),draft=$('#finish-packaging-draft'),layer=$('#finish-packaging-saved');
    const box=rect=>`left:${rect.x/720*100}%;top:${rect.y/1280*100}%;width:${rect.w/720*100}%;height:${rect.h/1280*100}%;`;
    draft.innerHTML=!resolved?'':`<div class="finish-offer-top" style="${box(resolved.top_text_rect)}font-size:calc(${48*placementValue(model.packaging,'top_offer').scale} / 720 * 100cqw)" lang="th">${model.packaging.texts.slice(0,2).map(text=>`<span>${esc(text)}</span>`).join('')}</div>${model.packaging.image_ids.map((id,index)=>{const image=images.find(item=>item.id===id),rect=resolved.image_rects[index];return image&&rect?`<img alt="${esc(image.name)}" src="${esc(productImageUrl(image,model.packaging))}" style="${box(rect)}">`:'';}).join('')}<div class="finish-offer-bottom" style="${box(resolved.bottom_text_rect)}font-size:calc(${40*placementValue(model.packaging,'bottom_offer').scale} / 720 * 100cqw)" lang="th">${esc(model.packaging.texts[2]||'')}</div>`;
    if(packagingMatchesSaved() && model.packaging.enabled && saved.signature!==overlaySignature){
      overlaySignature=saved.signature;overlayReady=false;
      layer.src=`/api${base}/finishing/packaging/overlay${query}&signature=${enc(saved.signature)}`;
    }
    syncPackaging(audio.currentTime || 0);drawLayoutHandles();
  }
  function syncPackaging(currentTime){
    const show=packagingActive(model.packaging,packagingLayout(),currentTime);
    const exact=packagingMatchesSaved() && overlayReady;
    $('#finish-packaging-saved').hidden=!(show&&exact);
    $('#finish-packaging-draft').hidden=!(show&&!exact);
    $('#finish-packaging-preview-state').textContent=!model.packaging.enabled?'':exact?' 包装已使用与导出相同的图片层。':' 包装为位置草稿，保存后载入精确导出样式。';
  }
  function drawPackaging(){
    const packaging=model.packaging,resolved=packagingLayout(),needsSpace=packaging.enabled&&!packaging.placements&&model.style.margin_v<480;
    $('#finish-inspector').innerHTML=`<h3>商品与优惠</h3><p class="finish-help">剧情结束后显示，避开广告的顶部控件、右侧互动和底部购买区。</p><label class="finish-inline"><input id="finish-packaging-enabled" type="checkbox" ${packaging.enabled?'checked':''}>显示商品与优惠</label><label>开始显示的口播段<select id="finish-packaging-slot">${!packaging.timing.slot_id&&!resolved?.slot_id?'<option value="">请选择产品介绍段</option>':''}${model.slots.map(slot=>`<option value="${esc(slot.id)}" ${slot.id===(packaging.timing.slot_id||resolved?.slot_id)?'selected':''}>${esc(slot.id)} · ${time(slot.start)} · ${esc((slot.zh||'').slice(0,26))}</option>`).join('')}</select></label>${Number.isFinite(resolved?.start)?`<p class="finish-help">${time(resolved.start)} 起显示至片尾 · <button id="finish-packaging-seek" class="finish-text-button">查看出现位置</button></p>`:''}${layoutControls()}<fieldset class="finish-image-library"><legend>商品图片 · 最多两张</legend>${images.length?images.map(item=>`<label class="finish-image-choice"><input type="checkbox" data-product-image="${esc(item.id)}" ${packaging.image_ids.includes(item.id)?'checked':''}><img src="${esc(productImageUrl(item,packaging))}" alt="${esc(item.name)}"><span>${esc(item.name)}${item.cutout?.status==='ready'?'<small>透明商品图可用</small>':''}</span></label>`).join(''):'<p class="finish-help">此产品还没有图片，请上传原白底图或透明 PNG。</p>'}</fieldset><div class="finish-actions"><button id="finish-product-cutout" ${!packaging.image_ids.length?'disabled':''}>所选商品图自动去白底</button><button id="finish-product-original" ${!Object.keys(packaging.image_variants||{}).length?'disabled':''}>恢复使用原图</button></div><label class="finish-upload">添加本产品图片<input id="finish-product-image-upload" type="file" accept="image/png,image/jpeg,.png,.jpg,.jpeg"></label><p class="finish-help">上传后自动生成透明商品图，保留原图和标签。旧图可点“自动去白底”；保存后采用。</p><div class="finish-offer-fields">${packaging.texts.map((text,index)=>`<label>${['购买提示','优惠金额','组合优惠'][index]}<input data-offer-index="${index}" lang="th" maxlength="90" value="${esc(text)}"></label>`).join('')}</div>${needsSpace?'<div class="notice"><p>字幕与商品区距离过近，请先调整后保存。</p><button id="finish-packaging-avoid">字幕上移，避开商品与优惠</button></div>':''}<details><summary>更多包装调整</summary><label>相对该段延后多少秒<input id="finish-packaging-offset" type="number" min="0" max="${Math.min(duration,120)}" step="0.1" value="${packaging.timing.offset||0}"></label><p class="finish-help">商品图与两组优惠可分别拖动或输入位置，保存时检查与字幕的重叠；最终以实际投流预览核对。若开始时间落在剧情中，请改选产品介绍段。</p></details>`;
  }
  function wrapResultHTML(){
    if(!wrapReport)return '';
    const pending=wrapReport.results.filter(row=>['needs_split','error'].includes(row.status));
    return `<div class="finish-wrap-result" role="status"><p>已处理 ${wrapReport.summary.total} 条 · 换行 ${wrapReport.summary.changed} 条 · 保留 ${wrapReport.summary.unchanged} 条${pending.length?` · 待核对 ${pending.length} 条`:''}</p>${pending.length?`<p>以下原文和时间未改，请定位后按真实气口拆屏：</p><div class="finish-actions">${pending.map(row=>`<button data-wrap-cue="${row.index}" title="${esc(row.message)}">${esc(row.slot_id)} · 第 ${row.index+1} 条</button>`).join('')}</div>`:''}</div>`;
  }
  async function wrapCaptions(all){
    busy=true;state();pause();message('正在按泰语词界与当前字号批量检查排版…');
    try{
      const value=await api(base+'/finishing/captions/wrap'+query,'POST',{revision:saved.revision,master_signature:saved.master_signature,captions:model.captions,style:model.style});
      if(!alive())return;
      if(all){model.captions=value.captions;wrapReport=value;}
      else{model.captions[cueIndex]=value.captions[cueIndex];const result=value.results[cueIndex];wrapReport={...value,results:[result],summary:{total:1,changed:result.status==='changed'?1:0,unchanged:result.status==='unchanged'?1:0}};}
      change();drawSelect();drawInspector();message('换行已加入草稿，口播和时间轴未改变。核对后点击“保存并采用”。');
    }catch(error){message(error.message,true);}finally{busy=false;if(alive())state();}
  }
  function layoutControls(){
    const captions=subtab==='captions';
    if(captions)layoutTarget='captions';else if(layoutTarget==='captions')layoutTarget='images';
    const p=captions?null:placementValue(model.packaging,layoutTarget);
    return `<details class="finish-layout-controls" open><summary>手动排版 · 应用于全片</summary>${captions?'':`<label>调整对象<select id="finish-layout-target">${[['images','商品图片'],['top_offer','购买提示与优惠金额'],['bottom_offer','组合优惠']].map(([key,label])=>`<option value="${key}" ${layoutTarget===key?'selected':''}>${label}</option>`).join('')}</select></label>`}<div class="finish-fields">${captions?`<label>距底部（像素）<input data-layout-field="margin_v" type="number" min="120" max="620" step="1" value="${model.style.margin_v}"></label><label>左侧留白（像素）<input data-layout-field="margin_l" type="number" min="20" max="180" step="1" value="${model.style.margin_l}"></label><label>右侧留白（像素）<input data-layout-field="margin_r" type="number" min="20" max="180" step="1" value="${model.style.margin_r}"></label>`:`<label>水平位置（%）<input data-layout-field="x" type="number" min="0" max="100" step="0.1" value="${(p.x*100).toFixed(1)}"></label><label>垂直位置（%）<input data-layout-field="y" type="number" min="0" max="100" step="0.1" value="${(p.y*100).toFixed(1)}"></label><label>缩放（%）<input data-layout-field="scale" type="number" min="35" max="200" step="1" value="${Math.round(p.scale*100)}"></label>`}</div><button id="finish-layout-reset">恢复此项默认位置</button><p class="finish-help">${captions?'调小距底部可下移字幕；左右留白同时决定横向位置与行宽。':'位置指框选区域左上角。'}也可拖动画面中的虚线框；保存前核对广告遮挡参考。</p></details>`;
  }
  function useManualCaptionLayout(){if(model.packaging.enabled&&!Object.hasOwn(model.packaging,'placements'))model.packaging.placements={};}
  function editLayout(field,value){
    if(!Number.isFinite(value))throw Error('请输入有效位置数字。');
    if(layoutTarget==='captions'){
      useManualCaptionLayout();
      const low=field==='margin_v'?120:20,high=field==='margin_v'?620:180;
      model.style={...model.style,[field]:Math.round(Math.max(low,Math.min(high,value)))};
    }else model.packaging=changePlacement(model.packaging,layoutTarget,{[field]:value/100});
  }
  function drawLayoutHandles(){
    const layer=$('#finish-layout-handles');if(!layer)return;
    layer.hidden=mode!=='captions'||!$('#finish-drag-enabled')?.checked||busy||playing;
    if(layer.hidden)return;
    const resolved=packagingLayout(),show=packagingActive(model.packaging,resolved,audio.currentTime||0);
    const caption=$('#finish-caption');
    let rect=null,label='';
    if(subtab==='captions'&&caption.textContent){
      const bounds=caption.getBoundingClientRect(),stage=$('.finish-portrait').getBoundingClientRect();
      rect={x:(bounds.left-stage.left)/stage.width*720,y:(bounds.top-stage.top)/stage.height*1280,w:bounds.width/stage.width*720,h:bounds.height/stage.height*1280};label='拖动字幕';
    }else if(subtab==='packaging'&&show){
      const p=placementValue(model.packaging,layoutTarget),base=placementBases[layoutTarget];
      rect={x:p.x*720,y:p.y*1280,w:base.w*p.scale,h:base.h*p.scale};label=layoutTarget==='images'?'拖动商品图':'拖动优惠文字';
    }
    if(!rect){layer.innerHTML='';return;}
    let handle=layer.firstElementChild;
    if(!handle){handle=document.createElement('div');handle.className='finish-drag-handle';handle.setAttribute('role','img');layer.append(handle);}
    handle.dataset.layoutDrag=layoutTarget;handle.setAttribute('aria-label',label);handle.title=label;
    Object.assign(handle.style,{left:rect.x/720*100+'%',top:rect.y/1280*100+'%',width:rect.w/720*100+'%',height:rect.h/1280*100+'%'});
  }
  async function cutoutSelected(){
    busy=true;state();pause();message('正在去除所选商品图白底，原图保留…');
    const failed=[];let adopted=0;
    try{
      for(const id of model.packaging.image_ids){
        try{
          const item=await api(base+'/finishing/images/'+enc(id)+'/cutout'+query,'POST',{});if(!alive())return;
          images=images.map(old=>old.id===id?item:old);
          if(item.cutout?.status==='ready'){model.packaging.image_variants={...model.packaging.image_variants,[id]:'cutout'};adopted++;}
          else failed.push(item.name+'：背景需人工核对');
        }catch(error){failed.push(error.message);}
      }
      saved.images=clone(images);model.images=clone(images);
      if(adopted)change();drawInspector();drawPackagingPreview();
      message(`已生成并选用 ${adopted} 张透明商品图草稿。${failed.join('；')}${adopted?'检查产品边缘后保存采用。':''}`,Boolean(failed.length));
    }finally{busy=false;if(alive())state();drawLayoutHandles();}
  }
  function appendProductDefault(){
    $('#finish-inspector .finish-product-default')?.remove();
    const detail=document.createElement('details');detail.className='finish-product-default';
    detail.innerHTML=`<summary>本产品默认设置</summary><p class="finish-help">将已保存的字幕样式和商品优惠，供当前产品的新制作作为待核对默认。不会覆盖现有工程，也不复制本条配乐或音效时间。</p><p class="finish-help">${!defaultsLoaded?'尚未读取产品默认':productDefault?.saved?`已保存默认版本 ${Number(productDefault.revision)||0}`:'尚未设置产品默认'}${model.inherited_from?' · 本条已载入产品默认，仍需保存采用。':''}</p>${!defaultsLoaded?'<button id="finish-default-load">读取产品默认</button>':''}<button id="finish-default-save">把已保存配置设为本产品默认</button>${dirty?'<p class="finish-help">请先保存本页修改，再设置产品默认。</p>':''}`;
    $('#finish-inspector').append(detail);
  }
  async function loadProductDefault(){
    if(defaultsLoading)return;defaultsLoading=true;
    try{const value=await api(base+'/finishing/product-default'+query);if(!alive())return;productDefault=value;defaultsLoaded=true;appendProductDefault();state();}
    catch(error){message('产品默认读取失败，可继续编辑当前工程：'+error.message,true);}finally{defaultsLoading=false;}
  }
  async function uploadProductImage(file){
    const issue=imageUploadIssue(file);if(issue){message(issue,true);return;}
    busy=true;state();pause();message('正在添加本产品图片…');
    try{
      const content_base64=await new Promise((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(String(reader.result).split(',')[1]);reader.onerror=()=>reject(new Error('图片读取失败，请重新选择。'));reader.readAsDataURL(file);});
      const item=await api(base+'/finishing/images'+query,'POST',{filename:file.name,content_base64});if(!alive())return;
      images=[...images.filter(image=>image.id!==item.id),item];saved.images=clone(images);model.images=clone(images);
      if(model.packaging.image_ids.length<2||model.packaging.image_ids.includes(item.id))model.packaging=chooseProductImage(model.packaging,item,true);
      change();
      drawInspector();drawPackagingPreview();message(item.cutout?.status==='ready'?'图片已自动去白底，原图仍保留。请检查透明边缘后保存采用。':'原图已加入；背景未能可靠分离，请检查图片后采用。');
    }catch(error){message(error.message,true);}finally{busy=false;if(alive())state();}
  }
  async function loadEffects(){
    if(effectsLoaded||effectsLoading)return;effectsLoading=true;
    try{const value=await api(base+'/finishing/effects'+query);if(!alive())return;effectsCatalog=value.items||[];effectSuggestions=value.suggestions||[];effectsLoaded=true;if(subtab==='effects')drawInspector();}
    catch(error){message('音效读取失败：'+error.message,true);}finally{effectsLoading=false;}
  }
  function drawEffects(){
    effectIndex=Math.max(0,Math.min(effectIndex,model.effects.length-1));
    const effect=model.effects[effectIndex],slotId=model.captions[cueIndex]?.slot_id;
    const suggestions=effectSuggestions.filter(item=>!item.slot_id||item.slot_id===slotId).slice(0,3);
    const adopted=item=>model.effects.some(value=>value.asset_id===item.asset_id&&Math.abs(value.start-item.start)<.01);
    $('#finish-inspector').innerHTML=`<h3>音效安排</h3><p class="finish-help">建议只用于轻提示和转场，不模拟真实清洁效果。试听后再决定是否采用。</p><section class="finish-suggestions"><strong>当前段建议</strong>${!effectsLoaded?'<p>音效建议尚未载入。</p><button id="finish-effects-load">读取音效建议</button>':suggestions.length?suggestions.map(item=>`<div class="finish-suggestion"><p>${esc(effectsCatalog.find(entry=>entry.id===item.asset_id)?.name||item.asset_id)} · ${time(item.start)}</p><small>${esc(item.reason||'请结合画面与口播核对')}</small><div class="finish-actions"><button data-effect-listen="${esc(item.asset_id)}">试听</button><button data-effect-adopt="${esc(item.id)}" ${adopted(item)?'disabled':''}>${adopted(item)?'已加入草稿':'采用并启用'}</button></div></div>`).join(''):'<p>当前段没有合适建议，可从下方音效库选择。</p>'}</section><div class="finish-region-toolbar"><label>已安排音效<select id="finish-effect-region">${model.effects.map((item,index)=>`<option value="${index}" ${index===effectIndex?'selected':''}>${index+1} · ${time(item.start)} · ${esc(effectsCatalog.find(entry=>entry.id===item.asset_id)?.name||item.asset_id)}${item.enabled?'':' · 已停用'}</option>`).join('')||'<option>暂无音效</option>'}</select></label></div>${effect?`<label class="finish-inline"><input id="finish-effect-enabled" type="checkbox" ${effect.enabled?'checked':''}>启用此音效</label><div class="finish-fields"><label>出现秒数<input id="finish-effect-start" type="number" min="0" max="${duration}" step="0.01" value="${effect.start}"></label><label>音量 dB<input id="finish-effect-gain" type="number" min="-36" max="-6" step="1" value="${effect.gain_db}"></label></div><div class="finish-actions"><button data-effect-listen="${esc(effect.asset_id)}">试听此音效</button><button id="finish-effect-remove">移除音效</button></div>`:''}<details><summary>从音效库添加</summary><label>选择音效<select id="finish-effect-library">${effectsCatalog.map(item=>`<option value="${esc(item.id)}">${esc(item.name)} · ${Number(item.duration).toFixed(2)} 秒</option>`).join('')}</select></label><button id="finish-effect-add" ${!effectsCatalog.length?'disabled':''}>加入当前播放位置</button></details><button id="finish-mix" class="primary">保存并生成混音试听</button><p class="finish-help">采用只改本页草稿，点击保存后才进入正式混音。</p>`;
  }
  function drawInspector() {
    const cue = model.captions[cueIndex], slot = model.slots.find(row=>row.id === cue?.slot_id) || {};
    if(subtab === 'packaging'){drawPackaging();appendProductDefault();state();return;}
    if(subtab === 'effects'){drawEffects();appendProductDefault();state();return;}
    if (subtab === 'music') {
      musicIndex=Math.max(0,Math.min(musicIndex,model.bgm_segments.length-1));
      const bgm=model.bgm_segments[musicIndex];
      $('#finish-inspector').innerHTML=`<h3>配乐安排</h3><p class="finish-help">只给需要的片段配乐；口播出现时自动压低配乐。未安排区间保持纯口播。</p><div class="finish-region-toolbar"><label>配乐区间<select id="finish-music-region">${model.bgm_segments.map((item,index)=>`<option value="${index}" ${index===musicIndex?'selected':''}>${index+1} · ${time(item.start)}–${time(item.end)}${item.enabled?'':' · 已停用'}</option>`).join('')||'<option>暂无配乐区间</option>'}</select></label><button id="finish-music-add">添加当前段</button></div>${bgm?`<label class="finish-inline"><input type="checkbox" id="finish-bgm-enabled" ${bgm.enabled?'checked':''}>启用这个区间</label><label>选择配乐<select id="finish-bgm-choice"><option value="">请选择</option>${music.map(item=>`<option value="${esc(item.id)}" ${item.id===bgm.asset_id?'selected':''}>${esc(item.name)}</option>`).join('')}</select></label><button id="finish-listen-music" ${!bgm.asset_id?'disabled':''}>试听这首配乐</button><label>配乐强弱<input id="finish-bgm-gain" type="range" min="-36" max="0" step="1" value="${bgm.gain_db??-12}"></label><p class="finish-help">${bgm.gain_db??-12} dB · 以实际混音听感为准</p><div class="finish-fields"><label>开始秒数<input id="finish-bgm-start" type="number" min="0" max="${duration}" step="0.01" value="${bgm.start}"></label><label>结束秒数<input id="finish-bgm-end" type="number" min="0" max="${duration}" step="0.01" value="${bgm.end}"></label></div><button id="finish-music-current">设为当前分段</button><details><summary>更多声音调整</summary><label>从音乐第几秒取用<input id="finish-bgm-source" type="number" min="0" step="0.01" value="${bgm.source_start??0}"></label><div class="finish-fields"><label>淡入秒数<input id="finish-bgm-fade-in" type="number" min="0" max="5" step="0.1" value="${bgm.fade_in??.3}"></label><label>淡出秒数<input id="finish-bgm-fade-out" type="number" min="0" max="5" step="0.1" value="${bgm.fade_out??.5}"></label></div><label class="finish-inline"><input id="finish-bgm-ducking" type="checkbox" ${bgm.ducking!==false?'checked':''}>口播优先，自动压低配乐</label><button id="finish-music-remove" class="danger">移除此配乐区间</button></details>`:'<p class="finish-empty">先定位需要配乐的段落，再点击“添加当前段”。</p>'}<button id="finish-mix" class="primary">保存并生成混音试听</button><p class="finish-help">混音会包含全部已启用配乐和音效。保存后旧成片保持原样。</p>`;
    } else if (cue) {
      $('#finish-inspector').innerHTML = `<h3>当前这句 · ${esc(cue.slot_id)}</h3><label>泰文显示字幕<textarea id="finish-text" lang="th" rows="4" maxlength="2000">${esc(cue.text)}</textarea></label><p class="finish-help">这里只调整显示字幕，不重新配音；改动含义请返回文案和口播。</p><label>中文参考</label><p class="finish-chinese">${esc(slot.zh || '')}</p><div class="finish-actions"><button id="finish-wrap">当前句按词语换行</button><button id="finish-wrap-all">整批按词语换行</button><button id="finish-split">在播放位置拆成两屏</button><button id="finish-merge" ${model.captions[cueIndex+1]?.slot_id !== cue.slot_id ? 'disabled' : ''}>合并下一屏</button></div><p class="finish-help">整批换行保留口播与时间轴；放不进两行的句子会单独列出。拆屏时先暂停在真实气口。</p>${wrapResultHTML()}<div class="finish-fields"><label>文字大小<select id="finish-font">${[32,36,40,42,46,50,54].map(size=>`<option value="${size}" ${model.style.font_size === size ? 'selected' : ''}>${size}</option>`).join('')}</select></label><label>字幕位置<select id="finish-position">${[[300,'画面下方'],[400,'稍向上'],[230,'稍向下'],[480,'避开商品优惠区']].map(([value,label])=>`<option value="${value}" ${Math.abs(model.style.margin_v-value)<1 ? 'selected' : ''}>${label}</option>`).join('')}<option value="${model.style.margin_v}" ${![300,400,230,480].includes(model.style.margin_v) ? 'selected' : ''}>当前位置</option></select></label></div>${layoutControls()}<details><summary>更多调整</summary><div class="finish-fields"><label>开始秒数<input id="finish-cue-start" type="number" step="0.01" min="${slot.start ?? 0}" max="${slot.end ?? duration}" value="${cue.start}"></label><label>结束秒数<input id="finish-cue-end" type="number" step="0.01" min="${slot.start ?? 0}" max="${slot.end ?? duration}" value="${cue.end}"></label></div></details><p class="finish-help">排版目标：完整显示泰文，避开操作动作和广告控件。仍需实际播放核对。</p><div class="finish-actions"><a href="/api${base}/finishing/subtitles/th.srt${query}" download>导出已保存泰文 SRT</a><a href="/api${base}/finishing/subtitles/zh.srt${query}" download>中文对照 SRT</a></div>`;
    }
    root.querySelectorAll('#finish-inspector a[download]').forEach(link=>{
      if(!model.saved || model.stale){link.removeAttribute('href');link.setAttribute('aria-disabled','true');link.textContent=!model.saved?'先保存后导出字幕':'核对更新后导出字幕';}
      else link.setAttribute('download',link.href.includes('/zh.srt')?'zh.srt':'th.srt');
    });
    appendProductDefault();state();
  }
  function frameAt(currentTime) {
    const index = slotAt(master.slots,currentTime);
    if(index >= 0) return masterPictureAt(master.slots[index],currentTime,master.reference,master.picture_plan);
    const insertion = (master.timeline || []).find(row=>row.kind === 'reference_only' && currentTime >= row.start && currentTime < row.end);
    if (insertion) return masterPictureAt({...insertion,master_group_id:insertion.master_group_id || insertion.picture_group_id || insertion.group_id,master_reference_start:insertion.master_reference_start ?? insertion.reference_start,master_covered_duration:insertion.master_covered_duration ?? insertion.end-insertion.start},currentTime,master.reference,master.picture_plan);
    return {gap:true,reason:'当前位置暂无对应画面'};
  }
  function sync() {
    if(!alive())return;
    const currentTime = Math.min(audio.currentTime || 0, Math.max(0,duration - 1/32000));
    transport.update(frameAt(currentTime),audio,1);
    const index = captionAt(model.captions,currentTime), overlay = $('#finish-caption');
    if(playing && stopAt === null && index >= 0 && index !== cueIndex){cueIndex=index;drawSelect();drawInspector();}
    const preview=captionPreview(model,dirty),displayIndex=captionAt(preview.captions,currentTime);
    overlay.textContent = displayIndex >= 0 ? preview.captions[displayIndex].text : '';
    $('#finish-caption-preview-state').textContent=preview.calibrated?' 字幕已采用导出断行；显示内容与实际成片仍请核对。':' 字幕为草稿预览，保存后校准断行。';
    overlay.style.setProperty('--caption-size',model.style.font_size);
    overlay.style.bottom = `${model.style.margin_v/1280*100}%`;
    overlay.style.left = `${(model.style.margin_l ?? 45)/720*100}%`; overlay.style.right = `${(model.style.margin_r ?? 45)/720*100}%`;
    drawLayoutHandles();
    syncPackaging(currentTime);
    $('#finish-clock').textContent = `${time(currentTime)} / ${time(duration)}`; $('#finish-scrub').value = currentTime;
    $('#finish-play').textContent = playing ? '暂停' : '播放本段';
  }
  function pause() {playing=false; audio.pause(); musicAudio.pause(); transport.stop(); cancelAnimationFrame(raf); remember();}
  function seek(value) { try {audio.currentTime = Math.max(0,Math.min(duration - 1/32000,value));} catch {} sync(); remember(); }
  function tick() { if(!alive() || !playing)return; if(stopAt !== null && audio.currentTime >= stopAt){pause();seek(stopAt - 1/32000);return;} sync(); raf=requestAnimationFrame(tick); }
  function select(index) {pause(); cueIndex=Math.max(0,Math.min(model.captions.length-1,index));drawSelect();drawInspector();seek(model.captions[cueIndex]?.start || 0);}
  async function play(all=false) {if(playing){pause();sync();return;} musicAudio.pause();if(!all){seek(model.captions[cueIndex]?.start || 0);stopAt=model.captions[cueIndex]?.end || duration;}else{stopAt=null;if(audio.currentTime >= duration-.02)seek(0);}playing=true;sync();raf=requestAnimationFrame(tick);}
  async function save(rebuild=false) {
    if(busy)return false;
    if(!rebuild && finishingState(model).needsRebuild){message('请先更新到当前时轴，再核对后保存。',true);return false;}
    if(!rebuild){try{model.captions.forEach(cue=>validateCaptionLines(cue.text));}catch(error){message(error.message,true);return false;}}
    busy=true;state();pause();
    try {
      saved = await api(base+'/finishing'+query,'PUT',{revision:saved.revision,master_signature:saved.master_signature,captions:model.captions,style:model.style,bgm:model.bgm,bgm_segments:model.bgm_segments,effects:model.effects,packaging:model.packaging,...(rebuild?{rebuild:true}:{})});
      if(!alive())return false; model=clone(saved);model.bgm_segments=editableMusicSegments(model);model.effects=clone(model.effects||[]);model.packaging=editablePackaging(model.packaging);images=saved.images||images;dirty=false;sessionStorage.removeItem(draftKey);drawSelect();drawInspector();drawPackagingPreview();sync();message(rebuild?'人工字幕已保留并迁移到当前时轴；这不是自动准确对齐，请逐句核对实际气口后点击“已核对，保存采用”。':model.stale?'设置已保存，仍需处理上方提示后才能导出。':'已保存并采用。下一次导出会使用这些设置，旧视频保持原样。');return true;
    }catch(error){message(error.message,true);return false;}finally{busy=false;if(alive())state();}
  }
  async function mix() {
    if(model.stale){message('请先处理上方提示并完成核对保存，再生成混音试听。',true);return;}
    if(!await save())return;busy=true;state();message('正在生成本地混音试听…');
    try{const value=await api(base+'/finishing/preview'+query,'POST',{revision:saved.revision,signature:saved.signature});if(!alive())return;pendingSeek=audio.currentTime;previewSignature=saved.signature;audio.src=value.url;audio.load();message('混音试听已就绪，点击播放本段或播放全片。');}catch(error){message(error.message,true);}finally{busy=false;if(alive())state();}
  }
  let renderState = null;
  async function refreshExport() {
    clearTimeout(renderTimer);
    $('#finish-export-start').disabled=true;
    if(!finishingState(model,{busy,dirty}).canExport){renderState=null;$('#finish-render-status').textContent=!model.saved?'请先保存并采用默认设置，再导出与当前预览一致的检查片。':model.stale?'请先核对并保存当前设置。':'请先保存未提交修改。';return;}
    try{
      const value=await api(base+'/master/render'+query);if(!alive())return;renderState=value;
      const matching=renderState.binding?.finishing_signature===saved.signature;
      const reasons=[...(renderState.readiness?.blocking_reasons || []),...(!matching?['已保存配置在其他页面变化，请刷新当前页面核对后导出。']:[])];
      $('#finish-render-status').textContent=[renderState.message,...reasons].filter(Boolean).join('；');
      $('#finish-export-start').disabled=!matching||!finishingState(model,{busy,dirty}).canExport||!renderState.readiness?.can_render_review||['running','cancelling'].includes(renderState.status);
      $('#finish-export-cancel').hidden=!['running','cancelling'].includes(renderState.status);
      const filename=exportedMasterFile(renderState);
      if(renderState.status==='ready' && filename && matching){const link=document.createElement('a');link.textContent=' 下载完整检查片';link.href=`/api${base}/master/renders/${enc(renderState.render_id)}/files/${enc(filename)}${query}`;link.setAttribute('download',filename);$('#finish-render-status').append(link);}
      if(['running','cancelling'].includes(renderState.status))renderTimer=setTimeout(refreshExport,3000);
    }catch(error){renderState=null;$('#finish-export-start').disabled=true;message(error.message,true);}
  }
  on(root,'click',async event=>{
    const button=event.target.closest('button'); if(!button || button.disabled)return;
    if(busy && !['finish-play','finish-play-all'].includes(button.id))return;
    try{
      if(button.dataset.tab){pause();subtab=button.dataset.tab;layoutTarget=subtab==='packaging'?'images':'captions';state();drawInspector();drawLayoutHandles();if(subtab==='effects')loadEffects();return;}
      if(button.dataset.wrapCue!==undefined){select(Number(button.dataset.wrapCue));return;}
      if(button.dataset.effectListen){const item=effectsCatalog.find(row=>row.id===button.dataset.effectListen);if(item){pause();musicAudio.src=item.media_url||item.url;musicAudio.hidden=false;await musicAudio.play();}return;}
      if(button.dataset.effectAdopt){const item=effectSuggestions.find(row=>row.id===button.dataset.effectAdopt);model.effects=adoptEffectSuggestion(model.effects,item,'E'+crypto.randomUUID().replaceAll('-','').slice(0,24));effectIndex=model.effects.length-1;change();drawInspector();message('音效建议已加入本页草稿，保存后才用于混音。');return;}
      switch(button.id){
        case 'finish-play': await play();break;case 'finish-play-all':await play(true);break;
        case 'finish-prev':select(cueIndex-1);break;case 'finish-next':select(cueIndex+1);break;
        case 'finish-save':await save();break;case 'finish-rebuild':await save(true);break;
        case 'finish-undo':pause();model=clone(saved);model.bgm_segments=editableMusicSegments(model);model.effects=clone(model.effects||[]);model.packaging=editablePackaging(model.packaging);dirty=false;sessionStorage.removeItem(draftKey);drawSelect();drawInspector();drawPackagingPreview();state();sync();message('已恢复到上次保存设置。');break;
        case 'finish-packaging-seek':{pause();const layout=packagingLayout(),index=packagingCueIndex(model.captions,layout);if(index>=0){cueIndex=index;drawSelect();drawInspector();}seek(layout?.start||0);break;}
        case 'finish-packaging-avoid':model.style.margin_v=480;change();drawInspector();message('字幕已上移避开商品区，请播放核对画面后保存。');break;
        case 'finish-default-load':await loadProductDefault();break;
        case 'finish-effects-load':await loadEffects();break;
        case 'finish-default-save':{
          if(dirty||!model.saved||model.stale||!defaultsLoaded)break;
          busy=true;state();pause();
          try{const value=await api(base+'/finishing/product-default'+query,'PUT',{revision:productDefault?.revision||0,finishing_revision:saved.revision,signature:saved.signature});if(!alive())break;productDefault=value;drawInspector();message('已设置当前产品默认；只供之后的新制作载入，不覆盖已有工程。');}
          finally{busy=false;if(alive())state();}break;
        }
        case 'finish-wrap':await wrapCaptions(false);break;
        case 'finish-wrap-all':await wrapCaptions(true);break;
        case 'finish-product-cutout':await cutoutSelected();break;
        case 'finish-product-original':delete model.packaging.image_variants;change();drawInspector();drawPackagingPreview();break;
        case 'finish-layout-reset':if(layoutTarget==='captions'){model.style={...model.style,margin_l:50,margin_r:120,margin_v:model.packaging.enabled?480:260};}else{const placements={...model.packaging.placements};delete placements[layoutTarget];if(Object.keys(placements).length)model.packaging.placements=placements;else delete model.packaging.placements;}change();drawInspector();drawPackagingPreview();break;
        case 'finish-split':{const field=$('#finish-text');const parts=splitCaption(model.captions[cueIndex],field.selectionStart,audio.currentTime,`cue-${Date.now()}`);model.captions.splice(cueIndex,1,...parts);wrapReport=null;change();drawSelect();drawInspector();break;}
        case 'finish-merge':{const current=model.captions[cueIndex],next=model.captions[cueIndex+1];if(next?.slot_id!==current.slot_id)break;const merged=validateCaptionLines(current.text+'\n'+next.text);current.text=merged;current.end=next.end;model.captions.splice(cueIndex+1,1);wrapReport=null;change();drawSelect();drawInspector();break;}
        case 'finish-listen-music':{pause();const item=music.find(row=>row.id===model.bgm_segments[musicIndex]?.asset_id);if(!item)break;musicAudio.src=item.media_url || item.url;musicAudio.hidden=false;await musicAudio.play();break;}
        case 'finish-music-add':{const range=selectedRange(model.slots,model.captions[cueIndex],duration);model.bgm_segments.push(bindMusicToCurrent({id:'B'+crypto.randomUUID().replaceAll('-','').slice(0,24),enabled:true,asset_id:'',...range,source_start:0,gain_db:-12,ducking:true,fade_in:Math.min(.3,(range.end-range.start)/4),fade_out:Math.min(.5,(range.end-range.start)/4)},model.slots,model.captions[cueIndex],duration));musicIndex=model.bgm_segments.length-1;change();drawInspector();message('已添加配乐区间，请选择音乐后保存。');break;}
        case 'finish-music-remove':model.bgm_segments.splice(musicIndex,1);musicIndex=Math.max(0,musicIndex-1);change();drawInspector();break;
        case 'finish-music-current':{const bgm=model.bgm_segments[musicIndex];if(bgm){model.bgm_segments[musicIndex]=bindMusicToCurrent(bgm,model.slots,model.captions[cueIndex],duration);change();drawInspector();}break;}
        case 'finish-effect-remove':model.effects.splice(effectIndex,1);effectIndex=Math.max(0,effectIndex-1);change();drawInspector();break;
        case 'finish-effect-add':{const asset_id=$('#finish-effect-library')?.value;model.effects=adoptEffectSuggestion(model.effects,{asset_id,start:audio.currentTime,gain_db:-16},'E'+crypto.randomUUID().replaceAll('-','').slice(0,24));effectIndex=model.effects.length-1;change();drawInspector();message('音效已加入本页草稿。');break;}
        case 'finish-mix':await mix();break;
        case 'finish-export-refresh':await refreshExport();break;
        case 'finish-export-start':if(!finishingState(model,{busy,dirty}).canExport||!renderState||renderState.binding?.finishing_signature!==saved.signature)return;button.disabled=true;await api(base+'/master/render'+query,'POST',{render_signature:renderState.render_signature});await refreshExport();break;
        case 'finish-export-cancel':if(renderState)await api(base+`/master/renders/${enc(renderState.render_id)}/cancel`+query,'POST',{});await refreshExport();break;
      }
    }catch(error){message(error.message,true);}
  });
  on(root,'input',event=>{
    if(busy)return;
    const input=event.target;
    if(input.id==='finish-text'){model.captions[cueIndex].text=input.value;change();}
    else if(input.dataset.offerIndex!==undefined){model.packaging.texts[Number(input.dataset.offerIndex)]=input.value;change();drawPackagingPreview();}
    else if(input.id==='finish-scrub'){pause();seek(Number(input.value));}
  });
  on(root,'change',event=>{
    if(busy)return;
    const input=event.target, value=Number(input.value);
    if(input.id==='finish-segment'){select(value);return;}
    if(input.id==='finish-music-region'){musicIndex=value;pause();drawInspector();return;}
    if(input.id==='finish-effect-region'){effectIndex=value;pause();drawInspector();return;}
    if(input.id==='finish-layout-target'){layoutTarget=input.value;drawInspector();drawLayoutHandles();return;}
    if(input.id==='finish-drag-enabled'){drawLayoutHandles();return;}
    if(input.dataset.layoutField){try{editLayout(input.dataset.layoutField,value);change();drawPackagingPreview();drawInspector();}catch(error){message(error.message,true);}return;}
    if(input.id==='finish-guide'){$('#finish-ad-guide').hidden=!input.checked;return;}
    if(input.id==='finish-product-image-upload'){uploadProductImage(input.files?.[0]);return;}
    if(input.dataset.productImage){try{model.packaging=chooseProductImage(model.packaging,images.find(item=>item.id===input.dataset.productImage),input.checked);change();drawPackagingPreview();}catch(error){input.checked=false;message(error.message,true);}return;}
    if(input.id==='finish-packaging-enabled'){model.packaging.enabled=input.checked;change();drawInspector();drawPackagingPreview();return;}
    if(input.id==='finish-packaging-slot'){model.packaging.timing.slot_id=input.value;change();drawInspector();drawPackagingPreview();return;}
    if(input.id==='finish-packaging-offset'){model.packaging.timing.offset=value;change();drawInspector();drawPackagingPreview();return;}
    const cue=model.captions[cueIndex],bgm=model.bgm_segments[musicIndex],effect=model.effects[effectIndex];
    const fields={'finish-font':()=>model.style.font_size=value,'finish-position':()=>{useManualCaptionLayout();model.style.margin_v=value;},'finish-cue-start':()=>cue.start=value,'finish-cue-end':()=>cue.end=value,'finish-bgm-enabled':()=>bgm.enabled=input.checked,'finish-bgm-choice':()=>model.bgm_segments[musicIndex]=changeAudioAsset(bgm,input.value),'finish-bgm-gain':()=>bgm.gain_db=value,'finish-bgm-start':()=>model.bgm_segments[musicIndex]=editMusicTime(bgm,'start',value),'finish-bgm-end':()=>model.bgm_segments[musicIndex]=editMusicTime(bgm,'end',value),'finish-bgm-source':()=>bgm.source_start=value,'finish-bgm-fade-in':()=>bgm.fade_in=value,'finish-bgm-fade-out':()=>bgm.fade_out=value,'finish-bgm-ducking':()=>bgm.ducking=input.checked,'finish-effect-enabled':()=>effect.enabled=input.checked,'finish-effect-start':()=>effect.start=value,'finish-effect-gain':()=>effect.gain_db=value};
    if(fields[input.id]){fields[input.id]();change();drawSelect();if(input.id.startsWith('finish-bgm-')||input.id.startsWith('finish-effect-'))drawInspector();}
  });
  on(root,'pointerdown',event=>{
    const handle=event.target.closest('[data-layout-drag]');
    if(!handle||busy||playing||event.button!==0)return;
    event.preventDefault();pause();layoutTarget=handle.dataset.layoutDrag;
    const stage=$('.finish-portrait').getBoundingClientRect();
    drag={id:event.pointerId,x:event.clientX,y:event.clientY,w:stage.width,h:stage.height,style:clone(model.style),packaging:clone(model.packaging)};
    handle.setPointerCapture(event.pointerId);
  });
  on(root,'pointermove',event=>{
    if(!drag||event.pointerId!==drag.id)return;
    const dx=(event.clientX-drag.x)/drag.w*720,dy=(event.clientY-drag.y)/drag.h*1280;
    if(layoutTarget==='captions'){useManualCaptionLayout();model.style=moveCaption(drag.style,dx,dy);}
    else {const p=placementValue(drag.packaging,layoutTarget);model.packaging=changePlacement(drag.packaging,layoutTarget,{x:p.x+dx/720,y:p.y+dy/1280});}
    change();drawPackagingPreview();
  });
  const endDrag=event=>{if(drag&&event.pointerId===drag.id){drag=null;drawInspector();drawLayoutHandles();}};
  on(root,'pointerup',endDrag);on(root,'pointercancel',endDrag);
  on(window,'resize',()=>drawLayoutHandles());
  on(audio,'ended' ,()=>{pause();sync();});on(audio,'error',()=>{pause();message('音频读取失败，请检查口播文件或重新生成混音试听。',true);});
  on($('#finish-packaging-saved'),'load',()=>{overlayReady=true;syncPackaging(audio.currentTime||0);});
  on($('#finish-packaging-saved'),'error',()=>{overlayReady=false;syncPackaging(audio.currentTime||0);message('已保存包装图片层未能载入，当前仅显示位置草稿。请刷新或重新保存后核对。',true);});
  on(audio,'loadedmetadata',()=>{if(!playing){seek(pendingSeek ?? previous.playbackTime ?? model.captions[cueIndex]?.start ?? 0);pendingSeek=null;}});
  on(window,'beforeunload',event=>{if(dirty&&alive()){stash();event.preventDefault();event.returnValue='';}});
  const removeGuard=ctx.setBeforeNavigate?.(()=>{remember();if(busy){message('正在保存或生成试听，请稍后切换。',true);return false;}if(!dirty)return true;stash();return window.confirm('有未保存设置，离开后会保留本页草稿。仍要离开吗？');});
  function destroy(){if(disposed)return;disposed=true;pause();abort.abort();transport.dispose();clearTimeout(renderTimer);removeGuard?.();observer.disconnect();}
  const observer=new MutationObserver(()=>{if(!alive())destroy();});observer.observe(document.getElementById('main') || document.body,{childList:true,subtree:true});
  drawSelect();drawInspector();drawPackagingPreview();state();seek(previous.playbackTime || model.captions[cueIndex]?.start || 0);loadProductDefault();
  if(mode==='sound'&&!music.length){try{const catalog=await api(base+'/finishing/bgm'+query);if(alive()){music=catalog.items || [];drawInspector();if(!music.length)message(catalog.message || '未找到可用配乐，请检查泰国 BGM 目录。');}}catch(error){message(error.message,true);}}
}
