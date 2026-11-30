// A separate dialog preserves the library's in-memory, cross-page selections.
const dialog = document.querySelector('#framework-dialog');
const escapeHTML = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const reasons = {
  mapping_required:'产品关联尚未明确确认', source_stale:'来源已过期或时间不可信', demo_not_production:'演示数据不能作为真实来源',
  framework_review_required:'框架内容待审核', historical_framework:'这是历史框架', requirements_missing:'缺少分镜要求',
  requirements_confirmation_required:'分镜要求待确认', reference_verification_required:'参考时码未经核准',
  visual_requirements_incomplete:'画面或动作完整性要求不完整', material_revision_changed:'镜仓产品规则已更新，需重新核对',
  selection_superseded:'此引用已被后续明确选择替代'
};
let session = 0;
async function request(path, body) {
  const response = await fetch('/api'+path, body === undefined ? {} : {method:'POST', headers:{'Content-Type':'application/json','X-Workbench':'1'}, body:JSON.stringify(body)});
  const value = await response.json();
  if(!response.ok) throw new Error(value.detail || '框架请求失败');
  return value;
}
const meta = entries => `<dl class="framework-meta">${entries.map(([k,v])=>`<dt>${escapeHTML(k)}</dt><dd>${escapeHTML(v)}</dd>`).join('')}</dl>`;
function blockers(items) {
  return items.length ? `<div class="notice"><strong>处理仍受阻</strong><ul>${items.map(item=>`<li>${escapeHTML(reasons[item] || item)}</li>`).join('')}</ul></div>` : '<div class="notice success">本次预检通过。这里只保存版本引用，不启动处理。</div>';
}
function detail(framework) {
  return meta([['框架',framework.name],['框架 ID',framework.framework_id],['固定内容版本',framework.revision],['来源产品 IDs',framework.product_ids.join('、')],
    ['声明版本',framework.declared_version],['来源时间',framework.source_updated_at || '未知'],['来源时效',framework.stale?'已过期':'读取时未过期'],
    ['内容审核',framework.review_status==='approved'?'已审核':'待审核'],['版本状态',framework.is_current?'源当前版本':'源历史版本'],['数据来源',framework.is_demo?'演示':'已保存的源缓存']])+
    `<details><summary>查看 ${framework.requirements.length} 条分镜要求与参考时码</summary>${framework.requirements.map(item=>`<article class="job"><h3>${escapeHTML(item.role || '未填写角色')}</h3><p>${escapeHTML(item.script_zh || item.script_original)}</p>${meta([
      ['要求 ID',item.requirement_id],['画面',item.material_description || '未填写'],['完整性',item.completeness || '未确认'],
      ['要求审核',item.confirmed?'已确认':'待确认'],['参考来源',item.reference.source_id || '未知'],
      ['参考秒数',`${item.reference.start ?? '?'}–${item.reference.end ?? '?'} / 时长 ${item.reference.duration ?? '?'}`],['参考状态',item.reference.status]
    ])}</article>`).join('')}</details>`;
}
async function openFrameworks() {
  const productId = document.querySelector('#product-select')?.value;
  const generation = ++session;
  dialog.innerHTML='<div class="dialog-head"><h2 id="framework-title">产品与框架关联</h2><button type="button" data-framework-close aria-label="关闭框架关联">关闭</button></div><div id="framework-content" role="status">正在读取已保存的引用…</div>';
  dialog.querySelector('[data-framework-close]').onclick=()=>dialog.close();
  dialog.showModal();
  const alive=()=>session===generation && dialog.open;
  try {
    const products=await request('/products');
    if(!alive())return;
    const product=products.find(item=>item.id===productId);
    if(!product)throw new Error('请先选择一个镜仓产品');
    const root=dialog.querySelector('#framework-content');
    root.innerHTML=`<div class="framework-stack"><div class="notice">逐一核对源产品 ID 与镜仓产品。名称相同不会自动关联；保存不等于审核通过，也不会开始分镜、审核或发布。</div>
      <section class="panel"><h3>${escapeHTML(product.name)}</h3>${meta([['镜仓产品 ID',product.id],['规则版本',product.revision]])}
      <form id="framework-search"><label>源产品 ID<input name="source" required maxlength="160" pattern="[A-Za-z0-9_-]+" placeholder="填写框架模块中的真实产品 ID，不能填写名称或行号"></label><button type="submit">查询框架目录</button></form></section>
      <div id="framework-error" class="error-text framework-error" role="alert"></div><section id="framework-catalog" class="panel" hidden></section><section id="framework-preview" class="panel" hidden></section>
      <section class="panel"><div class="panel-head"><h3>已保存的关联与版本历史</h3><button type="button" id="framework-saved-refresh">重新读取</button></div><div id="framework-saved"></div><div id="framework-saved-detail"></div></section></div>`;
    const q=selector=>root.querySelector(selector);
    const error=message=>{if(alive())q('#framework-error').textContent=message;};
    let catalogEpoch=0, previewEpoch=0, mapping=null, candidate=null, savedOffset=0, saving=false;
    const input=q('[name=source]');
    const invalidate=()=>{catalogEpoch++;previewEpoch++;candidate=null;mapping=null;q('#framework-catalog').hidden=true;q('#framework-preview').hidden=true;error('');};
    input.oninput=invalidate;
    async function loadSaved(offset=0) {
      const container=q('#framework-saved');
      container.textContent='正在读取已保存记录…';
      try {
        const value=await request('/integrations/framework-links?'+new URLSearchParams({material_product_id:product.id,offset,limit:20}));
        if(!alive())return;
        savedOffset=offset;
        container.innerHTML=value.items.length?value.items.map(item=>`<article class="job"><h3>${escapeHTML(item.is_selected?'当前选择':'历史保留')} · 第 ${item.selection_version} 次选择</h3>${meta([['源产品 ID',item.source_product_id],['框架 ID',item.framework_id],['固定版本',item.framework_revision],['确认人 / 时间',`${item.confirmed_by} / ${item.confirmed_at}`],['确认依据',item.evidence]])}<button type="button" data-saved-id="${escapeHTML(item.id)}">查看保存快照与复核</button></article>`).join(''):'<p class="muted">此产品尚无已保存的关联。</p>';
        container.innerHTML+=`<div class="pagination"><small>共 ${value.total} 条 · 每页 20 条</small><div class="actions"><button type="button" data-history-page="${offset-20}" ${offset===0?'disabled':''}>上一页</button><button type="button" data-history-page="${offset+20}" ${offset+20>=value.total?'disabled':''}>下一页</button></div></div>`;
        container.querySelectorAll('[data-history-page]').forEach(button=>button.onclick=()=>loadSaved(Number(button.dataset.historyPage)));
        container.querySelectorAll('[data-saved-id]').forEach(button=>button.onclick=()=>showSaved(button.dataset.savedId));
      } catch(err) {if(alive())container.textContent='读取失败：'+err.message;}
    }
    let savedEpoch=0;
    async function showSaved(id) {
      const sequence=++savedEpoch;
      const target=q('#framework-saved-detail');target.textContent='正在读取快照…';
      try {
        const saved=await request('/integrations/framework-links/'+encodeURIComponent(id));
        if(!alive()||sequence!==savedEpoch)return;
        target.innerHTML=`<h3>已保存快照 · ${saved.is_selected?'当前选择':'历史保留'}</h3><div class="notice">这是保存记录，尚未检查源服务最新状态。${saved.material_changed?'镜仓规则已变化，需重新核对。':''}</div>${detail(saved.framework)}<h3>保存时的阻断项</h3>${blockers(saved.blockers_at_save)}<button type="button" id="framework-recheck">按固定版本重新预检</button><div id="framework-check-result" role="status"></div>`;
        target.querySelector('#framework-recheck').onclick=async event=>{
          const button=event.currentTarget;button.disabled=true;
          const output=target.querySelector('#framework-check-result');output.textContent='正在核对源固定版本…';
          try {
            const result=await request('/integrations/framework-links/'+encodeURIComponent(id)+'/check',{});
            if(alive()&&sequence===savedEpoch)output.innerHTML=blockers(result.blockers);
          } catch(err){if(alive()&&sequence===savedEpoch)output.textContent='复核失败，原引用仍保留：'+err.message;}
          finally{button.disabled=false;}
        };
        target.scrollIntoView({block:'start'});
      } catch(err){if(alive()&&sequence===savedEpoch)target.textContent='读取失败：'+err.message;}
    }
    async function loadCatalog(offset=0) {
      const source=input.value.trim();
      const sequence=++catalogEpoch;previewEpoch++;candidate=null;
      q('#framework-preview').hidden=true;
      const box=q('#framework-catalog');box.hidden=false;box.textContent='正在查询源框架目录…';error('');
      try {
        const [catalog,association]=await Promise.all([
          request('/integrations/frameworks?'+new URLSearchParams({source_product_id:source,offset,limit:20})),
          request('/integrations/framework-mapping?'+new URLSearchParams({source_product_id:source}))
        ]);
        if(!alive()||sequence!==catalogEpoch)return;
        mapping=association.mapping;
        const conflict=mapping&&mapping.material_product_id!==product.id;
        box.innerHTML=`<h3>源产品 ${escapeHTML(source)}</h3>${meta([['来源时间',catalog.source_updated_at || '未知'],['时效',catalog.stale?'已过期':'读取时未过期'],['来源',catalog.is_demo?'演示缓存':'源模块已保存缓存']])}${conflict?'<div class="notice">该源产品已关联其他镜仓产品，禁止覆盖。</div>':''}`+
          (catalog.items.length?catalog.items.map((item,index)=>`<article class="job"><h3>${escapeHTML(item.name)}</h3>${meta([['框架 ID',item.framework_id],['固定版本',item.revision],['审核',item.review_status==='approved'?'已审核':'待审核'],['要求数量',item.requirement_count]])}<button type="button" data-framework-item="${index}" ${conflict?'disabled':''}>查看详情与预检</button></article>`).join(''):'<p>此源产品没有可读取的框架。不能按同名产品替代。</p>')+
          `<div class="pagination"><small>共 ${catalog.total} 套</small><div class="actions"><button type="button" data-catalog-page="${offset-20}" ${offset===0?'disabled':''}>上一页</button><button type="button" data-catalog-page="${offset+20}" ${offset+20>=catalog.total?'disabled':''}>下一页</button></div></div>`;
        box.querySelectorAll('[data-catalog-page]').forEach(button=>button.onclick=()=>loadCatalog(Number(button.dataset.catalogPage)));
        box.querySelectorAll('[data-framework-item]').forEach(button=>button.onclick=()=>selectFramework(source,catalog.items[Number(button.dataset.frameworkItem)],sequence));
      } catch(err){if(alive()&&sequence===catalogEpoch){box.textContent='目录不可用，没有保存或启动处理。';error(err.message);}}
    }
    async function selectFramework(source,item,catalogSequence) {
      const sequence=++previewEpoch;candidate=null;
      const box=q('#framework-preview');box.hidden=false;box.textContent='正在读取固定版本并预检…';error('');
      try {
        const body={material_product_id:product.id,source_product_id:source,framework_id:item.framework_id,expected_revision:item.revision,mapping_confirmed:!!mapping};
        const value=await request('/integrations/frameworks/preview',body);
        if(!alive()||sequence!==previewEpoch||catalogSequence!==catalogEpoch)return;
        candidate={body,version:mapping?.selection_version||0,request:null};
        const unavailable=value.framework.stale||value.framework.is_demo;
        box.innerHTML=`<h3>框架详情与关联确认</h3>${detail(value.framework)}${blockers(value.blockers)}${unavailable?'<div class="notice">请先在框架模块核对并更新真实来源。当前来源无法保存。</div>':''}<form id="framework-save-form"><label>确认依据<textarea name="evidence" required maxlength="1000" placeholder="例如：经核对的产品记录、来源及归属依据"></textarea></label><label class="check-label"><input type="checkbox" name="confirmed" required>我确认源产品 ${escapeHTML(source)} 对应镜仓产品 ${escapeHTML(product.name)}（${escapeHTML(product.id)}），并固定到以上框架版本。</label><p class="muted">未审核、历史框架及未校准时码可以留存引用，处理门禁仍然保留。保存新的选择会保留此前版本记录。</p><button type="submit" class="primary" ${unavailable?'disabled':''}>保存明确关联与版本引用</button></form>`;
        box.scrollIntoView({block:'start'});
        box.querySelector('#framework-save-form').onsubmit=async event=>{
          event.preventDefault();if(saving||unavailable||!candidate)return;
          const form=event.currentTarget;
          if(!form.reportValidity())return;
          const chosen=candidate;
          const body={...chosen.body,mapping_confirmed:true,expected_selection_version:chosen.version,expected_material_revision:product.revision,evidence:new FormData(form).get('evidence').trim()};
          const signature=JSON.stringify(body);
          if(chosen.request?.signature!==signature)chosen.request={signature,id:crypto.randomUUID()};
          body.request_id=chosen.request.id;
          saving=true;form.querySelector('button').disabled=true;error('');
          try {
            const saved=await request('/integrations/framework-links',body);
            if(!alive())return;
            if(sequence===previewEpoch&&catalogSequence===catalogEpoch){candidate=null;box.innerHTML=`<div class="notice success">关联与版本已保存。处理没有启动。</div>${meta([['引用 ID',saved.id],['选择版本',saved.selection_version]])}${blockers(saved.blockers_at_save)}`;}
            await loadSaved();
          }catch(err){error(err.message);}
          finally{saving=false;form.querySelector('button').disabled=false;}
        };
      }catch(err){if(alive()&&sequence===previewEpoch){box.textContent='详情或版本校验失败，请重新查询目录。';error(err.message);}}
    }
    q('#framework-search').onsubmit=event=>{event.preventDefault();loadCatalog();};
    q('#framework-saved-refresh').onclick=()=>loadSaved(savedOffset);
    await loadSaved();
  }catch(err){if(alive())dialog.querySelector('#framework-content').textContent=err.message;}
}
dialog.addEventListener('close',()=>{session++;});
function attachEntry() {
  const nav=document.querySelector('.sidebar nav');
  if(!nav || !nav.querySelector('[data-nav="review"]') || nav.querySelector('[data-framework-entry]'))return;
  const button=document.createElement('button');button.type='button';button.dataset.frameworkEntry='';button.textContent='产品与框架关联';
  button.onclick=openFrameworks;nav.append(button);
}
new MutationObserver(attachEntry).observe(document.querySelector('#app'),{childList:true,subtree:true});
attachEntry();
