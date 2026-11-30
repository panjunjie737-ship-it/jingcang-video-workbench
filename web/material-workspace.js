import {qualityPanel} from '/static/material-quality.js';
import {playRange} from '/static/range-player.js';
import {protectDraft} from './navigation-guard.js';
import {getWorkflowView,saveWorkflowView} from './workflow-context.js';
import {usagePanel} from './material-usage.js';
export async function renderMaterials(ctx,product,identifier){
  const {root,api,esc,navigate,isCurrent}=ctx,enc=encodeURIComponent;
  const base='/browser/production/'+enc(identifier)+'/materials',query='?product_id='+enc(product.product_id);
  const back='products/source/'+enc(product.product_id)+'/production/'+enc(identifier);
  let plan=await api(base+query),active=0,dirty=false,items=[],total=0,offset=0,search='',category='',request=0,busy=false;
  const view=getWorkflowView(product.product_id,identifier),stored=view.materials||{};
  active=Math.max(0,plan.slots.findIndex(s=>s.id===(view.segmentId||stored.slot)));
  category=stored.slot===plan.slots[active]?.id?stored.category||'':plan.slots[active]?.category||'';
  search=stored.search||'';offset=stored.slot===plan.slots[active]?.id?stored.offset||0:0;
  const remember=()=>saveWorkflowView(product.product_id,identifier,{segmentId:plan.slots[active]?.id,materials:{slot:plan.slots[active]?.id,category,search,offset,scroll:window.scrollY}});
  let quality=null,proposalNotes=[];
  let visual=null,fine=false,obj='',verb='',resultNote='',polling=false;
  const alive=()=>isCurrent()&&root.isConnected;
  const usage=usagePanel({root,api,esc,base,query,alive,getSlot:()=>plan.slots[active],pause,isBusy:()=>busy,onSaved:usageSaved});
  protectDraft(ctx,()=>{remember();return dirty||usage.isDirty();},'素材安排或用途记录尚未保存，确定离开？');
  const status={pending:'待审核',approved:'已通过素材审核',rejected:'已拒绝',missing:'文件或记录缺失'};
  const clock=v=>v==null?'无时码':`${Math.floor(v/60)}:${(v%60).toFixed(1).padStart(4,'0')}`;
  const categories=()=>plan.material?.categories||plan.proposal_config.categories.map(c=>c.name);
  const options=(chosen,all=false)=>(all?'<option value="">全部分类</option>':'<option value="">暂不指定分类</option>')+categories().map(c=>`<option ${chosen===c?'selected':''}>${esc(c)}</option>`).join('');
  function note(text,error=false){if(!alive())return;const el=root.querySelector('#material-message');el.textContent=text;el.classList.toggle('error-text',error);}
  function usageSaved(view){
    if(view?.coverage){const c=view.coverage,reason=`原片用途已核对 ${c.observed_slots}/${c.total_slots} 段；产品素材用途已核对 ${c.observed_assets}/${c.total_assets} 条。候选建议仍会逐段验证用途匹配。`;plan.picture_usage={...plan.picture_usage,reason};const message=root.querySelector('#material-usage-message p');if(message)message.textContent=reason;}
    note('用途证据已更新；可再次为缺料分镜建议候选。素材安排草稿保持。');
  }
  function mark(){dirty=true;quality?.invalidate();plan.slots[active].observation=null;root.querySelector('#save-materials').textContent='保存素材安排（未保存）';}
  function payload(){return {revision:plan.revision,framework_digest:plan.framework_digest,slots:plan.slots.map(({id,category,asset_ids,ranges})=>({id,category,asset_ids,ranges:ranges||{}}))};}
  async function save(){plan=await api(base+query,'PUT',payload());dirty=false;await usage.planSaved();}
  function pause(except){root.querySelectorAll('video').forEach(v=>{if(v!==except)v.pause();});}
  function draw(){
    if(!alive())return;
    root.innerHTML=`<nav class="product-breadcrumb"><button id="materials-back">← 返回框架母版</button><span>/ 分镜素材准备</span></nav>
      <div class="page-head"><div><div class="eyebrow">STORYBOARD MATERIALS</div><h1>${esc(product.name)} · 分镜素材准备</h1><p>${esc(plan.name)} · ${plan.slots.length} 段 · 素材安排 v${plan.revision}</p></div><span class="badge">${plan.audio_ready?'音轨已生成，待匹配时长':'可独立准备 · 等待真实口播时长'}</span></div>
      <div class="notice"><strong>先准备素材，口播生成后再对齐时长。</strong><p>这里的时码仅用于原片对照。候选入池不代表画面已审核或可以出片；还要核对产品、字幕残留、动作与文案是否相符。</p></div>
      ${plan.picture_usage?.reason?`<div class="notice" id="material-usage-message"><strong>镜头用途依据</strong><p>${esc(plan.picture_usage.reason)}</p></div>`:''}
      <section class="panel"><div class="panel-head"><h2>产品共用素材库</h2><span>${plan.material?esc(plan.material.name):'尚未关联'}</span></div>
      ${plan.material?`<p>同产品所有框架共用，不重复导入与切分。共有 ${Object.values(plan.material.counts).reduce((a,b)=>a+b,0)} 个镜头。${plan.summary.with_candidates}/${plan.summary.total} 段已有候选，${plan.summary.with_eligible} 段包含已审且文件可用的候选；${plan.summary.unique_assets} 个不同镜头。</p><div class="actions"><button id="materials-library">浏览产品全部素材</button></div><form id="materials-import" class="actions"><label>本机素材文件夹<input name="path" required maxlength="1000" placeholder="填入素材所在电脑的目录"></label><label class="check-label"><input type="checkbox" name="recursive" checked>包含子文件夹</label><button type="submit">扫描素材</button><button id="materials-process" type="button" disabled>切镜头并分类</button></form><p id="materials-scan" role="status"></p><div id="materials-jobs"></div>`:
      `<p>先选定本产品的素材库。确认归属后才会展示镜头，避免不同产品混入。</p><form id="materials-associate" class="actions"><label>素材产品<select name="product" required><option value="">正在读取…</option></select></label><button type="submit">确认属于本产品并关联</button></form>${product.name==='浴室清洁剂'?'<button id="materials-create">新建浴室清洁剂素材库并关联</button><p class="muted">初始画面分类：人物口播、浴室污渍、喷涂清洁剂、擦洗动作、清洁后效果、产品包装、其他画面；可在原素材库规则中调整。</p>':''}`}</section>
      <div class="actions material-toolbar"><button class="primary" id="save-materials">保存素材安排${dirty?'（未保存）':''}</button><button id="suggest-materials" ${!plan.material?'disabled':''}>为缺料分镜建议候选</button><button id="export-materials">保存并导出准备清单</button><button id="batch-materials">批量组合方案 →</button><button id="refresh-materials">刷新素材进度</button></div><p id="material-message" role="status" class="voice-feedback"></p>
      ${proposalNotes.length?`<div class="notice" id="material-proposal-details"><strong>本次建议说明</strong>${proposalNotes.map(text=>`<p>${esc(text)}</p>`).join('')}</div>`:''}
      <section id="material-usage-panel" class="panel"></section><section id="material-quality" class="panel"></section><div class="material-layout"><section class="panel material-slots"><h2>分镜段落</h2><p class="muted">${esc(plan.grouping_method)}</p><div id="slot-list"></div></section><section class="material-detail"><div id="slot-detail" class="panel"></div><section class="panel"><h2>查找同产品镜头</h2><div id="visual-search"></div><form id="candidate-filter" class="actions"><label>分类<select name="category">${options(category,true)}</select></label><label>搜索<input name="search" value="${esc(search)}" placeholder="来源文件、标签"></label><button>查找</button></form><p id="candidate-count"></p><div id="candidate-list" class="material-grid"></div><div class="actions"><button id="candidate-prev">上一页</button><button id="candidate-next">下一页</button></div></section></section><aside class="panel material-player"><h2>镜头与原片对照</h2><video id="candidate-player" controls playsinline preload="none" hidden></video><p id="candidate-caption">鼠标停留静音播放；点击预览固定查看，核对后加入当前分镜。</p>${plan.reference?`<details open><summary>原片参考（仅对照）</summary><video id="material-reference" controls playsinline preload="metadata" src="/api/browser/intake/${enc(plan.reference.intake_id)}/media${query}"></video><button id="reference-seek">播放当前段原片</button></details>`:'<p>没有原片对照文件。</p>'}</aside></div>`;
    root.querySelector('#materials-back').onclick=()=>{if(!ctx.setBeforeNavigate&&(dirty||usage.isDirty())&&!confirm('素材安排或用途记录尚未保存，确定离开？'))return;navigate(back+'/master');};
    root.querySelector('#save-materials').onclick=()=>action(async()=>{await save();draw();note('素材安排已保存，刷新后可继续。');});
    root.querySelector('#export-materials').onclick=()=>action(async()=>{await save();draw();const a=document.createElement('a');a.href='/api'+base+'/export'+query;a.download='material-plan.json';a.click();note('已导出当前准备清单；不包含新配音或成片。');});
    root.querySelector('#suggest-materials').onclick=()=>action(async()=>{
      try{
      if(dirty)await save();
      const suggestion=await api(base+'/proposal'+query);
      if(suggestion.revision!==plan.revision)throw new Error('安排已更新，请刷新');
      const proposed=new Map(suggestion.slots.map(s=>[s.id,s.asset_ids]));
      let addedSlots=0,addedCandidates=0;const addedAssets=new Set();
      plan.slots.forEach(slot=>{
        if(slot.asset_ids.length)return;
        const ids=[...new Set(proposed.get(slot.id)||[])];
        if(!ids.length)return;
        slot.asset_ids=ids;slot.observation=null;addedSlots++;addedCandidates+=ids.length;ids.forEach(id=>addedAssets.add(id));
      });
      plan.picture_usage=suggestion.picture_usage||plan.picture_usage;
      proposalNotes=proposalDetails(suggestion);
      if(addedCandidates){dirty=true;quality?.invalidate();root.querySelector('#save-materials').textContent='保存素材安排（未保存）';await save();}
      draw();
      note(addedCandidates?`已为 ${addedSlots} 段新增 ${addedCandidates} 个候选（${addedAssets.size} 个不同镜头）；已有候选保持。请预览核对。`:'未新增候选；已有候选保持不变。');
      }catch(error){draw();throw error;}
    });
    root.querySelector('#batch-materials').onclick=()=>action(async()=>{if(dirty)await save();navigate(back+'/batches');});
    root.querySelector('#refresh-materials').onclick=()=>action(async()=>{if(dirty)await save();plan=await api(base+query);draw();note('素材与审核状态已刷新。');});
    root.querySelector('#candidate-filter').onsubmit=e=>{e.preventDefault();const f=new FormData(e.currentTarget);fine=false;category=String(f.get('category'));search=String(f.get('search'));offset=0;loadCandidates();};
    root.querySelector('#candidate-prev').onclick=()=>{offset=Math.max(0,offset-12);loadCandidates();};
    root.querySelector('#candidate-next').onclick=()=>{offset+=12;loadCandidates();};
    root.querySelectorAll('video').forEach(v=>v.onplay=()=>pause(v));
    const ref=root.querySelector('#material-reference');if(ref){root.querySelector('#reference-seek').onclick=()=>{const row=plan.slots[active];ref.currentTime=Number(row.reference_start)||0;ref.play().catch(()=>note('请点击原片播放按钮。'));};ref.ontimeupdate=()=>{const end=plan.slots[active].reference_end;if(end!=null&&ref.currentTime>=end&&!ref.paused)ref.pause();};}
    wireSetup();drawSlot();loadCandidates();loadVisual();usage.mount();
    quality?.stop();quality=qualityPanel({root,api,esc,base,query,alive,plan,getSlot:()=>plan.slots[active],save:async()=>{if(dirty){await save();draw();}},dirty:()=>dirty,note});
  }
  async function action(fn){if(busy||usage.busy)return;busy=true;const controls=[...root.querySelectorAll('button,input,select')].map(el=>[el,el.disabled]);controls.forEach(([el])=>el.disabled=true);try{await fn();}catch(e){note(e.message,true);}finally{busy=false;controls.forEach(([el,disabled])=>{if(el.isConnected)el.disabled=disabled;});usage.mount();}}
  function drawSlot(){
    const slot=plan.slots[active];remember();
    root.querySelector('#slot-list').innerHTML=plan.slots.map((s,i)=>`<button class="material-slot ${i===active?'selected':''}" data-slot="${i}" aria-pressed="${i===active}"><strong>${s.id} · ${esc(s.speaker)}</strong><span>${esc(s.category||'分类待定')} · ${s.asset_ids.length?`${s.asset_ids.length} 个候选`:'缺料'}</span><small>${esc(s.zh)}</small></button>`).join('');
    root.querySelectorAll('[data-slot]').forEach(b=>b.onclick=()=>{pause();active=Number(b.dataset.slot);category=plan.slots[active].category;root.querySelector('#candidate-filter select').value=category;offset=0;drawSlot();setFacets();loadCandidates();});
    root.querySelector('#slot-detail').innerHTML=`<div class="panel-head"><h2>${slot.id} · ${esc(slot.role)}</h2><span>${clock(slot.reference_start)}–${clock(slot.reference_end)}（原片）</span></div><p><strong>中文：</strong>${esc(slot.zh)}</p><p lang="th"><strong>泰文：</strong>${esc(slot.th)}</p><p><strong>所需画面：</strong>${esc(slot.requirement)}</p>${slot.observation?`<div class="notice"><strong>代表帧核对发现的问题</strong><p>${esc(slot.observation.note)}</p><small>仅检查候选代表画面；不是完整逐帧审核。更换候选后需重新核对。</small></div>`:''}<label>候选画面分类<select id="slot-category">${options(slot.category)}</select></label><h3>已选候选 · ${slot.asset_ids.length}</h3><div id="selected-candidates">${slot.asset_ids.length?slot.asset_ids.map(id=>{const a=slot.candidates.find(c=>c.id===id)||items.find(c=>c.id===id);return `<div class="material-pick"><span>${esc(a?.category||'已选镜头')} · ${esc(status[a?.status]||'待刷新状态')} · 原片 ${a?.actual_duration?.toFixed(2)||'—'} 秒</span><button data-play="${esc(id)}" ${a?.available===false?'disabled':''}>预览</button><button data-remove="${esc(id)}">移除</button>${a?.available!==false?rangeFields(slot,a,id):''}<div class="quality-entry" data-quality-asset="${esc(id)}"></div></div>`;}).join(''):'<p class="muted">当前段缺少候选。可从下面的镜头加入，也可使用“为缺料分镜建议候选”。</p>'}</div>`;
    root.querySelector('#slot-category').onchange=e=>{slot.category=e.target.value;category=slot.category;root.querySelector('#candidate-filter select').value=category;offset=0;mark();drawSlot();loadCandidates();};
    root.querySelectorAll('[data-remove]').forEach(b=>b.onclick=()=>{slot.asset_ids=slot.asset_ids.filter(id=>id!==b.dataset.remove);delete slot.ranges[b.dataset.remove];mark();drawSlot();drawCandidates();});
    const suggestion=slot.category_suggestion;
    if(suggestion&&suggestion!==slot.category&&categories().includes(suggestion)){
      const button=document.createElement('button');button.type='button';button.id='use-slot-category-suggestion';button.textContent='使用分类建议：'+suggestion;button.disabled=slot.asset_ids.length>0;button.title=slot.asset_ids.length?'本段已有候选，请先核对候选再调整分类':'只更新本段分类草稿，保存后生效';
      root.querySelector('#slot-category').parentElement.append(button);
      button.onclick=()=>{if(slot.asset_ids.length)return;slot.category=suggestion;category=suggestion;root.querySelector('#candidate-filter select').value=category;offset=0;mark();drawSlot();loadCandidates();};
    }
    const usageButton=document.createElement('button');usageButton.type='button';usageButton.id='review-slot-usage';usageButton.textContent='核对本段画面用途';usageButton.onclick=()=>usage.selectSlot(slot.id,true);root.querySelector('#slot-detail').append(usageButton);
    wireRanges();wirePreview();quality?.drawDetails();usage.selectSlot(slot.id);
  }
  function rangeFields(slot,a,id){
    const r=slot.ranges?.[id]||{start:0,end:a.actual_duration,note:''};
    return `<fieldset class="material-range" data-range="${esc(id)}"><legend>使用区间 · 镜头内秒数</legend><div class="actions"><label>开始<input data-bound="start" type="number" min="0" max="${a.actual_duration}" step="0.01" value="${r.start}"></label><label>结束<input data-bound="end" type="number" min="0.1" max="${a.actual_duration}" step="0.01" value="${r.end}"></label><button type="button" data-reset-range="${esc(id)}">恢复整段</button></div><label>区间说明<input data-bound="note" maxlength="400" value="${esc(r.note||'')}" placeholder="例如：保留冲洗后的结果；品牌仍待核对"></label><small>${a.range_valid===false?esc(a.range_error):`选用 ${(r.end-r.start).toFixed(2)} 秒；预览按此区间播放，尚未与口播对齐。`}</small></fieldset>`;
  }
  function wireRanges(){
    root.querySelectorAll('[data-range]').forEach(group=>{group.onchange=e=>{const slot=plan.slots[active],id=group.dataset.range,a=slot.candidates.find(a=>a.id===id)||items.find(a=>a.id===id),start=Number(group.querySelector('[data-bound=start]').value),end=Number(group.querySelector('[data-bound=end]').value);
      if(!Number.isFinite(start)||!Number.isFinite(end)||start<0||end-start<.1||end>a.actual_duration+.001){note('使用区间需在镜头时长内，且至少保留0.1秒。',true);drawSlot();return;}
      slot.ranges??={};slot.ranges[id]={start,end,note:group.querySelector('[data-bound=note]').value,asset_sha256:a.sha256};mark();drawSlot();};});
    root.querySelectorAll('[data-reset-range]').forEach(button=>button.onclick=()=>{delete plan.slots[active].ranges[button.dataset.resetRange];mark();drawSlot();});
  }
  function wirePreview(){root.querySelectorAll('[data-play]').forEach(b=>b.onclick=()=>{const id=b.dataset.play,v=root.querySelector('#candidate-player'),slot=plan.slots[active],range=slot.ranges?.[id]||{};pause(v);
    playRange(v,'/api/media/'+enc(id),range,()=>note('选定区间预览结束。'),message=>note(message,true));root.querySelector('#candidate-caption').textContent='当前镜头 '+id.slice(0,10)+(range.end!=null?` · ${range.start.toFixed(2)}–${range.end.toFixed(2)}秒`:' · 整段预览')+'；请核对产品、字幕与动作。';});}

  function drawCandidates(){if(!alive())return;const ids=plan.slots[active].asset_ids;
    root.querySelector('#candidate-count').textContent=plan.material?`${fine?'对象／动作检索 · ':''}${total} 个结果 · 第 ${total?Math.floor(offset/12)+1:0} 页；拒绝或质量异常镜头不可加入。`:'关联素材库后即可筛选镜头。';
    root.querySelector('#candidate-list').innerHTML=items.map(a=>`<article class="material-card"><button class="poster" data-hover-src="/api/media/${esc(a.id)}" data-play="${esc(a.id)}" aria-label="预览${esc(a.category)}"><img src="${esc(a.thumbnail_url)}" alt="${esc(a.category)}镜头缩略图" loading="lazy"></button><strong>${esc(a.category)}</strong><small>${esc(a.source_name)} · ${a.actual_duration.toFixed(1)} 秒</small><span>${esc(status[a.status])}${fine&&a.support?` · ${a.indexed_frames}帧中至少${a.support}帧支持所选条件`:''}${a.quality!=='ok'?' · 质量异常':''}</span><div class="actions"><button data-play="${esc(a.id)}">预览</button><button data-add="${esc(a.id)}" ${ids.includes(a.id)||a.status==='rejected'||a.quality!=='ok'?'disabled':''}>${ids.includes(a.id)?'已加入':'加入本段'}</button></div></article>`).join('')||`<p class="muted">${esc(fine?resultNote:'尚无对应镜头；导入素材切割后刷新，或查看其他分类。')}</p>`;
    root.querySelector('#candidate-prev').disabled=offset===0;root.querySelector('#candidate-next').disabled=offset+12>=total;
    root.querySelectorAll('[data-add]').forEach(b=>b.onclick=()=>{if(ids.length>=100){note('每段最多100个候选');return;}ids.push(b.dataset.add);plan.slots[active].candidates.push(items.find(a=>a.id===b.dataset.add));mark();drawSlot();drawCandidates();});
    root.querySelectorAll('#candidate-list .material-card').forEach((card,index)=>{const button=document.createElement('button');button.type='button';button.textContent='核对素材用途';button.onclick=()=>usage.selectAsset(items[index].id);card.querySelector('.actions').append(button);});wirePreview();
  }
  async function loadCandidates(){remember();const token=++request;if(!plan.material){items=[];total=0;drawCandidates();return;}try{const result=await api(fine?base+'/search'+query+'&'+new URLSearchParams({slot_id:plan.slots[active].id,object:obj,action:verb,offset,limit:12}):'/assets?'+new URLSearchParams({product_id:plan.material.id,status:'all',category,q:search,offset,limit:12}));if(!alive()||token!==request)return;items=result.items;total=result.total;resultNote=result.message||'';drawCandidates();}catch(e){note(e.message,true);}}
  function setFacets(){const d=visual?.defaults?.[plan.slots[active].id]||{};obj=d.object||'';verb=d.action||'';drawVisual();}
  function drawVisual(){
    const el=root.querySelector('#visual-search');if(!el||!plan.material)return;
    const option=(values,value)=>'<option value="">不限</option>'+Object.entries(values||{}).map(([k,v])=>`<option value="${esc(k)}" ${k===value?'selected':''}>${esc(v)}</option>`).join('');
    el.innerHTML=`<div class="notice"><strong>按画面对象与动作细找</strong><p id="visual-state" role="status">${esc(visual?.message||'正在读取本地索引状态…')}</p><p class="muted">复用本机镜头向量，不调用付费接口。默认条件根据本段文字建议，可调整；代表帧检索仍需预览核对，不会自动替换已选镜头。</p><button id="visual-build" ${!visual||visual.status==='running'?'disabled':''}>${visual?.status==='ready'?'更新':'建立'}本地对象与动作索引</button><form id="visual-filter" class="actions"><label>画面对象<select name="object">${option(visual?.objects,obj)}</select></label><label>画面动作<select name="action">${option(visual?.actions,verb)}</select></label><button ${visual?.status!=='ready'?'disabled':''}>按对象与动作检索</button></form></div>`;
    el.querySelector('#visual-build').onclick=async()=>{try{visual=await api(base+'/visual'+query,'POST');drawVisual();pollVisual();}catch(e){note(e.message,true);}};
    el.querySelector('#visual-filter').onsubmit=e=>{e.preventDefault();const f=new FormData(e.currentTarget);obj=String(f.get('object'));verb=String(f.get('action'));fine=true;offset=0;loadCandidates();};
  }
  async function loadVisual(){if(!plan.material)return;try{visual=await api(base+'/visual'+query);if(!alive())return;if(!fine)setFacets();else drawVisual();if(visual.status==='running')pollVisual();}catch(e){note(e.message,true);}}
  async function pollVisual(){if(polling)return;polling=true;try{while(alive()&&visual?.status==='running'){await new Promise(r=>setTimeout(r,2500));if(!alive())break;visual=await api(base+'/visual'+query);if(alive())drawVisual();}}catch(e){note(e.message,true);}finally{polling=false;}}
  async function wireSetup(){
    if(plan.material){root.querySelector('#materials-library').onclick=()=>{remember();navigate('products/source/'+enc(product.product_id)+'/materials?production='+enc(identifier)+'&slot='+enc(plan.slots[active].id));};let scanned=null;const form=root.querySelector('#materials-import'),button=root.querySelector('#materials-process');form.oninput=()=>{scanned=null;button.disabled=true;};
      form.onsubmit=async e=>{e.preventDefault();try{const input={path:String(new FormData(form).get('path')),recursive:form.elements.recursive.checked},result=await api('/scan','POST',input);scanned=input;button.disabled=!result.count;root.querySelector('#materials-scan').textContent=`找到 ${result.count} 条视频，${(result.bytes/1024**2).toFixed(1)} MB。请选择去字幕素材目录；这里只扫描，不修改原片。`;}catch(e){note(e.message,true);}};
      button.onclick=async()=>{if(!scanned)return;button.disabled=true;try{await api('/jobs','POST',{...scanned,product_id:plan.material.id});scanned=null;note('已进入原有本地分镜队列。完成后刷新即可选镜头；新分类仍待核对。');loadJobs();}catch(e){note(e.message,true);button.disabled=false;}};
      loadJobs();return;
    }
    try{const locals=await api('/products');if(!alive())return;const form=root.querySelector('#materials-associate');form.elements.product.innerHTML='<option value="">请选择并核对归属</option>'+locals.map(p=>`<option value="${esc(p.id)}">${esc(p.name)}</option>`).join('');
      async function associate(local){if(!local)throw new Error('请选择素材产品');await api('/integrations/product-material','POST',{source_product_id:product.product_id,material_product_id:local.id,mapping_confirmed:true,expected_material_revision:local.revision||1,evidence:'用户在产品分镜素材准备页明确确认本产品素材归属'});plan=await api(base+query);draw();note('已关联，可扫描原素材并切镜头。');}
      form.onsubmit=e=>{e.preventDefault();action(()=>associate(locals.find(p=>p.id===form.elements.product.value)));};
      const create=root.querySelector('#materials-create');if(create)create.onclick=()=>action(async()=>{const created=await api('/products','POST',{name:product.name,config:plan.proposal_config});await associate({id:created.id,revision:1});});
    }catch(e){note(e.message,true);}
  }
  async function loadJobs(){try{const jobs=(await api('/jobs')).filter(j=>j.product_id===plan.material.id).slice(0,3);if(!alive())return;root.querySelector('#materials-jobs').innerHTML=jobs.map(j=>`<p>${esc(j.stage)} · ${j.done}/${j.total} · ${esc(j.message||j.status)}</p>`).join('');}catch(e){note(e.message,true);}}
  draw();
  requestAnimationFrame(()=>{if(alive())window.scrollTo(0,stored.scroll||0);});
}

function proposalDetails(suggestion){
  const notes=(suggestion.warnings||[]).filter(Boolean).map(text=>'提示：'+String(text));
  const excluded=suggestion.excluded||[];
  if(excluded.length){
    const reasons=new Map();
    excluded.forEach(item=>{const reason=item.reason||'未满足候选条件';reasons.set(reason,(reasons.get(reason)||0)+1);});
    const summary=[...reasons].slice(0,5).map(([reason,count])=>`${reason}（${count} 条）`).join('；');
    notes.push(`已排除 ${excluded.length} 条分镜候选：${summary}${reasons.size>5?`；另有 ${reasons.size-5} 类原因`:''}。`);
  }
  return notes;
}
