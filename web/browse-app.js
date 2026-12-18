import {workflowNavigation,getWorkflowContext,rememberWorkflowContext,clearWorkflowContext,workflowDestination,activeWorkflowStep} from './workflow-context.js';
import {installHoverPreview} from './hover-preview.js';
import {providerHealthSummary} from './provider-health.js';
import {deviceBindingForm,deviceBindingPayload} from './device-binding.js';
installHoverPreview(document);
let materialReturn=null;
const materialViews=new Map();
const $ = selector => document.querySelector(selector);
const esc = value => String(value ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
const paths = {library:'<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/>',import:'<path d="M12 16V3m-5 5 5-5 5 5M4 15v5h16v-5"/>',tasks:'<rect x="4" y="3" width="16" height="18" rx="2"/><path d="m8 8 1 1 2-2m-3 7 1 1 2-2m3-5h3m-3 6h3"/>',review:'<path d="M12 3 3 7v6c0 5 9 8 9 8s9-3 9-8V7zM8 12l3 3 5-6"/>',publish:'<path d="M4 7h16v14H4zM8 3h8v4m-4 5v5m-3-2 3 3 3-3"/>',settings:'<path d="M4 7h16M4 17h16"/><circle cx="9" cy="7" r="3"/><circle cx="15" cy="17" r="3"/>',plus:'<path d="M12 5v14M5 12h14"/>',play:'<path d="m9 5 10 7-10 7z"/>',close:'<path d="m6 6 12 12M18 6 6 18"/>',arrow:'<path d="M4 12h16m-6-6 6 6-6 6"/>'};
const icon = name => `<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths[name] || paths.library}</svg>`;
Object.assign(paths,{copy:'<path d="M6 3h12v18H6zM9 7h6M9 11h6M9 15h4"/>',voice:'<rect x="9" y="3" width="6" height="12" rx="3"/><path d="M5 10v2a7 7 0 0 0 14 0v-2M12 19v3m-4 0h8"/>',film:'<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7 4v16M17 4v16M3 9h4m-4 6h4m10-6h4m-4 6h4"/>',music:'<path d="M9 18V5l11-2v13M9 8l11-2"/><ellipse cx="6" cy="18" rx="3" ry="2"/><ellipse cx="17" cy="16" rx="3" ry="2"/>',captions:'<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M6 10h5m2 0h5M6 14h7m2 0h3"/>'});
const labels = {pending:'待审核',approved:'已通过',rejected:'已拒绝',published:'已发布',queued:'排队中',running:'处理中',completed:'已完成',partial:'部分完成',failed:'失败',interrupted:'已中断',cancelled:'已取消',admin:'管理员',reviewer:'审核员',viewer:'只读成员'};
const badge = value => `<span class="badge ${esc(value)}">${esc(labels[value] || value)}</span>`;
const date = value => value ? new Date(value).toLocaleString('zh-CN',{hour12:false}) : '—';
const state = {user:null,products:[],productId:localStorage.getItem('materialProduct') || '',page:'library',status:'pending',category:'',q:'',offset:0,items:[],selected:new Map(),selectionProductId:null,batchCategory:'',reviewBusy:false};
const PAGE_SIZE = 100;
let toastTimer;
function toast(message) { $('#toast').textContent=message; $('#toast').hidden=false; clearTimeout(toastTimer); toastTimer=setTimeout(()=>$('#toast').hidden=true,6000); }
async function api(path, method='GET', body) {
  const response=await fetch('/api'+path,{method,headers:method==='GET'?{}:{'Content-Type':'application/json','X-Workbench':'1'},body:body===undefined?undefined:JSON.stringify(body)});
  let value; try {value=await response.json();} catch {throw new Error('服务器响应异常，请查看运行日志');}
  if(!response.ok) { const detail=typeof value.detail==='string'?value.detail:JSON.stringify(value.detail); const error=new Error(detail || '请求失败');error.status=response.status;throw error; }
  return value;
}
function currentProduct(){return state.products.find(item=>item.id===state.productId);}
function isAdmin(){return state.user?.role==='admin';}
function canReview(){return ['admin','reviewer'].includes(state.user?.role);}
function empty(title,text,action=''){return `<div class="empty"><div class="empty-icon">${icon('library')}</div><h2>${esc(title)}</h2><p>${esc(text)}</p>${action}</div>`;}
function head(eyebrow,title,text,action=''){return `<div class="page-head"><div><div class="eyebrow">${eyebrow}</div><h1>${title}</h1><p>${text}</p></div><div class="actions">${action}</div></div>`;}
function openDialog(title,html){ const dialog=$('#dialog'); dialog.innerHTML=`<div class="dialog-head"><h2>${esc(title)}</h2><button class="quiet" data-action="close" aria-label="关闭">${icon('close')}</button></div>${html}`; dialog.showModal(); }
$('#dialog').addEventListener('close',()=>{for(const video of $('#dialog').querySelectorAll('video')) video.pause(); $('#dialog').innerHTML='';});
async function runForm(form,action){form.addEventListener('submit',async event=>{event.preventDefault(); const button=form.querySelector('[type=submit]'); button.disabled=true; try{await action(new FormData(form));}catch(error){const errorBox=form.querySelector('.error-text'); if(errorBox)errorBox.textContent=error.message;else toast(error.message);}finally{if(button.isConnected)button.disabled=false;}});}

async function authenticate(){
  const bootstrap=await api('/bootstrap');
  if(bootstrap.device_binding_required){
    const users=await api('/device-binding/users');
    $('#app').innerHTML=`<div class="auth"><section class="auth-story"><div class="brand"><span class="brand-mark">${icon('library')}</span>镜仓<small>MATERIAL WORKSPACE</small></div><div><div class="eyebrow">ONE-TIME DEVICE BINDING</div><h1>绑定一次，<br>以后直接进入。</h1><p>这台电脑的框架、审核动作和飞书回流都会记录到绑定员工名下。</p><div class="auth-process"><span>选择本人身份</span><span>绑定此浏览器</span><span>后续免密码</span></div></div><small>局域网设备绑定 · 员工归属可追踪</small></section><section class="auth-panel"><div class="auth-inner"><h2>首次绑定员工身份</h2><p>请选择本人身份。绑定后无需输入密码，后续工作记录将按此身份归属。</p>${deviceBindingForm(users)}<div class="auth-foot">请勿代替其他员工绑定；员工停用后，这台电脑的绑定会自动失效。</div></div></section></div>`;
    const form=$('#device-binding-form');
    runForm(form,async data=>{await api('/device-binding','POST',deviceBindingPayload(data.get('user_id')));state.user=await api('/me');await loadShell();});
    return;
  }
  try{state.user=await api('/me'); await loadShell(); return;}catch{}
  $('#app').innerHTML=`<div class="auth"><section class="auth-story"><div class="brand"><span class="brand-mark">${icon('library')}</span>镜仓<small>MATERIAL WORKSPACE</small></div><div><div class="eyebrow">YOUR FOOTAGE, ORGANIZED.</div><h1>每一个镜头，<br>都有合适的位置。</h1><p>从原片到可用素材，让分镜、分类、审核和交付在同一个工作台内完成。</p><div class="auth-process"><span>原片导入</span><span>集中分析</span><span>人工校准</span><span>素材交付</span></div></div><small>集中处理 · 原片保护 · 团队共享</small></section><section class="auth-panel"><div class="auth-inner"><h2>${bootstrap.setup_required?'建立你的素材工作台':'欢迎回来'}</h2><p>${bootstrap.setup_required?'首次使用，请在服务器本机创建管理员账号。':'登录以查看素材、处理任务和审核进度。'}</p><form id="auth-form"><label>账号<input name="name" autocomplete="username" required maxlength="80" placeholder="例如：pan"></label><label>密码<input type="password" name="password" autocomplete="${bootstrap.setup_required?'new-password':'current-password'}" minlength="12" maxlength="128" required placeholder="至少12个字符"></label><div class="error-text" role="alert"></div><button type="submit" class="primary">${bootstrap.setup_required?'创建管理员并进入':'登录工作台'} ${icon('arrow')}</button></form><div class="auth-foot">账号访问 · 数据集中保存<br>没有默认密码，请妥善保管你的账号。</div></div></section></div>`;
  runForm($('#auth-form'),async form=>{const body=Object.fromEntries(form);if(bootstrap.setup_required)await api('/setup','POST',body);await api('/login','POST',body);state.user=await api('/me');await loadShell();});
}

async function loadShell(){
  state.products=await api('/products');
  if(!currentProduct())state.productId=state.products[0]?.id || '';
  state.page=location.hash.slice(1)||(canReview()?'products':'library');
  if(!canReview())state.page='library';
  $('#app').innerHTML=`<div class="layout"><aside class="sidebar"><a class="brand" href="#products"><span class="brand-mark">${icon('library')}</span><div>镜仓<small>视频制作工作台</small></div></a>${canReview()?`<div class="nav-primary"><div class="nav-label">制作流程</div><nav aria-label="制作流程">${workflowNavigation.map(([key,label,image])=>`<button ${key==='products'?'data-nav="products"':'data-workflow-nav="'+key+'"'}>${icon(image)}<span>${label}</span></button>`).join('')}</nav></div>`:''}<div class="nav-aux"><div class="nav-label">工作空间</div><nav aria-label="素材与管理"><button data-nav="library">${icon('library')}<span>素材中心</span></button>${canReview()?`<button data-nav="tasks">${icon('tasks')}<span>任务中心</span></button>`:''}${isAdmin()?`<button data-nav="settings">${icon('settings')}<span>设置</span></button>`:''}</nav></div><div class="sidebar-footer"><span class="local-dot"></span>本机工作空间</div></aside><div class="main-wrap"><header class="topbar"><div class="crumb" data-material-context><span>素材产品</span><select id="product-select" aria-label="选择素材产品">${state.products.map(product=>`<option value="${esc(product.id)}" ${product.id===state.productId?'selected':''}>${esc(product.name)}</option>`).join('')||'<option>尚未创建产品</option>'}</select>${isAdmin()?'<button class="quiet" data-action="new-product" aria-label="新建产品">'+icon('plus')+'</button>':''}</div><div class="workflow-context-bar" data-workflow-context hidden></div><div class="user-area"><span class="avatar">${esc(state.user.name.slice(0,1).toUpperCase())}</span><span>${esc(state.user.name)}</span><small>${esc(labels[state.user.role])}</small><button class="quiet" data-action="logout">退出</button></div></header><main id="main" class="content"></main></div></div>`;
  $('#product-select').onchange=async event=>{state.productId=event.target.value;localStorage.setItem('materialProduct',state.productId);state.offset=0;state.category='';state.selected.clear();await render();};
  if(state.user.local_no_auth){
    $('[data-action="logout"]')?.remove();
    $('.user-area small').textContent=state.user.device_bound?'已绑定此电脑':'本机免登录';
  }
  await render();
}

let pageGeneration=0;
let beforeNavigate=null;
function setBeforeNavigate(check){
  beforeNavigate=check;
  return ()=>{if(beforeNavigate===check)beforeNavigate=null;};
}
function allowNavigation(page){return !beforeNavigate||beforeNavigate(page)!==false;}
function syncWorkflowChrome(){
  const active=activeWorkflowStep(state.page),context=getWorkflowContext();
  document.querySelectorAll('.sidebar [data-nav]').forEach(button=>{
    const key=button.dataset.nav;
    const selected=key==='products'?active==='products':key==='library'?['library','review','import','publish'].includes(state.page):key===state.page;
    button.classList.toggle('active',selected);
    if(selected)button.setAttribute('aria-current','page');else button.removeAttribute('aria-current');
  });
  document.querySelectorAll('[data-workflow-nav]').forEach(button=>{
    const selected=button.dataset.workflowNav===active;button.classList.toggle('active',selected);
    if(selected)button.setAttribute('aria-current','page');else button.removeAttribute('aria-current');
  });
  const bar=$('[data-workflow-context]'),material=$('[data-material-context]');
  if(!bar)return;
  const browsing=Boolean(active);bar.hidden=!browsing;if(material)material.hidden=browsing;
  if(browsing)bar.innerHTML=`<button class="quiet context-select" data-context-nav="products" aria-label="切换产品"><small>产品</small><strong>${esc(context?.productName||'选择产品')}</strong><span aria-hidden="true">⌄</span></button><span class="context-divider">/</span><button class="quiet context-select" data-context-nav="${context?'products/source/'+encodeURIComponent(context.productId):'products'}" aria-label="切换框架"><small>框架</small><strong>${esc(context?.frameworkName||'选择框架')}</strong><span aria-hidden="true">⌄</span></button>`;
}
window.addEventListener('workbench-context-change',syncWorkflowChrome);
async function renderWorkflowChoice(generation){
  const key=state.page.split('/')[1],item=workflowNavigation.find(([step])=>step===key&&step!=='products');
  if(!item){navigate('products');return;}
  const context=getWorkflowContext();
  $('#main').innerHTML=head('制作流程',item[1],'先选择本次要处理的产品框架。')+empty(context?'选择一个框架继续':'先选择产品','各步骤会沿用同一套文案、音轨和素材安排。',`<button class="primary" data-nav="${context?'products/source/'+encodeURIComponent(context.productId):'products'}">${context?'打开产品框架库':'选择产品'}</button>`);
  if(!context)return;
  try{
    const result=await api('/browser/production?product_id='+encodeURIComponent(context.productId));
    if(generation!==pageGeneration)return;
    if(result.items?.length)$('#main').insertAdjacentHTML('beforeend',`<section class="panel"><h2>${esc(context.productName||'当前产品')} · 已有制作记录</h2><div class="workflow-choice-list">${result.items.map(item=>`<button data-nav="${esc(workflowDestination(key,{...context,productionId:item.id}))}"><strong>${esc(item.name||'未命名框架')}</strong><small>${esc(item.message||item.stage||'已保存制作记录')}</small><span>进入${esc(workflowNavigation.find(([step])=>step===key)[1])} →</span></button>`).join('')}</div></section>`);
  }catch(error){if(generation===pageGeneration)$('#main').insertAdjacentHTML('beforeend',`<div class="notice" role="alert">制作记录读取失败：${esc(error.message)}。<button data-nav="${esc(state.page)}">重试</button></div>`);}
}
function openMaterialProduct(page,productId,returnTo,view=null){
  if(!['library','review','import'].includes(page)||!state.products.some(p=>p.id===productId))return;
  if(!allowNavigation(page))return;
  if(view){materialViews.set(productId,view);if(view==='formal')state.status='approved';}
  if(returnTo&&returnTo!=='library'&&returnTo!=='review')materialReturn={productId,route:returnTo};state.productId=productId;localStorage.setItem('materialProduct',productId);
  state.offset=0;state.category='';state.q='';state.selected.clear();state.status=page==='review'?'pending':'all';
  $('#product-select').value=productId;navigate(page);
}
function auxiliaryTabs(){
  if(!['library','review','import','publish'].includes(state.page)||!canReview())return;
  if(materialReturn?.productId===state.productId){
    const context=document.createElement('div');context.className='notice';
    const back=document.createElement('button');back.textContent='← 返回产品素材与框架';back.onclick=()=>navigate(materialReturn.route);
    context.append(back,document.createTextNode(' 当前产品的素材由所有框架共用；审核不会改动母版。'));$('#main').prepend(context);
  }
  const items=[['library','素材浏览'],['review','素材审核'],...(isAdmin()?[['import','导入与分镜'],['publish','素材交付']]:[])];
  $('#main').insertAdjacentHTML('afterbegin',`<nav class="tabs auxiliary-tabs" aria-label="素材中心功能">${items.map(([key,label])=>`<button data-nav="${key}" class="${state.page===key?'active':''}" ${state.page===key?'aria-current="page"':''}>${label}</button>`).join('')}</nav>`);
}
async function render(){
  const generation=++pageGeneration;
  if(state.reviewBusy)return;
  if(!canReview()&&state.page!=='library'){state.page='library';history.replaceState(history.state,'','#library');}
  if(!isAdmin()&&['import','publish','settings'].includes(state.page)){state.page='library';history.replaceState(history.state,'','#library');}
  const productMatch=state.page.match(/^products\/source\/([A-Za-z0-9_-]{1,160})(?:\/|$)/);
  if(productMatch&&!getWorkflowContext(productMatch[1]))rememberWorkflowContext({productId:productMatch[1]});
  syncWorkflowChrome();
  if(state.page.startsWith('workflow-select/')){await renderWorkflowChoice(generation);return;}
  const browsing=state.page==='products'||state.page.startsWith('products/');
  if($('#product-select'))$('#product-select').hidden=browsing;
  if($('.crumb [data-action="new-product"]'))$('.crumb [data-action="new-product"]').hidden=browsing;
  if(browsing&&canReview()){
    const browser=await import('/static/product-browser.js');
    if(generation!==pageGeneration)return;
    await browser.render({root:$('#main'),route:state.page,api,esc,head,empty,badge,icon,openDialog,navigate,openMaterialProduct,refreshProducts,setBeforeNavigate,isCurrent:()=>generation===pageGeneration});
    return;
  }
  if(state.selectionProductId!==state.productId){state.selected.clear();state.batchCategory='';state.selectionProductId=state.productId;}
  if(['library','review'].includes(state.page))await renderLibrary();
  else if(state.page==='import')renderImport();
  else if(state.page==='tasks')await renderTasks();
  else if(state.page==='publish')await renderPublish();
  else if(state.page==='settings')await renderSettings();
  else{state.page='library';await renderLibrary();}
  if(generation===pageGeneration)auxiliaryTabs();
}

function rememberFilters(form){
  const query=String(form.get('q')||'');
  const category=String(form.get('category')||'');
  const changed=state.q!==query||state.category!==category;
  state.q=query;state.category=category;
  return changed;
}

async function renderLibrary(){
  const product=currentProduct();
  if(!product){$('#main').innerHTML=head('MATERIAL LIBRARY','你的素材库，从这里开始','先建立一个产品和分镜分类规则，再导入原始视频。')+empty('还没有产品素材','不会自动读取或处理其他文件夹里的视频。',isAdmin()?'<button class="primary" data-action="new-product">新建产品</button>':'请联系管理员建立产品');return;}
  const generation=pageGeneration;
  let evaluation=null,evaluationError='';
  if(canReview())try{evaluation=await api('/products/'+encodeURIComponent(product.id)+'/evaluation');}catch(error){evaluationError=error.message;}
  if(generation!==pageGeneration)return;
  const hasEvaluation=evaluation?.samples?.length>0;
  const formalTotal=Object.values(product.counts).reduce((sum,count)=>sum+count,0);
  if(!materialViews.has(product.id)&&formalTotal){materialViews.set(product.id,'formal');if(!product.counts.pending&&product.counts.approved)state.status='approved';}
  const view=materialViews.get(product.id)||(formalTotal?'formal':'sample');
  const sourceTabs=hasEvaluation?`<div class="tabs material-source-tabs"><button data-material-view="sample" class="${view==='sample'?'active':''}">抽样审核 ${evaluation.samples.length}</button><button data-material-view="formal" class="${view==='formal'?'active':''}">正式素材 ${formalTotal}</button></div>`:'';
  const bindViews=()=>document.querySelectorAll('[data-material-view]').forEach(b=>b.onclick=()=>{materialViews.set(product.id,b.dataset.materialView);render();});
  if(hasEvaluation&&view==='sample'){
    $('#main').innerHTML=head('PRODUCT MATERIALS',esc(product.name)+' · 共用素材库','同产品框架共用分类与审核记录。',isAdmin()?'<button data-nav="import">导入原片</button>':'')+sourceTabs+'<section id="product-material-evaluation"></section>';
    bindViews();const {mountEvaluation}=await import('./material-evaluation.js');
    if(generation!==pageGeneration)return;
    await mountEvaluation({api,esc,openDialog,openMaterialProduct,refreshProducts:async()=>{state.products=await api('/products');},isCurrent:()=>generation===pageGeneration},$('#product-material-evaluation'),product,true,evaluation);return;
  }
  const status=canReview()?state.status:'published';
  const result=await api('/assets?'+new URLSearchParams({product_id:product.id,status,category:state.category,q:state.q,offset:state.offset,limit:PAGE_SIZE}));
  const totalPages=Math.ceil(result.total/PAGE_SIZE);
  if(state.offset>0&&state.offset>=result.total){state.offset=Math.max(0,(totalPages-1)*PAGE_SIZE);return renderLibrary();}
  const currentPage=result.total?Math.floor(state.offset/PAGE_SIZE)+1:0;
  state.items=result.items;
  const counts=product.counts;
  $('#main').innerHTML=head(state.page==='review'?'REVIEW STUDIO':'MATERIAL LIBRARY',state.page==='review'?'把好镜头，留在素材库。':'让素材，随时可用。',`${esc(product.name)} · 模型只给建议，人工审核后才可发布。`,isAdmin()?`<button data-action="edit-product">分镜规则</button><button class="primary" data-nav="import">${icon('plus')}导入原片</button>`:'')+
  `<div class="stats">${[['素材镜头',Object.values(counts).reduce((sum,count)=>sum+count,0),'个'],['等待审核',counts.pending||0,'个'],['人工通过',counts.approved||0,'个'],['已发布交付',product.published||0,'个']].map(([label,value,unit])=>`<div class="stat"><small>${label}</small><strong>${value}<span class="unit">${unit}</span></strong></div>`).join('')}</div>`+
  (canReview()?`<div class="tabs">${[['pending','待审核'],['approved','已通过'],['published','已发布'],['rejected','已拒绝'],['all','全部镜头'],['trash','回收站']].map(([key,label])=>`<button data-status="${key}" class="${status===key?'active':''}">${label}</button>`).join('')}</div>`:'')+
  `<form id="filter-form" class="filters"><input name="q" aria-label="搜索镜头" value="${esc(state.q)}" placeholder="搜索源文件名、分类、角色或标签"><select name="category" aria-label="分类筛选"><option value="">全部分类</option>${product.config.categories.map(entry=>`<option ${state.category===entry.name?'selected':''}>${esc(entry.name)}</option>`).join('')}</select><button type="submit">搜索</button>${canReview()?'<label class="check-label"><input id="select-all" type="checkbox">选择本页</label>':''}<small>共 ${result.total} 个镜头</small><small id="selection-summary" aria-live="polite"></small></form>`+
  (result.items.length?`<div class="asset-grid">${result.items.map(asset=>`<article class="asset-card" data-card="${asset.id}">${canReview()?`<label class="asset-check"><input type="checkbox" data-select="${asset.id}" aria-label="选择 ${esc(asset.source_name)} ${asset.start.toFixed(1)}秒镜头"></label>`:''}<button class="poster" data-hover-src="${esc(asset.video_url)}" data-preview="${asset.id}" aria-label="播放 ${esc(asset.category)}"><img src="${asset.thumbnail_url}" alt="${esc(asset.category)}代表帧" loading="lazy"><span class="play">${icon('play')}</span><span class="duration">${asset.actual_duration.toFixed(2)}s</span></button><div class="asset-body"><h3 title="${esc(asset.category)}">${esc(asset.category)}</h3><div class="tag-list">${badge(asset.status)}${asset.quality!=='ok'?'<span class="badge warning">质量异常（时长或代表帧）</span>':''}${asset.roles.slice(0,1).map(role=>`<span class="badge">${esc(role)}</span>`).join('')}</div><div class="asset-meta"><span class="source-name" title="${esc(asset.source_name)}">${esc(asset.source_name)}</span><span class="muted">${asset.start.toFixed(1)}–${asset.end.toFixed(1)}s</span></div><button data-preview="${asset.id}" aria-label="预览 ${esc(asset.source_name)} ${asset.start.toFixed(1)}秒镜头">${icon('play')}预览</button></div></article>`).join('')}</div>`:empty('这里还没有镜头',status==='pending'?'导入处理后，镜头会出现在这里等待审核。':'试试其他筛选条件，或先完成审核与发布。'))+
  `<div class="pagination"><small>第 ${currentPage} / ${totalPages} 页 · 每页${PAGE_SIZE}条</small><div class="actions"><button data-action="prev" ${state.offset===0?'disabled':''}>上一页</button><button data-action="next" ${state.offset+PAGE_SIZE>=result.total?'disabled':''}>下一页</button></div></div><div id="batchbar" class="batchbar" hidden><strong id="selected-count"></strong><div class="actions"><select id="batch-category" aria-label="批量修改分类"><option value="">保留各自分类</option>${product.config.categories.map(entry=>`<option>${esc(entry.name)}</option>`).join('')}</select><button data-action="clear-selection">清空全部勾选</button><button data-archive="delete" ${status==='trash'?'hidden':''}>批量删除（可恢复）</button><button data-archive="restore" ${status==='trash'?'':'hidden'}>恢复选中</button><button data-batch="rejected">拒绝全部勾选</button><button class="primary" data-batch="approved">审核通过全部勾选</button></div></div>`;
  $('#main').insertAdjacentHTML('afterbegin',sourceTabs+(evaluationError?'<p class="error-text">抽样审核读取失败：'+esc(evaluationError)+'</p>':''));bindViews();
  runForm($('#filter-form'),async form=>{rememberFilters(form);state.offset=0;await render();});
  if($('#select-all'))$('#select-all').onchange=event=>{for(const item of state.items)setSelected(item.id,event.target.checked);syncSelection();};
  if($('#batch-category')){$('#batch-category').value=state.batchCategory;$('#batch-category').onchange=event=>{state.batchCategory=event.target.value;};}
  syncSelection();
}

function setSelected(identifier,checked){
  if(state.reviewBusy||!canReview())return;
  if(!checked){state.selected.delete(identifier);return;}
  const asset=state.items.find(item=>item.id===identifier);
  if(asset&&!state.selected.has(identifier))state.selected.set(identifier,{id:asset.id,revision:asset.revision,quality:asset.quality});
}
function syncSelection(){
  document.querySelectorAll('[data-select]').forEach(input=>{input.checked=state.selected.has(input.dataset.select);input.closest('.asset-card')?.classList.toggle('selected',input.checked);});
  const onPage=state.items.filter(item=>state.selected.has(item.id)).length;
  const eligible=[...state.selected.values()].filter(item=>item.quality==='ok').length;
  const summary=`跨页已勾选 ${state.selected.size} 个（本页 ${onPage} 个，质量正常 ${eligible} 个）`;
  if($('#select-all')){$('#select-all').checked=state.items.length>0&&onPage===state.items.length;$('#select-all').indeterminate=onPage>0&&onPage<state.items.length;}
  if($('#batchbar'))$('#batchbar').hidden=!state.selected.size||!canReview();
  if($('#selected-count'))$('#selected-count').textContent=summary;
  if($('#selection-summary'))$('#selection-summary').textContent=state.selected.size?summary:'';
}
async function archiveSelected(restore){
  if(state.reviewBusy||!canReview())return;
  const items=[...state.selected.values()].map(({id,revision})=>({id,revision}));
  if(!items.length)return;
  if(items.length>200){toast('每次最多处理200条，请减少勾选。');return;}
  if(!confirm(`${restore?'恢复':'移入回收站'} ${items.length} 条素材？原文件保留，框架已引用的素材不能删除。`))return;
  state.reviewBusy=true;
  const controls=[...document.querySelectorAll('#main button, #main input, #main select')].map(element=>({element,disabled:element.disabled}));
  controls.forEach(({element})=>element.disabled=true);
  let message='';
  try{const r=await api('/assets/archive','POST',{product_id:state.productId,items,restore});state.selected.clear();message=`已${restore?'恢复':'移入回收站'} ${r.changed} 条`;}
  catch(e){message='未完成：'+e.message;}
  finally{state.reviewBusy=false;controls.forEach(({element,disabled})=>element.disabled=disabled);}
  await refreshProducts();await render();toast(message);
}

async function reviewSelected(status){
  if(state.reviewBusy||!canReview())return;
  const selected=[...state.selected.values()];
  const items=selected.filter(item=>status!=='approved'||item.quality==='ok');
  if(!items.length){toast('没有可提交的镜头；质量异常镜头不能审核通过。');return;}
  const skipped=selected.length-items.length;
  const category=state.batchCategory||null;
  if(!confirm(`将对跨页勾选的 ${items.length} 个镜头执行${status==='approved'?'审核通过':'拒绝'}。${skipped?`另有 ${skipped} 个质量异常镜头不能通过，将保留勾选。`:''}${category?`统一分类为「${category}」。`:'保留各自分类。'}确认提交？`))return;
  state.reviewBusy=true;
  const controls=[...document.querySelectorAll('#main button, #main input, #main select, #product-select, [data-nav], [data-action="logout"]')].map(element=>({element,disabled:element.disabled}));
  controls.forEach(({element})=>element.disabled=true);
  let completed=0;
  let failure='';
  try{
    for(let offset=0;offset<items.length;offset+=200){
      const batch=items.slice(offset,offset+200);
      await api('/review','POST',{items:batch.map(({id,revision})=>({id,revision})),category,status});
      batch.forEach(item=>state.selected.delete(item.id));
      completed+=batch.length;
      syncSelection();
    }
  }catch(error){failure=error.message;}
  finally{state.reviewBusy=false;controls.forEach(({element,disabled})=>element.disabled=disabled);}
  let refreshFailure='';
  try{await refreshProducts();await render();}catch(error){refreshFailure=` 页面刷新失败：${error.message}`;}
  toast(`已${status==='approved'?'审核通过':'拒绝'} ${completed} 个，仍勾选 ${state.selected.size} 个。${failure?` 后续未提交或失败项已保留：${failure}`:''}${skipped?' 质量异常项未通过。':''}${refreshFailure}`);
}

async function preview(identifier){
  const asset=state.items.find(item=>item.id===identifier);if(!asset)return;
  openDialog('镜头预览与审核',`<div class="detail"><div><video controls autoplay preload="metadata" src="${asset.video_url}"></video>${canReview()?`<label class="check-label"><input type="checkbox" data-select="${asset.id}">加入跨页待审核列表（仅勾选，不提交审核）</label>`:''}<div class="source-info">${esc(asset.source_name)}<br>原片区间 ${asset.start.toFixed(3)}–${asset.end.toFixed(3)}秒 · 实际片长 ${asset.actual_duration.toFixed(3)}秒<br>源身份 ${asset.source_id.slice(0,18)}…<br>模型建议：${esc(asset.predicted_category)} · 模型分数 ${asset.confidence.toFixed(3)}（不是准确率）</div></div><div>${canReview()?`<form id="review-form"><label>主分类<select name="category">${currentProduct().config.categories.map(entry=>`<option ${entry.name===asset.category?'selected':''}>${esc(entry.name)}</option>`).join('')}</select></label><label>剪辑角色（逗号分隔）<input name="roles" value="${esc(asset.roles.join('，'))}"></label><label>补充标签（逗号分隔）<input name="tags" value="${esc(asset.tags.join('，'))}"></label><label>审核结论<select name="status"><option value="approved">确认通过</option><option value="pending">保留待审 / 撤回</option><option value="rejected">拒绝</option></select></label>${asset.quality!=='ok'?'<div class="notice">此镜头质量异常（时长或代表帧），无法通过发布门禁；可拒绝或重新分镜。</div>':''}<div class="error-text"></div><button class="primary" type="submit">保存审核结果</button></form>`:`<h3>${esc(asset.category)}</h3><p class="muted">${esc(asset.roles.join(' · '))}</p><p>${esc(asset.tags.join(' · '))}</p><p>此镜头已经人工审核并发布。</p>`}</div></div>`);
  syncSelection();
  if(canReview())runForm($('#review-form'),async form=>{await api('/review','POST',{items:[{id:asset.id,revision:asset.revision}],category:form.get('category'),roles:splitLabels(form.get('roles')),tags:splitLabels(form.get('tags')),status:form.get('status')});state.selected.delete(asset.id);$('#dialog').close();toast('审核结果已保存');await refreshProducts();await render();});
}
function splitLabels(value){return String(value).split(/[,，]/).map(item=>item.trim()).filter(Boolean);}
async function refreshProducts(){state.products=await api('/products');}

async function productDialog(edit=false){
  const product=edit?currentProduct():null;
  const config=product?structuredClone(product.config):await api('/template');
  openDialog(edit?'编辑分镜规则':'建立产品素材库',`<form id="product-form"><label>产品名称<input name="name" required maxlength="80" value="${esc(product?.name||'')}" ${edit?'readonly':''} placeholder="例如：眼膜"></label><div class="field-row"><label>最短片长（秒）<input type="number" name="minimum" min="0.5" max="20" step="0.1" value="${config.detector.minimum_seconds}"></label><label>目标片长（秒）<input type="number" name="target" min="0.5" max="20" step="0.1" value="${config.detector.target_seconds}"></label><label>最大片长（秒）<input type="number" name="maximum" min="0.5" max="20" step="0.1" value="${config.detector.maximum_seconds}"></label></div><label>分镜需求说明<textarea name="brief" maxlength="3000" placeholder="给审核人员看的镜头用途、动作与构图要求">${esc(config.brief||'')}</textarea></label><label>分类规则：每行一个「分类名称 | 英文画面描述 | 剪辑角色」<textarea name="categories" class="rule-box" required>${esc(config.categories.map(entry=>`${entry.name} | ${entry.prompts.join('; ')} | ${entry.roles.join('，')}`).join('\n'))}</textarea></label><div class="notice">${edit?'当前显示该产品已保存的规则；修改后生成新版本。':'新建产品预填眼膜示例模板，请按实际产品修改。'}模型使用英文画面描述给出建议；分镜需求说明供人工审核参考，不代表已实现按自然语言精确切动作。新产品所有镜头先人工审核。</div><div class="error-text"></div><button class="primary" type="submit">${edit?'保存新规则版本':'创建产品'}</button></form>`);
  runForm($('#product-form'),async form=>{config.detector.minimum_seconds=Number(form.get('minimum'));config.detector.target_seconds=Number(form.get('target'));config.detector.maximum_seconds=Number(form.get('maximum'));config.brief=form.get('brief');config.categories=String(form.get('categories')).split('\n').filter(line=>line.trim()).map(line=>{const [name,prompt,roles]=line.split('|').map(value=>value.trim());return {name,prompts:prompt?[prompt]:[],roles:splitLabels(roles||'')};});
    const result=await api(edit?'/products/'+product.id:'/products',edit?'PUT':'POST',{name:form.get('name'),config,revision:product?.revision||1});
    if(!edit)state.productId=result.id;$('#dialog').close();toast(edit?'规则已保存；已审核数据保持原样':'产品已创建');await loadShell();});
}

function renderImport(){
  const product=currentProduct();
  if(!isAdmin()){state.page='library';return renderLibrary();}
  if(!product){$('#main').innerHTML=empty('先建立一个产品','分类规则准备好后，再导入原片。','<button class="primary" data-action="new-product">新建产品</button>');return;}
  $('#main').innerHTML=head('INGEST & SEGMENT','原片进来，好镜头留下。','选择服务器上的素材目录，按当前产品规则批量处理。')+`<div class="split"><section><div class="panel"><div class="panel-head"><h2>导入到 ${esc(product.name)}</h2><span class="badge">规则 v${product.revision}</span></div><form id="import-form"><label>原始素材文件夹<input name="path" required placeholder="例如：F:\\视频素材\\眼膜\\去字幕"></label><label class="check-label"><input name="recursive" type="checkbox" checked>包含子文件夹（自动跳过下划线开头的输出目录）</label><div class="actions"><button type="submit">扫描素材目录</button><button type="button" class="primary" id="start-job" disabled>开始批量处理 ${icon('arrow')}</button></div><div class="error-text"></div></form><div id="scan-result"></div></div><div class="notice">原文件不会移动、覆盖或删除。库内保留一份内容校验副本；同一视频关联多个产品时复用。取消任务会在当前处理阶段结束后生效。</div></section><aside><div class="panel"><h3>本次处理路径</h3><div class="steps" style="margin-top:20px">${[['原片校验','全文件指纹去重，保留来源'],['智能分镜',`${product.config.detector.minimum_seconds}–${product.config.detector.maximum_seconds}秒，目标${product.config.detector.target_seconds}秒`],['本地分类','PySceneDetect · OpenCLIP · FFmpeg'],['进入审核','不自动发布，不消耗付费API']].map(([title,text],index)=>`<div class="step"><span class="step-number">${index+1}</span><div><h3>${title}</h3><p>${text}</p></div></div>`).join('')}</div></div><div class="panel"><h3>分镜需求</h3><p class="muted">${esc(product.config.brief||'尚未补充说明，可在分镜规则里填写。')}</p><button class="quiet" data-action="edit-product">调整分镜规则 ${icon('arrow')}</button></div></aside></div>`;
  let scanned=null;
  const importKey='material-import:'+product.id;
  try{const old=JSON.parse(sessionStorage.getItem(importKey)||'null');if(old){$('#import-form').elements.path.value=old.path||'';$('#import-form').elements.recursive.checked=old.recursive!==false;}}catch{}
  $('#import-form').addEventListener('input',()=>{scanned=null;$('#start-job').disabled=true;});
  runForm($('#import-form'),async form=>{const input={path:form.get('path'),recursive:form.has('recursive')};sessionStorage.setItem(importKey,JSON.stringify(input));const result=await api('/scan','POST',input);scanned=input;$('#start-job').disabled=!result.count;$('#scan-result').innerHTML=`<div class="panel-head"><h3>找到 ${result.count} 个视频</h3><small>${(result.bytes/1024**3).toFixed(2)} GB</small></div><div class="table-wrap"><table><thead><tr><th>文件名</th><th>大小</th></tr></thead><tbody>${result.files.slice(0,30).map(file=>`<tr><td>${esc(file.name)}</td><td>${(file.bytes/1024**2).toFixed(1)} MB</td></tr>`).join('')}</tbody></table></div>${result.count>30?'<p class="muted">仅预览前30条；处理时包含全部扫描视频。</p>':''}`;});
  $('#start-job').onclick=async()=>{if(!scanned)return;$('#start-job').disabled=true;try{await api('/jobs','POST',{...scanned,product_id:product.id});toast('任务已提交，可随时查看进度');navigate('tasks');}catch(error){toast(error.message);$('#start-job').disabled=false;}};
}

async function renderTasks(){
  const [items,system]=await Promise.all([api('/jobs'),api('/system')]);
  $('#main').innerHTML=head('PROCESSING QUEUE','每一步处理，都看得见。','任务保存在本机数据库。关闭浏览器不会中断后台处理。','<button data-action="refresh">刷新</button>')+
  (!system.worker_alive?'<div class="notice">后台Worker未在线。请在服务器运行启动工作台.cmd；任务会保留在队列中。</div>':'<div class="notice success">后台Worker在线 · 单队列执行 · 本地模型处理 · 付费API关闭</div>')+
  `<div class="panel">${items.length?items.map(job=>`<article class="job"><div class="job-head"><div><h3>${esc(job.product)} / ${job.kind==='process'?'素材分镜分类':'审核素材发布'}</h3><small>${date(job.created)} · 第${job.attempt}次尝试</small></div>${badge(job.status)}</div><p>${esc(job.message||'等待Worker领取任务')}</p>${job.total?`<progress max="${job.total}" value="${job.done}"></progress><small>当前阶段 ${job.done} / ${job.total} · ${esc(job.stage)}</small>`:`<small>当前阶段：${esc(job.stage)}${job.status==='running'?'（无可用百分比）':''}</small>`}<div class="actions"><button data-events="${job.id}">处理日志</button>${isAdmin()&&['queued','running'].includes(job.status)?`<button class="danger" data-cancel="${job.id}" ${job.cancel_requested?'disabled':''}>${job.cancel_requested?'等待当前阶段结束':'取消任务'}</button>`:''}${isAdmin()&&['failed','partial','interrupted','cancelled'].includes(job.status)?`<button data-retry="${job.id}">按当前规则重试（可恢复库内副本）</button>`:''}${['completed','partial','failed','interrupted','cancelled'].includes(job.status)&&job.kind==='process'?`<button class="primary" data-review-product="${job.product_id}">查看镜头与审核</button>`:''}</div></article>`).join(''):empty('处理队列是空的','提交一批原片后，在这里查看真实阶段进度。')}</div>`;
}

async function renderPublish(){
  const product=currentProduct();
  if(!product){$('#main').innerHTML=empty('还没有可交付的产品','请先导入素材并完成审核。');return;}
  const builds=await api('/products/'+product.id+'/builds');
  $('#main').innerHTML=head('PUBLISH & HANDOFF','审核完成，再交给下游。',`${esc(product.name)} · 分类视频文件夹 + 版本化清单 + 只读API`,isAdmin()?'<button class="primary" data-action="publish">创建发布版本 '+icon('arrow')+'</button>':'')+
  `<div class="notice">只有人工审核通过且时长合格的镜头可以发布。改分类或撤回审核后，API立即停止返回该镜头，重新发布后恢复。已经复制到下游的文件无法远程收回。</div><div class="panel"><h2>发布版本</h2>${builds.length?builds.map(build=>`<article class="job"><div class="job-head"><div><h3>${build.status==='active'?'当前发布':'历史发布'} · ${esc(build.id.slice(0,12))}</h3><small>${date(build.created)}</small></div><span class="badge">${build.status==='active'?'当前使用':'历史保留'}</span></div><div class="path">${esc(build.path)}</div><small>此目录内包含按分类整理的MP4视频及manifest.json。复制路径到服务器文件资源管理器打开。</small></article>`).join(''):empty('还没有发布版本',`已人工通过 ${product.counts.approved||0} 个镜头。创建发布后，这里会给出真实视频文件夹。`)}</div><div class="panel"><h3>对接其他项目工作台</h3><p class="muted">先在团队与设置中生成只读API凭证；下游始终绑定返回的 build_id 读取下一页。</p><div class="path">GET /api/v1/assets?product_id=${esc(product.id)}&amp;limit=100<br>Authorization: Bearer &lt;只读凭证&gt;<br>字段：source_id · start/end · actual_duration · category · roles · tags · video_url · sha256</div></div>`;
}

async function renderSettings(){
  const [system,users,tokens]=await Promise.all([api('/system'),api('/users'),api('/tokens')]);
  const translation=providerHealthSummary(system.copy_provider);
  const translationNote=translation.status==='熔断中'?`线路将在约 ${translation.retrySeconds} 秒后进入恢复探测；期间只处理可用的本地句级兜底。`:'只记录脱敏状态，不保存文案、密钥、完整地址或上游响应正文。';
  $('#main').innerHTML=head('WORKSPACE SETTINGS','团队协作，有序可控。','本机试用阶段，团队网络入口尚未开放。')+`<div class="panel"><div class="panel-head"><h2>团队成员</h2><button class="primary" data-action="add-user">${icon('plus')}添加成员</button></div><div class="table-wrap"><table><thead><tr><th>账号</th><th>角色</th><th>状态</th><th>操作</th></tr></thead><tbody>${users.map(user=>`<tr><td>${esc(user.name)}</td><td>${esc(labels[user.role])}</td><td>${user.active?'可用':'已停用'}</td><td>${user.id!==state.user.id&&user.active?`<button class="quiet danger" data-disable="${user.id}">停用</button>`:'—'}</td></tr>`).join('')}</tbody></table></div></div><div class="panel"><div class="panel-head"><h2>下游只读凭证</h2><button data-action="new-token">生成凭证</button></div>${tokens.length?tokens.map(token=>`<div class="job-head"><span>${esc(token.name)} · ${date(token.created)}</span><button class="quiet danger" data-revoke="${token.id}">撤销</button></div>`).join(''):'<p class="muted">尚未创建凭证。凭证只能检索和下载已发布素材。</p>'}</div><div class="panel"><h2>翻译模型线路</h2><p><strong>${esc(translation.provider)}</strong> · ${esc(translation.status)}</p><p class="muted">最近成功：${date(translation.lastSuccessAt)} · 最近失败：${date(translation.lastFailureAt)}${translation.lastCategory?' · '+esc(translation.lastCategory):''}</p><div class="notice">${esc(translationNote)}</div></div><div class="split"><div class="panel"><div class="panel-head"><h2>运行与备份</h2><button data-action="backup">立即备份数据库</button></div><p>本地引擎：${system.engine_exists?'已找到':'缺失'} · Worker：${system.worker_alive?'在线':'离线'}</p><p>自动发布：关闭</p><p>最近备份：${date(system.backup.completed)}</p><div class="notice">${esc(system.backup.error||'尚未配置独立备份存储；当前仅同盘数据库恢复点，不具备磁盘故障保护。源视频备份与8小时恢复目标尚未验收。')}</div><div class="path">数据：${esc(system.data_path)}<br>允许导入：${system.source_roots.map(esc).join('<br>')}</div></div><div class="panel"><h2>能力边界</h2><p class="muted">已启用：镜头检测、目标时长整形、本地视觉建议、人工审核、分类文件夹、结构化查询、精确内容去重。</p><div class="notice">尚未启用：完整ASR/OCR、语义检索、近似去重、动作完整性识别、自动放行校准。95%分类精确率和40%覆盖率是验收门槛，不是当前实测结果。</div><button data-action="audit">查看操作审计</button></div></div>`;
}

function navigate(page){
  if(!allowNavigation(page))return;
  beforeNavigate=null;
  if(location.hash==='#'+page){state.page=page;render().catch(error=>toast(error.message));}else location.hash=page;
}
window.addEventListener('hashchange',()=>{
  const next=location.hash.slice(1)||(canReview()?'products':'library');
  if(!allowNavigation(next)){history.replaceState(history.state,'','#'+state.page);return;}
  beforeNavigate=null;state.page=next;state.offset=0;
  if(state.page==='review')state.status='pending';
  if(state.user)render().catch(error=>toast(error.message));
});
document.addEventListener('change',event=>{if(event.target.dataset.select){const id=event.target.dataset.select;setSelected(id,event.target.checked);syncSelection();}});
document.addEventListener('click',async event=>{
  const button=event.target.closest('button');if(!button||button.disabled||state.reviewBusy)return;
  try{
    if(button.dataset.contextNav){navigate(button.dataset.contextNav);return;}
    if(button.dataset.workflowNav){const target=workflowDestination(button.dataset.workflowNav);if(target)navigate(target);return;}
    if(button.dataset.nav){navigate(button.dataset.nav);return;}
    if(button.dataset.status){rememberFilters(new FormData($('#filter-form')));state.status=button.dataset.status;state.offset=0;await render();return;}
    if(button.dataset.preview){await preview(button.dataset.preview);return;}
    if(button.dataset.archive){await archiveSelected(button.dataset.archive==='restore');return;}
    if(button.dataset.batch){await reviewSelected(button.dataset.batch);return;}
    if(button.dataset.events){const records=await api('/jobs/'+button.dataset.events+'/events');openDialog('处理日志',`<pre class="log">${esc(records.map(record=>`${date(record.created)} [${record.stage}] ${record.message}`).join('\n')||'尚无处理事件')}</pre><p class="muted">最多显示前200条事件；任务页会每4秒自动刷新进度。</p>`);return;}
    if(button.dataset.cancel){if(confirm('取消此任务？当前阶段结束后停止，已完成缓存保留。')){await api('/jobs/'+button.dataset.cancel+'/cancel','POST');await renderTasks();}return;}
    if(button.dataset.retry){await api('/jobs/'+button.dataset.retry+'/retry','POST');await renderTasks();return;}
    if(button.dataset.reviewProduct){state.productId=button.dataset.reviewProduct;state.status='pending';await refreshProducts();navigate('review');return;}
    if(button.dataset.disable){if(confirm('停用此成员并退出其所有会话？')){await api('/users/'+button.dataset.disable+'/disable','POST');await renderSettings();}return;}
    if(button.dataset.revoke){if(confirm('撤销此下游凭证？已有集成会失去访问权限。')){await api('/tokens/'+button.dataset.revoke,'DELETE');await renderSettings();}return;}
    const action=button.dataset.action;
    if(action==='clear-selection'){state.selected.clear();syncSelection();return;}
    if(action==='close')$('#dialog').close();
    if(action==='logout'){await api('/logout','POST');state.user=null;state.selected.clear();state.batchCategory='';clearWorkflowContext();await authenticate();}
    if(action==='new-product')await productDialog();
    if(action==='edit-product')await productDialog(true);
    if(action==='prev'||action==='next'){button.disabled=true;const changed=rememberFilters(new FormData($('#filter-form')));state.offset=changed?0:Math.max(0,state.offset+(action==='next'?PAGE_SIZE:-PAGE_SIZE));await render();}
    if(action==='refresh'){await refreshProducts();await render();}
    if(action==='publish'){if(confirm('将当前审核通过的镜头复制到一个新发布文件夹，并切换下游使用版本？')){await api('/products/'+state.productId+'/publish','POST');navigate('tasks');}}
    if(action==='backup'){button.disabled=true;const result=await api('/backup','POST');toast('备份完成：'+result.path);await renderSettings();}
    if(action==='add-user'){openDialog('添加团队成员','<form id="user-form"><label>账号<input name="name" required maxlength="80"></label><label>初始密码<input name="password" type="password" required minlength="12" maxlength="128" autocomplete="new-password"></label><label>角色<select name="role"><option value="reviewer">审核员：浏览待审、分类纠错</option><option value="viewer">只读：仅已发布素材</option><option value="admin">管理员：任务、产品、发布和成员</option></select></label><div class="error-text"></div><button class="primary" type="submit">创建账号</button></form>');runForm($('#user-form'),async form=>{await api('/users','POST',Object.fromEntries(form));$('#dialog').close();await renderSettings();});}
    if(action==='new-token'){openDialog('创建下游只读凭证','<form id="token-form"><label>对接项目名称<input name="name" required maxlength="80" placeholder="例如：批量剪辑工作台"></label><div class="error-text"></div><button class="primary" type="submit">生成凭证</button></form>');runForm($('#token-form'),async form=>{const result=await api('/tokens','POST',Object.fromEntries(form));$('#dialog').close();await renderSettings();openDialog('请立即保存凭证',`<p>仅显示一次；不要写进前端代码或分享给无关人员。</p><div class="path">${esc(result.token)}</div>`);});}
    if(action==='audit'){const records=await api('/audit');openDialog('最近100条操作审计',`<pre class="log">${esc(records.map(record=>`${date(record.created)} ${record.action} ${record.target}\n${record.detail}`).join('\n\n'))}</pre>`);}
  }catch(error){toast(error.message);button.disabled=false;}
});
async function poll(){if(state.user&&state.page==='tasks'&&!$('#dialog').open){try{await refreshProducts();await renderTasks();}catch(error){toast(error.message);}}setTimeout(poll,4000);}
authenticate().catch(error=>{$('#app').innerHTML=empty('暂时无法连接工作台',error.message);});
setTimeout(poll,4000);
