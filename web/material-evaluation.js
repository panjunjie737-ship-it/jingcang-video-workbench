import {openSourceContext} from './material-context.js';
import {visualSummary,visualEvidence} from './material-visual.js';
import {casebookSummary,casebookIsStale} from './material-cases.js';
import {beginRound,roundView,roundSummary} from './material-review-round.js';
// Product-scoped assisted review. Sample decisions never approve production assets.
export async function mountEvaluation(ctx,host,material,expanded=false,initialData=null){
  const {api,esc}=ctx,endpoint='/products/'+encodeURIComponent(material.id)+'/evaluation';
  let data=initialData,page=0,busy=false,category='',status='',priority=false;const selection=new Set();let operationMessage='';
  let round=null,previousFilters=null;
  const alive=()=>host.isConnected&&ctx.isCurrent();
  try{data=data||await api(endpoint);}catch(error){if(alive())host.textContent='抽样审核读取失败：'+error.message;return;}
  if(!alive()||data.status==='not_started')return;
  const categories=material.categories||material.config.categories.map(c=>c.name);
  const effective=s=>s.human?.category||s.category;
  const risks=s=>[...(!data.visual?.report?.stale?(data.visual?.report?.samples?.[s.id]?.risks||[]):[]),...(s.end-s.start<1.5&&s.human?.decision!=='usable'?['不足 1.5 秒，检查动作是否完整']:s.quality!=='ok'&&!(s.quality==='duration_exception'&&s.human?.decision==='usable')?['切分质量异常']:[]),...(!categories.includes(effective(s))?['分类缺失或已停用']:[]),...(s.human?.decision==='uncertain'?['人工标记待核查']:[]),...(data.calibration&&!data.calibration.stale&&data.calibration.examples?.some(x=>x.category===effective(s)&&x.reason==='product_mismatch')?['同类有包装外观不符反例']:[])];
  const riskText=s=>s.human?.decision==='usable'?'已人工通过 · '+(risks(s).length?'视觉提示仅供参考，展开依据查看':'保留原判断'):risks(s).length?'重点看：'+risks(s).slice(0,2).join('；')+(risks(s).length>2?'；另有 '+(risks(s).length-2)+' 项，展开依据查看':''):'常规抽查 · 尚非 AI 审核通过';
  const options=(value)=>'<option value="">待抽查</option>'+[['usable','通过'],['unusable','不通过'],['uncertain','待核查']].map(([v,l])=>`<option value="${v}" ${value===v?'selected':''}>${l}</option>`).join('');
  const countText=()=>`AI 已初步分类 ${data.samples.filter(s=>s.category).length} 条 · 人工已记录 ${data.reviewed} / ${data.samples.length} · 自动审核尚未启用`;
  function filtered(){return round?roundView(round,data).items:data.samples.filter(s=>(status==='trash'?s.deleted:!s.deleted)&&(!category||effective(s)===category)&&(!status||status==='trash'||(status==='unreviewed'?!s.human:s.human?.decision===status))&&(!priority||risks(s).length));}
  function draw(){
    if(!alive())return;
    const list=filtered(),pages=Math.ceil(list.length/100);page=Math.min(page,Math.max(0,pages-1));
    const items=list.slice(page*100,page*100+100),selectable=items.filter(s=>!s.admitted);
    host.innerHTML=`<section class="panel evaluation-workspace"><div class="panel-head"><h2>按分类抽样审核</h2><small>每页 100 条</small></div><p data-review-count>${countText()}</p><p class="muted">先分类，再抽查。鼠标停留静音预览；下拉选择后自动保存，不刷新页面。错分时才展开“纠正分类”。</p>
      <details class="evaluation-diagnostics"><summary>本批说明与处理情况</summary><p>抽样记录与正式素材分别保存；这里的通过不会直接发布，也不代表全库通过。</p><p>原片 ${esc(data.metrics.unique_sources)} 条 · 成功 ${esc(data.metrics.successful_sources)} 条 · 切分 ${esc(data.metrics.clips)} 段 · 时长异常 ${esc(data.metrics.duration_exceptions)} 段。</p><p>${data.limitations.map(esc).join('；')}</p><p>AI 分类建议已展示，人工操作属于辅助审核，不能作为独立盲测准确率。</p></details>
      <div class="evaluation-filters"><label>分类文件夹<select data-folder><option value="">全部分类</option>${categories.map(c=>`<option value="${esc(c)}" ${c===category?'selected':''}>${esc(c)}（${data.samples.filter(s=>effective(s)===c).length}）</option>`).join('')}</select></label><label>审核状态<select data-review-filter>${[['','全部'],['unreviewed','未抽查'],['usable','通过'],['unusable','不通过'],['uncertain','待核查'],['trash','回收站']].map(([v,l])=>`<option value="${v}" ${v===status?'selected':''}>${l}</option>`).join('')}</select></label><label class="check-label"><input type="checkbox" data-priority ${priority?'checked':''}>只看重点片段</label><small>筛选 ${list.length} 条</small></div>
      <section class="evaluation-operations"><div class="actions"><label class="check-label"><input type="checkbox" data-select-page ${selectable.length&&selectable.every(s=>selection.has(s.id))?'checked':''}>选择本页</label><button data-select-filter>选择全部筛选结果</button><button data-clear-selection>取消选择</button><strong data-selection-count>已选 ${selection.size} 条</strong></div><div class="actions"><button data-batch-action="approve">批量审核通过</button><button data-batch-action="delete">批量删除（可恢复）</button><button data-batch-action="restore">恢复选中</button><button data-calibrate>根据我的记录校准</button><button data-admit class="primary">已通过样本正式入库</button><button data-formal>查看正式素材</button></div><p role="status" data-operation-message>${esc(operationMessage)}</p><small>批量通过保留各自分类；删除仅移入回收站，不删原片。已入库项不重复勾选，请在正式库操作。</small></section>
      <details class="evaluation-calibration" ${data.calibration?'open':''}><summary>自动审核校准 ${data.calibration?(data.calibration.stale?'· 记录有变化，请更新':'· 已更新'):'· 尚未生成'}</summary>${data.calibration?`<p>已保存判断 ${data.calibration.reviewed} 条：通过 ${data.calibration.passed}，不通过 ${data.calibration.rejected}；未记录 ${data.calibration.unreviewed}。已接受短片 ${data.calibration.accepted_short} 条。</p><p>自动放行：${data.calibration.auto_approval?'已启用':'尚未达到条件'}。${esc(data.calibration.limitation)}</p><ul>${data.calibration.rules.map(r=>`<li>${esc(r)}</li>`).join('')}</ul><details><summary>各分类验证依据与纠正建议</summary>${data.calibration.classes.map(c=>`<p>${esc(c.category)}：已审核 ${c.reviewed} · 独立验证 ${c.validation_count} · ${esc(c.blocker)}</p>`).join('')}${data.calibration.examples.filter(x=>x.proposed_category).map(x=>`<p>${esc(x.note)} → 建议「${esc(x.proposed_category)}」，尚未改写原判断。</p>`).join('')}</details>`:'<p>从你已保存的判断、备注和分类修正生成校准报告；不把浏览次数当审核。</p>'}</details>
      ${casebookSummary(data.calibration,esc)}
      <section class="evaluation-visual panel" data-visual-panel>${visualSummary(data,esc)}</section>
      <div class="asset-grid evaluation-grid">${items.map(s=>`<article class="asset-card" data-sample="${esc(s.id)}"><label class="asset-check"><input type="checkbox" data-select-sample="${esc(s.id)}" ${s.admitted?'disabled':''} aria-label="选择 ${esc(s.id)}" ${selection.has(s.id)?'checked':''}></label><button class="poster" data-hover-src="${esc(s.video_url)}" data-evaluation-preview="${esc(s.id)}" aria-label="预览 ${esc(effective(s))}"><img src="${esc(s.thumbnail_url)}" alt="镜头代表帧" loading="lazy"><span class="duration">${(s.end-s.start).toFixed(2)}s</span></button><div class="asset-body"><h3 data-category-title title="${esc(effective(s))}">${esc(effective(s)||'未分类')}</h3><small class="evaluation-source" title="${esc(s.source_group)}">${esc(s.source_group)} · ${s.start.toFixed(2)}–${s.end.toFixed(2)}秒</small><p class="evaluation-risk ${risks(s).length?'error-text':'muted'}" data-risk>${esc(riskText(s))}</p><div data-visual-evidence>${visualEvidence(data,s,esc)}</div><div><button class="quiet" data-source-context-open>查看原片前后</button><small class="error-text" data-context-error></small></div><label>镜头审核<select data-decision ${s.deleted||s.admitted?'disabled':''} aria-label="审核 ${esc(s.id)}">${options(s.human?.decision)}</select></label><small role="status">${s.admitted?'已入正式库 · 原审核依据保留':s.deleted?'已移入回收站':s.human?'已保存 · 可修改':'选择后自动保存'}</small><details><summary>纠正分类 / 备注</summary><form data-correction><label>分类<select name="category" required><option value="">请选择</option>${categories.map(c=>`<option value="${esc(c)}" ${effective(s)===c?'selected':''}>${esc(c)}</option>`).join('')}</select></label><label>原因<textarea name="note" maxlength="1000">${esc(s.human?.note||'')}</textarea></label><button type="submit" ${s.deleted||s.admitted?'disabled':''}>保存修正</button></form></details></div></article>`).join('')}</div>${items.length?'':'<p>此筛选下没有镜头，可切换分类或审核状态。</p>'}
      <div class="pagination"><span>第 ${list.length?page+1:0} / ${pages} 页 · 每页100条</span><div class="actions"><button data-evaluation-prev ${page?'':'disabled'}>上一页</button><button data-evaluation-next ${page+1<pages?'':'disabled'}>下一页</button></div></div></section>`;
    bindVisual();
    const filters=host.querySelector('.evaluation-filters');
    filters.insertAdjacentHTML('afterend','<section data-review-round>'+roundSummary(round,data,esc)+'</section>');
    if(round)filters.querySelectorAll('select,input').forEach(el=>el.disabled=true);
    bindRound();
    host.querySelector('[data-case-round-start]')?.addEventListener('click',()=>{
      if(busy)return;
      const next=beginRound(data);if(!next)return;
      if(!round)previousFilters={category,status,priority,page};
      round=next;page=0;selection.clear();draw();
      host.querySelector('[data-review-round]')?.scrollIntoView({block:'center'});
    });
    host.querySelectorAll('[data-case-focus]').forEach(button=>button.onclick=()=>{
      const s=data.samples.find(x=>x.id===button.dataset.caseFocus);if(!s)return;
      if(round&&!round.ids.includes(s.id)){round=null;previousFilters=null;selection.clear();}
      category='';status=s.deleted?'trash':s.human?.decision||'unreviewed';priority=false;
      page=Math.floor(filtered().findIndex(x=>x.id===s.id)/100);draw();
      const card=[...host.querySelectorAll('[data-sample]')].find(x=>x.dataset.sample===s.id);
      card?.scrollIntoView({block:'center'});card?.querySelector('[data-evaluation-preview]')?.focus({preventScroll:true});
    });
    const syncSelection=()=>{host.querySelector('[data-selection-count]').textContent='已选 '+selection.size+' 条';host.querySelectorAll('[data-select-sample]').forEach(c=>c.checked=selection.has(c.dataset.selectSample));host.querySelector('[data-select-page]').checked=selectable.length>0&&selectable.every(s=>selection.has(s.id));};
    host.querySelector('[data-select-page]').onchange=e=>{selectable.forEach(s=>e.target.checked?selection.add(s.id):selection.delete(s.id));syncSelection();};
    host.querySelector('[data-select-filter]').onclick=()=>{list.filter(s=>!s.admitted).forEach(s=>selection.add(s.id));syncSelection();};
    host.querySelector('[data-clear-selection]').onclick=()=>{selection.clear();syncSelection();};
    host.querySelectorAll('[data-select-sample]').forEach(c=>c.onchange=()=>{c.checked?selection.add(c.dataset.selectSample):selection.delete(c.dataset.selectSample);syncSelection();});
    host.querySelectorAll('[data-batch-action]').forEach(b=>b.onclick=()=>operate(b.dataset.batchAction));
    host.querySelector('[data-calibrate]').onclick=()=>operate('calibrate');
    host.querySelector('[data-admit]').onclick=()=>operate('admit');
    host.querySelector('[data-formal]').onclick=()=>ctx.openMaterialProduct?.('library',material.id,ctx.route||null,'formal');
    host.querySelector('[data-folder]').onchange=e=>{category=e.target.value;page=0;draw();};
    host.querySelector('[data-review-filter]').onchange=e=>{status=e.target.value;page=0;draw();};
    host.querySelector('[data-priority]').onchange=e=>{priority=e.target.checked;page=0;draw();};
    host.querySelector('[data-evaluation-prev]').onclick=()=>{page--;draw();host.scrollIntoView({block:'start'});};
    host.querySelector('[data-evaluation-next]').onclick=()=>{page++;draw();host.scrollIntoView({block:'start'});};
    host.querySelectorAll('[data-sample]').forEach(card=>{
      const s=data.samples.find(s=>s.id===card.dataset.sample);
      card.querySelector('[data-evaluation-preview]').onclick=()=>ctx.openDialog('镜头预览',`<video class="evaluation-preview-video" controls autoplay preload="metadata" src="${esc(s.video_url)}"></video><p>播放不会提交审核。</p>`);
      card.querySelector('[data-source-context-open]').onclick=e=>openSourceContext(ctx,endpoint,data.run_id,s,e.currentTarget);
      card.querySelector('[data-decision]').onchange=()=>save(card,false);
      card.querySelector('form').onsubmit=e=>{e.preventDefault();save(card,true);};
    });
  }
  function bindRound(){
    const panel=host.querySelector('[data-review-round]');if(!panel)return;
    panel.querySelector('[data-round-exit]')?.addEventListener('click',()=>{
      if(busy)return;
      round=null;selection.clear();
      if(previousFilters)({category,status,priority,page}=previousFilters);
      previousFilters=null;draw();host.querySelector('.evaluation-filters')?.scrollIntoView({block:'center'});
    });
    panel.querySelector('[data-round-next]')?.addEventListener('click',()=>{
      if(busy)return;
      const id=roundView(round,data).nextId;if(!id)return;
      const card=[...host.querySelectorAll('[data-sample]')].find(el=>el.dataset.sample===id);
      card?.scrollIntoView({block:'center'});card?.querySelector('[data-decision]')?.focus({preventScroll:true});
    });
    panel.querySelector('[data-round-calibrate]')?.addEventListener('click',()=>operate('calibrate'));
  }
  function updateRound(){
    const panel=host.querySelector('[data-review-round]');if(!panel)return;
    panel.innerHTML=roundSummary(round,data,esc);bindRound();
  }
  let visualPolling=false;
  function bindVisual(){
    host.querySelector('[data-visual-start]').onclick=async()=>{
      if(busy)return;
      busy=true;const button=host.querySelector('[data-visual-start]');button.disabled=true;
      try{data.visual=await api(endpoint+'/visual','POST',{run_id:data.run_id,revision:data.revision,sample_ids:[]});updateVisual();watchVisual();}
      catch(error){host.querySelector('[data-visual-panel] [role=status]').textContent='未完成：'+error.message;button.disabled=false;}
      finally{busy=false;}
    };
    host.querySelector('[data-visual-refresh]').onclick=async()=>{
      if(busy)return;
      try{data.visual=await api(endpoint+'/visual');updateVisual();watchVisual();}
      catch(error){host.querySelector('[data-visual-panel] [role=status]').textContent='读取失败：'+error.message;}
    };
  }
  function updateVisual(){
    if(!alive())return;
    if(data.calibration?.casebook&&casebookIsStale(data.calibration,data.visual?.report)){
      data.calibration.stale=true;
      const cases=host.querySelector('[data-casebook]');if(cases)cases.outerHTML=casebookSummary(data.calibration,esc);
    }
    const panel=host.querySelector('[data-visual-panel]'),open=panel.querySelector('details')?.open;
    panel.innerHTML=visualSummary(data,esc);if(open&&panel.querySelector('details'))panel.querySelector('details').open=true;
    host.querySelectorAll('[data-sample]').forEach(card=>{
      const s=data.samples.find(x=>x.id===card.dataset.sample),evidence=card.querySelector('[data-visual-evidence]');
      const expanded=evidence.querySelector('details')?.open;evidence.innerHTML=visualEvidence(data,s,esc);
      if(expanded&&evidence.querySelector('details'))evidence.querySelector('details').open=true;
      const risk=card.querySelector('[data-risk]');risk.textContent=riskText(s);
    });bindVisual();
  }
  async function watchVisual(){
    if(visualPolling||data.visual?.status!=='running')return;
    visualPolling=true;
    try{while(alive()&&data.visual?.status==='running'){
      await new Promise(resolve=>setTimeout(resolve,5000));if(!alive())break;if(busy)continue;
      const latest=await api(endpoint+'/visual');if(!alive())break;
      data.visual=latest;
      // Only update progress while running; leave cards, notes and hover playback intact.
      if(latest.status==='running')host.querySelector('[data-visual-panel] [role=status]').textContent=latest.message+' '+(latest.done||0)+' / '+latest.total;
      else updateVisual();
    }}catch(error){if(alive())host.querySelector('[data-visual-panel] [role=status]').textContent='核验状态读取失败，可点击刷新。';}
    finally{visualPolling=false;}
  }
  async function operate(action){
    if(busy)return;
    const ids=action==='admit'?data.samples.filter(s=>s.human?.decision==='usable'&&!s.deleted&&!s.admitted).map(s=>s.id):[...selection];
    const box=host.querySelector('[data-operation-message]');
    if(action!=='calibrate'&&!ids.length){box.textContent=action==='admit'?'没有尚未入库的已通过样本。':'请先勾选镜头。';return;}
    if(['approve','delete','restore'].includes(action)&&!confirm(`对选中的 ${ids.length} 条${{approve:'执行审核通过（保留分类和备注）',delete:'移入回收站（不删除原片，可恢复）',restore:'从回收站恢复'}[action]}？`))return;
    busy=true;const controls=[...host.querySelectorAll('select,button,input')].map(el=>[el,el.disabled]);controls.forEach(([el])=>el.disabled=true);
    box.textContent=action==='admit'?'正在校验视频并入库，请稍候…':'正在处理…';
    try{
      const result=await api(endpoint+'/'+(['admit','calibrate'].includes(action)?action:'batch'),'POST',{run_id:data.run_id,revision:data.revision,sample_ids:ids,...(['approve','delete','restore'].includes(action)?{action}:{})});
      operationMessage=action==='admit'?`已入库 ${result.admitted} 条，已有 ${result.existing} 条。可从“查看正式素材”或框架选材继续。`:action==='calibrate'?'校准报告已更新；未满足验证条件的分类不会自动放行。':`已处理 ${ids.length} 条。`;
      data=await api(endpoint);selection.clear();await ctx.refreshProducts?.();if(alive())draw();
    }catch(error){operationMessage='未完成：'+error.message;if(alive())box.textContent=operationMessage;}
    finally{busy=false;controls.forEach(([el,d])=>{if(el.isConnected)el.disabled=d;});}
  }
  async function save(card,correction){
    const select=card.querySelector('[data-decision]'),message=card.querySelector('[role=status]');
    const s=data.samples.find(s=>s.id===card.dataset.sample),old=s.human?.decision||'';
    if(busy){select.value=old;return;}
    if(!select.value){select.value=old;message.textContent='请选择通过、不通过或待核查。';return;}
    const form=card.querySelector('form');
    const chosen=correction?form.elements.category.value:effective(s);
    if(!categories.includes(chosen)){select.value=old;message.textContent='分类缺失或已停用，请展开纠正分类后保存。';return;}
    busy=true;const controls=[...host.querySelectorAll('select,button,input')].map(el=>[el,el.disabled]);controls.forEach(([el])=>el.disabled=true);message.textContent='正在保存…';
    try{
      data=await api(endpoint+'/review','POST',{run_id:data.run_id,sample_id:s.id,revision:data.revision,decision:select.value,category:chosen,note:correction?form.elements.note.value:s.human?.note||''});
      if(!alive())return;
      const saved=data.samples.find(x=>x.id===s.id);
      select.value=saved.human.decision;form.elements.category.value=saved.human.category;form.elements.note.value=saved.human.note||'';
      card.querySelector('[data-category-title]').textContent=saved.human.category;
      card.querySelector('[data-category-title]').title=saved.human.category;
      const risk=card.querySelector('[data-risk]');risk.textContent=riskText(saved);risk.classList.toggle('error-text',risks(saved).length>0);
      host.querySelector('[data-review-count]').textContent=countText();
      host.querySelectorAll('[data-folder] option').forEach(o=>{if(o.value)o.textContent=o.value+'（'+data.samples.filter(s=>effective(s)===o.value).length+'）';});
      updateVisual();
      updateRound();
      if(data.calibration?.stale)host.querySelector('.evaluation-calibration summary').textContent='自动审核校准 · 记录有变化，请更新';
      message.textContent='已保存'+(correction?' · 分类已修正':'')+'；可继续下一条。';
    }catch(error){select.value=old;message.textContent='未保存：'+error.message;}
    finally{busy=false;controls.forEach(([el,disabled])=>{if(el.isConnected)el.disabled=disabled;});}
  }
  draw();watchVisual();
}
