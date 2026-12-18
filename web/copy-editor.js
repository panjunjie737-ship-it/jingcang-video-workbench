import {createReference} from './copy-reference.js';
import {exportMarkup,wireExport} from './copy-download.js';
import {protectDraft} from './navigation-guard.js';
import {newUuid} from './uuid.js';
export function directProductionPath(productId,productionId){
  if(!String(productionId||'').trim())throw new Error('制作任务编号缺失');
  return 'products/source/'+encodeURIComponent(productId)+'/production/'+encodeURIComponent(productionId);
}
const kinds={transcript:'原文待听校',brand:'品牌适配',localization:'本土化表达',meaning:'意思待核对',speaker:'说话人待核对'};
export const sourceIssues=row=>(row.issues||[]).filter(p=>p.origin!=='translation'&&!p.resolved);
export const translationIssues=row=>(row.issues||[]).filter(p=>p.origin==='translation'&&!p.resolved);
export function copyLineStatus(row,changed=false){
  if(!row.th)return 'missing';
  if(changed||row.translation_stale||row.translation_status==='stale')return 'stale';
  if(row.translation_needs_repair||row.translation_status==='needs_repair'||translationIssues(row).length)return 'needs_repair';
  return 'ready';
}
export function copyReviewState(draft,changedIds=[]){
  const changed=new Set(changedIds),lines=draft.lines||[],targets=new Set(draft.translate_target_ids||[]);
  let stale=0,repair=0,meaning=0;
  for(const row of lines){
    const status=copyLineStatus(row,changed.has(row.id));
    meaning+=sourceIssues(row).filter(p=>p.kind!=='speaker').length;
    if(status==='missing'||status==='stale')stale++;
    if(status==='needs_repair')repair++;
    if(status!=='ready')targets.add(row.id);
  }
  return {meaning,stale,repair,targets:lines.filter(row=>targets.has(row.id)).map(row=>row.id)};
}
const thaiStatusLabels={missing:'待译',stale:'待更新',needs_repair:'泰文待纠错',ready:'已生成并通过回译检查'};
const awaitingAudit=(row,status)=>status==='needs_repair'&&row.translation_repair_state?.phase==='audit';
const thaiStatusLabel=(row,status)=>awaitingAudit(row,status)?'待回译检查':thaiStatusLabels[status];
export function manualFrameworkDocument(product,id,source){
  if(source.status!=='ready'||source.product_id!==product.product_id||source.id!==id||!Array.isArray(source.raw_rows)||!source.raw_rows.length)throw new Error('原片转写尚未就绪，请返回提取记录核对。');
  const size=Math.ceil(source.raw_rows.length/100),segments=[];
  let previousEnd=0;
  for(let i=0;i<source.raw_rows.length;i+=size){
    const rows=source.raw_rows.slice(i,i+size),original=rows.map(row=>String(row.text||'').trim()).join('\n');
    if(!original.trim()||original.length>4000)throw new Error('原文分段超出框架编辑器限制，请先在提取记录中核对原文。');
    const first=Number(rows[0].start),last=Number(rows.at(-1).end);
    const timed=Number.isFinite(first)&&Number.isFinite(last)&&first>=previousEnd&&last>first&&last<=86400;
    if(timed)previousEnd=last;
    const range=Number.isFinite(first)&&Number.isFinite(last)?`原片参考 ${first.toFixed(2)}–${last.toFixed(2)} 秒；`:'';
    segments.push({key:'new_'+newUuid().replaceAll('-',''),role:'',material_description:'',
      script_original:original,original_language:({'zh':'中文','th':'泰语','en':'英语','vi':'越南语','id':'印尼语','ms':'马来语'})[String(source.language||'').toLowerCase()]||String(source.language||''),
      script_zh:'',script_th:'',visual_description:'',replacement_description:'',
      edit_notes:range+'原文由本机语音识别生成，待人工听校。',start:timed?first:null,end:timed?last:null});
  }
  const name=String(source.name||'原片').replace(/\.[^.]+$/,'').slice(0,290)+' · 人工框架';
  return {request_id:newUuid(),product_id:product.product_id,framework_id:null,expected_revision:null,
    name,declared_version:'v1',source_url:source.source_url||'',
    source_note:`原片：${source.name}；提取任务 ${id}；SHA256 ${source.sha256||'未记录'}。原文由本机语音识别生成，待人工听校；参考时间不是新口播时间。`,
    segments};
}
export async function renderCopy(ctx,product,id,source){
  const {root,api,esc,navigate,isCurrent}=ctx;
  const back='products/source/'+encodeURIComponent(product.product_id),query='?'+new URLSearchParams({product_id:product.product_id});
  const endpoint='/browser/intake/'+id+'/copy';
  const cacheKey='framework-copy:'+id;
  let draft=null,dirty=false,localChanges=new Set(),savedBasis=new Map(),conflictDraft=null,pollTimer=null,submitting=false;
  const rowBasis=row=>JSON.stringify([row.zh,row.speaker_id,draft.speakers[row.speaker_id]?.label,draft.speakers[row.speaker_id]?.role]);
  const rememberBasis=()=>{savedBasis=new Map((draft?.lines||[]).map(row=>[row.id,rowBasis(row)]));localChanges.clear();};
  const reference=createReference(ctx,id,query,()=>draft);
  const exportSelection={format:'txt',language:'all'};
  const alive=()=>isCurrent()&&root.isConnected;
  protectDraft(ctx,()=>dirty,'理解稿有未保存修改。离开会保留本页草稿，下游仍使用已保存的文案。仍要离开吗？');
  const cleanup=new MutationObserver(()=>{if(!alive()){clearTimeout(pollTimer);root.querySelectorAll('video,audio').forEach(media=>media.pause());cleanup.disconnect();}});
  cleanup.observe(document.body,{childList:true,subtree:true});
  const busy=()=>['queued','running'].includes(draft?.operation?.status);
  const classifying=()=>busy()&&draft?.operation?.mode==='classify';
  const operationMessage=operation=>(operation?.status==='failed'?(({prepare:'整理原文',translate:'生成泰文',repair_translation:'修正泰文',audit:'回译检查',classify:'内容分类'})[operation.failed_stage||operation.mode]||'文案处理')+'未完成：':'')+(operation?.message||'')+(operation?.started&&['queued','running'].includes(operation.status)?` · 已用 ${Math.max(0,Math.floor(Date.now()/1000-operation.started))} 秒，离开页面也会继续`:'');
  const message=(text,error=false)=>{const el=root.querySelector('#copy-message');if(el){el.textContent=text;el.classList.toggle('error-text',error);}};
  const operationNotice=()=>draft?.operation&&['queued','running','failed'].includes(draft.operation.status)?`<section class="panel" aria-label="文案处理进度"><p id="copy-operation-status" role="status" aria-live="polite" class="${draft.operation.status==='failed'?'error-text':''}">${esc(operationMessage(draft.operation))}</p><p class="muted">原视频和已完成的原文、文案结果会保留；继续处理会复用可用缓存。</p>${draft.operation.status==='failed'?'<button id="copy-resume" type="button" class="primary">从失败步骤继续</button>':''}</section>`:'';
  const sourceDiagnostic=()=>draft?.source_diagnostic?`<section id="copy-source-diagnostic" class="panel copy-source-diagnostic" role="alert"><strong>源音识别未通过</strong><p>${esc(draft.source_diagnostic)}</p><p class="muted">现有原文、中文和泰文仅作历史对照，均未被删除；在重新提供清晰口播或核对源音前，不能进入内容分类和配音。</p></section>`:'';
  const header=()=>`<nav class="product-breadcrumb"><button id="copy-back">← ${esc(product.name)}框架库</button><span>/ 文案工作台</span></nav><div class="page-head"><div><div class="eyebrow">SCRIPT WORKSPACE</div><h1>${classifying()?'正在整理内容分类':draft?.stage==='classified'?'文案已整理，查看内容分类':'先把整篇文案整理好'}</h1><p>${esc(source.name)} · ${Number(source.duration).toFixed(2)} 秒 · 源语言 ${esc(({zh:'中文',vi:'越南语',th:'泰语',en:'英语',id:'印尼语',ms:'马来语'})[source.language]||source.language)}</p></div><button id="copy-preview">查看原视频</button></div><ol class="copy-stages"><li class="${draft?.stage==='classified'||classifying()?'done':'current'}">1 · 文案整理与转译</li><li class="${draft?.stage==='classified'||classifying()?'current':''}">${draft?.stage==='classified'?'<button type="button" id="copy-show-classification">2 · 内容分类 ↓</button>':'2 · 内容分类'}</li><li>3 · 分角色口播与分镜</li></ol>`;
  function wireHeader(){
    root.querySelector('#copy-preview').onclick=()=>reference.toggle();
    root.querySelector('#copy-back').onclick=async()=>{if(dirty){try{await save(false);}catch{return;}}clearTimeout(pollTimer);navigate(back);};
  }
  function mark(text,problems){
    const ranges=[];
    for(const problem of problems.filter(p=>!p.resolved&&p.quote)){
      let start=0;
      while((start=text.indexOf(problem.quote,start))!==-1){const end=start+problem.quote.length;if(!ranges.some(r=>start<r.end&&end>r.start))ranges.push({start,end,reason:problem.reason});start=end;}
    }
    ranges.sort((a,b)=>a.start-b.start);let cursor=0,html='';
    for(const range of ranges){html+=esc(text.slice(cursor,range.start))+`<mark class="copy-problem-word" title="${esc(range.reason)}">${esc(text.slice(range.start,range.end))}</mark>`;cursor=range.end;}
    return html+esc(text.slice(cursor));
  }
  function capture(){
    if(!draft?.lines.length)return;
    draft.title=root.querySelector('#copy-title').value;
    for(const el of root.querySelectorAll('[data-zh]'))draft.lines[Number(el.dataset.zh)].zh=el.innerText.replace(/\r\n?/g,'\n');
    for(const el of root.querySelectorAll('[data-speaker-row]'))draft.lines[Number(el.dataset.speakerRow)].speaker_id=el.value;
    for(const el of root.querySelectorAll('[data-speaker-field]'))draft.speakers[el.dataset.speakerId][el.dataset.speakerField]=el.dataset.speakerField==='uncertain'?el.value==='true':el.value;
  }
  function changed(meaning=true){
    capture();dirty=true;
    localChanges=new Set(draft.lines.filter(row=>savedBasis.get(row.id)!==rowBasis(row)).map(row=>row.id));refreshReview();
    try{sessionStorage.setItem(cacheKey,JSON.stringify({revision:draft.revision,draft}));}catch{message('浏览器暂存不可用，请及时保存。',true);}
    message(meaning?'中文或说话人有修改。保存后只更新受影响的句子，翻译时仍参考全文。':'修改尚未保存；仅修改标题或核对状态无需重新翻译。');
  }
  function refreshReview(){
    const review=copyReviewState(draft,localChanges);
    for(const row of draft.lines){
      const el=root.querySelector(`[data-th-status="${row.id}"]`),status=copyLineStatus(row,localChanges.has(row.id));
      if(el){el.textContent=draft.source_diagnostic?'历史结果 · 源音未通过':thaiStatusLabel(row,status);el.classList.toggle('warning',Boolean(draft.source_diagnostic)||status!=='ready');}
      const button=root.querySelector(`[data-th-update="${row.id}"]`);if(button){button.textContent=awaitingAudit(row,status)?'核对本句泰文':status==='needs_repair'?'AI修正本句':'更新本句泰文';button.disabled=Boolean(draft.source_diagnostic)||status==='ready'||busy()||submitting;}
    }
    for(const name of ['meaning','stale','repair']){const el=root.querySelector(`[data-review-count="${name}"]`);if(el){el.textContent=review[name];el.parentElement.classList.toggle('copy-error',review[name]>0);}}
    const batch=root.querySelector('#copy-translate');if(batch){batch.textContent=`更新待译/待纠错句（${review.targets.length}）`;batch.disabled=busy()||submitting||!review.targets.length;}
    const classify=root.querySelector('#copy-classify');if(classify)classify.disabled=!draft.can_classify||review.targets.length>0||review.meaning>0||busy()||submitting;
    const productionButton=root.querySelector('#copy-production');if(productionButton)productionButton.disabled=review.targets.length>0||review.meaning>0||busy()||submitting;
    const notice=root.querySelector('#copy-review-notice');if(notice)notice.textContent=draft.source_diagnostic?'源音识别未通过，三列内容仅供历史对照。':review.targets.length?'待译和泰文纠错分别处理；中文含义确认不会把泰文标记为通过。':review.meaning?'中文含义仍需核对，确认后再进入分类。':'泰文已按当前理解稿生成并通过回译检查，仍可结合原片核对。';
  }
  async function save(redraw=true){
    capture();
    try{
      draft=await api(endpoint+query,'POST',{revision:draft.revision,draft:{title:draft.title,lines:draft.lines.map(s=>({id:s.id,zh:s.zh,speaker_id:s.speaker_id})),speakers:draft.speakers}});
      dirty=false;rememberBasis();sessionStorage.removeItem(cacheKey);
      if(redraw)draw();message('理解稿与说话人已保存。'+(draft.stale_lines?'泰文待更新。':''));return draft;
    }catch(error){message(error.message,true);throw error;}
  }
  function issueMarkup(row,index){
    const open=sourceIssues(row);
    return open.length?`<div class="copy-problems">${open.map(p=>`<div class="copy-problem"><span class="copy-problem-label">${esc(kinds[p.kind])}</span><p>${p.quote?`“${esc(p.quote)}”：`:''}${esc(p.reason)}</p>${p.suggestion?`<p>建议：${esc(p.suggestion)}</p>`:''}<div class="copy-problem-actions">${p.suggestion&&p.quote?`<button data-resolution="apply" data-row="${index}" data-issue="${p.id}">采用建议</button>${Math.max(p.quote.length,p.suggestion.length)<=160?`<button data-resolution="remember" data-row="${index}" data-issue="${p.id}">采用并记住此用词</button>`:''}`:''}<button data-resolution="acknowledge" data-row="${index}" data-issue="${p.id}">已核对，保留表述</button></div></div>`).join('')}</div>`:'';
  }
  function thaiIssueMarkup(row){
    const open=translationIssues(row);
    return open.length?`<div class="copy-problems" aria-label="泰文纠错提示">${open.map(p=>`<div class="copy-problem"><span class="copy-problem-label">泰文待纠错</span><p>${p.quote?`“${esc(p.quote)}”：`:''}${esc(p.reason)}</p><small>按已确认的中文理解稿核查并修正泰文，不改动中文。</small></div>`).join('')}</div>`:'';
  }
  function draw(){
    if(!alive())return;
    const y=window.scrollY;
    if(!draft){root.innerHTML=header()+'<p id="copy-message" role="status">正在读取文案…</p>';wireHeader();return;}
    if(!draft.lines.length){
      const policyOff=source.auto_copy_enabled===false||/禁止调用翻译服务|禁止调用 API/.test(draft.operation?.message||'');
      const reusable=source.reusable_copy;
      const reusePanel=reusable?`<section class="panel"><h2>同一原片已有整理结果</h2><p>镜仓找到同产品、同文件内容的 ${Number(reusable.segments)} 段文案与分类。打开已有结果核对后，可沿用现有框架编辑入口；不会覆盖本次提取记录。</p><button id="copy-reuse" type="button" class="primary">打开已有结果核对 →</button></section>`:'';
      root.innerHTML=header()+reusePanel+`<section class="panel"><h2>按说话轮次整理原文</h2><p>已有原文会保留。可以人工整理框架，或在翻译服务可用时自动整理三列文案。</p><div class="actions"><button id="copy-manual" ${reusable?'':'class="primary"'} ${!source.raw_rows?.length?'disabled':''}>人工整理框架</button>${policyOff?'':`<button id="copy-prepare" ${busy()?'disabled':''}>${draft.operation?.status==='failed'?'重试自动整理':'自动整理全文文案'}</button>`}</div></section><aside id="copy-reference-slot" hidden></aside><details class="panel" open><summary>原片转写 · ${source.raw_rows?.length||0} 行</summary><ol>${(source.raw_rows||[]).map(row=>`<li>${esc(row.text||'')} <small>${Number(row.start).toFixed(1)}–${Number(row.end).toFixed(1)} 秒</small></li>`).join('')}</ol><p class="muted">自动转写仅供参考，请结合原片听校；人工整理不会调用翻译服务。</p></details><p id="copy-message" role="status" aria-live="polite">${esc(policyOff?'自动翻译已关闭，请使用人工整理框架。':draft.operation?.message||'')}</p>`;
      wireHeader();reference.mount(root.querySelector('#copy-reference-slot'));
      if(reusable)root.querySelector('#copy-reuse').onclick=()=>navigate(back+'/extract/'+reusable.id);
      if(!policyOff)root.querySelector('#copy-prepare').onclick=()=>action('prepare');
      root.querySelector('#copy-manual').onclick=()=>{try{
        const route=back+'/new?manual='+id,key='framework-editor:'+route;
        if(!sessionStorage.getItem(key))sessionStorage.setItem(key,JSON.stringify({document:manualFrameworkDocument(product,id,source),dirty:true,job:null}));
        navigate(route);
      }catch(error){message(error.message,true);}};
      return;
    }
    const review=copyReviewState(draft,localChanges),labels=new Map((draft.classification?.lines||[]).map(x=>[x.id,x]));
    root.innerHTML=header()+operationNotice()+`<div class="copy-toolbar"><label class="copy-title-label">文案名称<input id="copy-title" maxlength="300" value="${esc(draft.title)}"></label><div class="copy-counts"><span>${draft.lines.length} 行全文</span><span>${Object.keys(draft.speakers).length} 位说话人</span><span>含义待核对 <strong data-review-count="meaning">${review.meaning}</strong> 处</span><span>待译 <strong data-review-count="stale">${review.stale}</strong> 句</span><span>泰文待核对/纠错 <strong data-review-count="repair">${review.repair}</strong> 句</span></div></div><details class="copy-speakers panel"><summary>说话人安排 · 点击查看与修改</summary><p class="muted">保留全部 ${Object.keys(draft.speakers).length} 位说话人，后续分别安排口播音色。这里的状态只表示台词有没有认对人，不是配音开关。核对方法：边看原片，在每行选择对应说话人；确认后把这里改为“已核对”，再保存。暂时拿不准可保持“待确认”，不会合并或删除该说话人。</p><div class="copy-speaker-grid">${Object.entries(draft.speakers).map(([sid,s])=>`<div class="copy-speaker-item"><label>说话人称呼<input data-speaker-id="${esc(sid)}" data-speaker-field="label" maxlength="80" value="${esc(s.label)}"></label><label>剧情身份<input data-speaker-id="${esc(sid)}" data-speaker-field="role" maxlength="80" value="${esc(s.role)}"></label><label>台词归属状态<select data-speaker-id="${esc(sid)}" data-speaker-field="uncertain"><option value="true" ${s.uncertain?'selected':''}>待确认 · 尚未核对是谁说的</option><option value="false" ${!s.uncertain?'selected':''}>已核对 · 对应说话人正确</option></select></label></div>`).join('')}</div></details>${draft.rules.length?`<details class="panel copy-memory"><summary>已记住 ${draft.rules.length} 条产品用词</summary>${draft.rules.map(r=>`<p>${esc(r.source)} → ${esc(r.replacement)}</p>`).join('')}<p class="muted">后续同产品文案整理会参考这些明确保存的改法。</p></details>`:''}<div class="notice">原文保留作对照。中文理解稿是泰文生成依据；红色词句附有原因和处理建议。<span id="copy-review-notice"></span>${draft.stage==='classified'?'内容分类已生成，可在每行下方查看。':''}</div>${exportMarkup}<div class="copy-reading"><aside id="copy-reference-slot" hidden></aside><div class="copy-table-scroll" role="region" aria-label="三列全文对照" tabindex="0"><table class="copy-table"><thead><tr><th scope="col">原文案 <small>源语言 · 留存原意</small></th><th scope="col">中文理解稿 <small>可直接修改红色词句</small></th><th scope="col">泰文口播稿 <small>依据当前理解稿生成</small></th></tr></thead><tbody>${draft.lines.map((s,i)=>`<tr data-copy-line="${s.id}"><td><div class="copy-row-meta"><strong>${String(i+1).padStart(2,'0')}</strong><button class="quiet" data-copy-seek="${s.start}" aria-label="回看第${i+1}行原片">${s.start.toFixed(1)}–${s.end.toFixed(1)} 秒 ↗</button></div><label class="copy-speaker-select">说话人<select aria-label="第${i+1}行说话人" data-speaker-row="${i}">${Object.entries(draft.speakers).map(([sid,speaker])=>`<option value="${esc(sid)}" ${sid===s.speaker_id?'selected':''}>${esc(speaker.label)}${speaker.uncertain?' · 需核对':''}</option>`).join('')}</select></label><div class="copy-original" lang="${esc(source.language)}">${esc(s.original)}</div>${labels.has(s.id)?`<div class="copy-classification"><strong>${esc(labels.get(s.id).role)}</strong><p>${esc(labels.get(s.id).material)}</p></div>`:''}</td><td><div class="copy-edit" data-zh="${i}" role="textbox" aria-label="第${i+1}行中文理解稿" aria-multiline="true" contenteditable="plaintext-only" spellcheck="false">${mark(s.zh,sourceIssues(s))}</div>${issueMarkup(s,i)}</td><td><span class="badge" data-th-status="${esc(s.id)}">${draft.source_diagnostic?'历史结果 · 源音未通过':thaiStatusLabel(s,copyLineStatus(s,localChanges.has(s.id)))}</span><div class="copy-thai" lang="th">${esc(s.th||'等待生成泰文')}</div>${thaiIssueMarkup(s)}<div class="copy-problem-actions"><button type="button" data-th-update="${esc(s.id)}">更新本句泰文</button></div>${s.back_zh?`<details class="copy-backtranslation" open><summary>查看回译检查</summary><p>${esc(s.back_zh)}</p><small>${draft.source_diagnostic?'历史回译记录，仅供对照，不能证明原片口播正确。':'AI 回译辅助核对，不代表人工核准。'}</small></details>`:''}</td></tr>`).join('')}</tbody></table></div></div><div class="copy-footer"><div><p id="copy-message" role="status" aria-live="polite">${esc(draft.source_diagnostic?'源音识别未通过；现有泰文是历史结果，仅供对照。':draft.operation?.message||'修改后请保存，再根据理解稿更新泰文。')}</p>${conflictDraft?'<button id="copy-local-draft">查看尚未合并的本页草稿</button>':''}</div><div class="actions"><button id="copy-save">保存理解稿</button><button id="copy-translate" class="primary">更新待译/待纠错句（${review.targets.length}）</button><button id="copy-classify" ${!draft.can_classify||review.targets.length||review.meaning?'disabled':''}>${draft.stage==='classified'?'重新生成分类':draft.operation?.mode==='classify'&&draft.operation?.status==='failed'?'重试内容分类':'文案整理完成，进入分类'}</button>${draft.stage==='classified'?'<button id="copy-production" class="primary">继续：分角色口播与分镜 →</button>':''}</div></div>`;
    if(draft.source_diagnostic)root.querySelector('.copy-toolbar')?.insertAdjacentHTML('beforebegin',sourceDiagnostic());
    wireHeader();const resume=root.querySelector('#copy-resume');if(resume)resume.onclick=()=>{const operation=draft.operation;action(operation.mode==='classify'?'classify':operation.mode==='repair_translation'?'repair_translation':'translate',null,operation.line_ids??operation.requested_line_ids??null);};const classificationLink=root.querySelector('#copy-show-classification');if(classificationLink)classificationLink.onclick=()=>root.querySelector('.copy-classification')?.scrollIntoView({behavior:'smooth',block:'center'});reference.mount(root.querySelector('#copy-reference-slot'));
    wireExport(ctx,endpoint,query,{getDraft:()=>draft,saveIfDirty:async()=>{if(dirty)await save(false);},message},exportSelection);
    root.querySelectorAll('[data-copy-seek]').forEach(el=>el.onclick=()=>reference.show(Number(el.dataset.copySeek)));
    root.querySelector('#copy-title').oninput=()=>changed(false);
    root.querySelectorAll('[data-zh]').forEach(el=>el.oninput=()=>changed());
    root.querySelectorAll('[data-speaker-row],[data-speaker-field]').forEach(el=>el.oninput=()=>changed(el.dataset.speakerField!=='uncertain'));
    root.querySelector('#copy-save').onclick=async()=>{try{await save();}catch{}};
    root.querySelector('#copy-translate').onclick=()=>action('translate');root.querySelector('#copy-classify').onclick=()=>action('classify');
    root.querySelectorAll('[data-th-update]').forEach(el=>el.onclick=()=>action('translate',el.dataset.thUpdate));
    root.querySelectorAll('[data-resolution]').forEach(el=>el.onclick=async()=>{
      el.disabled=true;const lineId=draft.lines[Number(el.dataset.row)].id;
      try{if(dirty)await save(false);draft=await api(endpoint+'/resolve'+query,'POST',{revision:draft.revision,line_id:lineId,issue_id:el.dataset.issue,action:el.dataset.resolution});draw();}
      catch(error){message(error.message,true);el.disabled=false;}
    });
    if(conflictDraft)root.querySelector('#copy-local-draft').onclick=()=>ctx.openDialog('尚未合并的本页理解稿',`<textarea class="copy-recovery" readonly aria-label="尚未保存的理解稿">${esc(conflictDraft.lines.map((s,i)=>`${i+1}. ${s.zh}`).join('\n\n'))}</textarea><p>此草稿尚未覆盖服务器新版。可复制需要的内容回到表格合并。</p>`);
    if(draft.stage==='classified')root.querySelector('#copy-production').onclick=async()=>{
      if(submitting)return;submitting=true;freeze();
      try{
        if(dirty)await save(false);
        const result=await api('/browser/intake/'+id+'/production'+query,'POST',{revision:draft.revision});
        navigate(directProductionPath(product.product_id,result.id));
      }catch(error){submitting=false;message(error.message,true);draw();}
    };
    refreshReview();if(busy()||submitting)freeze();if(dirty)message('已恢复本页尚未保存的修改。');
    window.scrollTo(0,y);
  }
  function freeze(){root.querySelectorAll('.copy-footer button,.copy-toolbar input,.copy-speakers input,.copy-speakers select,.copy-table select,.copy-problem-actions button').forEach(el=>el.disabled=true);root.querySelectorAll('[data-zh]').forEach(el=>el.contentEditable='false');}
  async function action(mode,lineId=null,resumeTargets=null){
    if(submitting||busy())return;
    submitting=true;freeze();
    try{
      if(dirty)await save(false);
      const body={revision:draft.revision,mode};
      if(['translate','repair_translation'].includes(mode)){
        if(lineId){
          const row=draft.lines.find(row=>row.id===lineId);
          if(!row)throw new Error('当前句已变化，请刷新后重试。');
          body.line_ids=[lineId];
          if(copyLineStatus(row)==='needs_repair')body.mode='repair_translation';
        }else{
          body.line_ids=copyReviewState(draft).targets.filter(id=>resumeTargets===null||resumeTargets.includes(id));
          if(!body.line_ids.length){submitting=false;draw();message(resumeTargets===null?'当前没有待译或待纠错句；中文含义仍需按提示核对。':'该次未完成的句子已处理，无需再次更新。');return;}
        }
      }
      draft=await api(endpoint+'/action'+query,'POST',body);rememberBasis();submitting=false;draw();poll();
    }catch(error){submitting=false;draw();message(error.message,true);}
  }
  async function poll(){
    clearTimeout(pollTimer);if(!alive())return;
    try{const next=await api(endpoint+query);if(!alive())return;const finished=!['queued','running'].includes(next.operation?.status);
      if(next.revision!==draft.revision||finished){const entered=next.stage==='classified'&&draft.stage!=='classified';draft=next;rememberBasis();draw();if(entered)root.querySelector('.copy-classification')?.scrollIntoView({behavior:'smooth',block:'center'});}else{draft.operation=next.operation;message(operationMessage(next.operation));const status=root.querySelector('#copy-operation-status');if(status)status.textContent=operationMessage(next.operation);}
      if(!finished)pollTimer=setTimeout(poll,2000);
    }catch(error){message(error.message+'，稍后自动重试。',true);pollTimer=setTimeout(poll,5000);}
  }
  draw();
  try{draft=await api(endpoint+query);if(!alive())return;rememberBasis();
    let cached;try{cached=JSON.parse(sessionStorage.getItem(cacheKey)||'null');}catch{}
    if(cached?.revision===draft.revision&&!busy()){draft=cached.draft;dirty=true;localChanges=new Set(draft.lines.filter(row=>savedBasis.get(row.id)!==rowBasis(row)).map(row=>row.id));}
    else if(cached)conflictDraft=cached.draft;
    if(!conflictDraft){try{const legacy=JSON.parse(sessionStorage.getItem('framework-extraction:'+id)||'null');if(legacy?.result?.segments)conflictDraft={lines:legacy.result.segments};}catch{}}
    draw();if(busy())poll();
  }catch(error){message(error.message,true);}
}
