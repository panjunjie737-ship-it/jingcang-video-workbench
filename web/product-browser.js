import {mountWorkflow,renderWorkflowRecord,workflowRoute} from './workflow-shell.js';
import {rememberWorkflowContext} from './workflow-context.js';
const gallery={q:'',category:'',content:'',scroll:0};
const positions=new Map();
let previousRoute='';
const encode=encodeURIComponent;
const sourceRoute=id=>'products/source/'+encode(id);
const localRoute=id=>'products/local/'+encode(id);
const frameworkRoute=(p,f,r)=>sourceRoute(p)+'/framework/'+encode(f)+'/'+encode(r);
const time=value=>value?new Date(value).toLocaleString('zh-CN',{hour12:false}):'未知';

export async function render(ctx){
  const {root,route,api,esc,empty,head,badge,icon,navigate,isCurrent}=ctx;
  if(previousRoute)positions.set(previousRoute,window.scrollY);
  previousRoute=route;
  const [pathname,query='']=route.split('?');
  const parts=pathname.split('/');const params=new URLSearchParams(query);
  const alive=()=>isCurrent()&&root.isConnected;
  const go=destination=>{positions.set(route,window.scrollY);navigate(destination);};
  const button=(label,destination,primary=false)=>`<button type="button" class="${primary?'primary':''}" data-browser-nav="${esc(destination)}">${label}</button>`;
  const image=product=>`<span class="product-image">${product.has_image?`<img src="/api/browser/products/${encode(product.product_id)}/image" alt="${esc(product.name)}产品图片" loading="lazy">`:'图片待补充'}</span>`;
  const crumb=(product,tail='')=>`<nav class="product-breadcrumb" aria-label="浏览路径">${button('全部产品','products')}<span>/</span>${product?button(esc(product.name),product.product_id?sourceRoute(product.product_id):localRoute(product.id)):''}${tail?`<span>/</span><span>${esc(tail)}</span>`:''}</nav>`;
  const notice=metadata=>`<div class="notice product-notice"><span>${metadata.source_kind==='workbench'?'产品与框架已由工作台保存，可直接继续编辑和制作。':metadata.is_demo?'当前为演示来源；不能作为真实业务结果。':metadata.stale?'产品与框架目录来自较早的快照；下方文案和制作进度单独保存。来源过期不代表文案丢失；保存失败的框架尚未入库。':'正在浏览框架模块已保存的资料。'}<br><small>资料更新时间：${esc(time(metadata.source_updated_at))}</small></span></div>`;
  const hero=product=>`<div class="product-hero">${product.product_id?image(product):''}<div><div class="tag-list"><span class="badge">${esc(product.category||'素材产品')}</span>${product.grade?`<span class="badge">${esc(product.grade)}级</span>`:''}${product.source_row?`<span class="badge warning">原表第${product.source_row}行</span>`:''}</div><h1>${esc(product.name)}</h1><p>${esc(product.specification||product.description||'产品资料待补充')}</p></div></div>`;
  function wire(){
    root.querySelectorAll('[data-browser-nav]').forEach(el=>el.onclick=()=>go(el.dataset.browserNav));
    root.querySelectorAll('.product-image img').forEach(img=>img.onerror=()=>{img.parentElement.textContent='图片暂不可用';});
  }
  function paint(html,restore=true){
    if(!alive())return false;root.innerHTML=html;wire();
    if(restore)requestAnimationFrame(()=>{if(alive())window.scrollTo(0,positions.get(route)||0);});
    return true;
  }
  const tabs=product=>`<div class="tabs">${button('产品框架库',sourceRoute(product.product_id))}${button('同产品素材',sourceRoute(product.product_id)+'/materials')}</div>`;
  root.innerHTML='<div class="panel" role="status">正在读取产品资料…</div>';
  try{
    if(pathname==='products'){
      const [sourceResult,localResult]=await Promise.allSettled([loadProducts(api),api('/browser/material-products')]);
      if(!alive())return;
      const catalog=sourceResult.status==='fulfilled'?sourceResult.value:null;
      const local=localResult.status==='fulfilled'?localResult.value.items:[];
      const locals=`<section class="product-section"><div class="panel-head"><h2>已有素材，尚待关联框架</h2></div><p class="muted">这些素材保留原产品归属，确认关联后才会出现在对应框架中。</p><div class="local-product-list">${local.map(p=>button(`${esc(p.name)} · ${Object.values(p.counts).reduce((a,b)=>a+b,0)} 个镜头 →`,localRoute(p.id))).join('')}</div></section>`;
      paint(head('PRODUCT WORKSPACE','从产品开始，找到下一步。','选择产品，浏览它的框架、分镜要求与素材。')+
        (catalog?notice(catalog):`<div class="notice" role="alert">产品目录暂不可用：${esc(sourceResult.reason?.message)} ${button('重新读取','products')}</div>`)+
        (local.length?locals:'')+(localResult.status==='rejected'?`<div class="notice">素材产品读取失败：${esc(localResult.reason.message)}</div>`:'')+
        (catalog?`<section class="product-section"><div class="panel-head"><h2>产品框架库</h2><small id="browser-product-count"></small></div><form id="browser-filter" class="product-browser-toolbar"><input name="q" aria-label="搜索产品" placeholder="搜索产品名称、规格…" value="${esc(gallery.q)}"><select name="category" aria-label="产品类目"><option value="">全部类目</option>${[...new Set(catalog.items.map(p=>p.category).filter(Boolean))].map(c=>`<option ${gallery.category===c?'selected':''}>${esc(c)}</option>`).join('')}</select><select name="content" aria-label="框架筛选"><option value="">全部框架状态</option><option value="has" ${gallery.content==='has'?'selected':''}>已有框架</option><option value="empty" ${gallery.content==='empty'?'selected':''}>暂无框架</option></select><button type="submit">筛选</button><button type="button" id="browser-clear">清除筛选</button></form><div id="browser-products" class="product-grid"></div></section>`:''));
      if(!catalog)return;
      const draw=()=>{
        const items=catalog.items.filter(p=>(p.name+' '+p.specification).toLowerCase().includes(gallery.q.toLowerCase())&&(!gallery.category||gallery.category===p.category)&&(!gallery.content||(gallery.content==='has'?p.framework_count>0:p.framework_count===0)));
        root.querySelector('#browser-product-count').textContent=`${items.length} / ${catalog.total} 个产品`;
        root.querySelector('#browser-products').innerHTML=items.length?items.map(p=>`<button type="button" class="product-card" data-browser-nav="${sourceRoute(p.product_id)}" aria-label="进入${esc(p.name)}${p.source_row?'，原表第'+p.source_row+'行':''}">${image(p)}<span class="product-copy"><span class="product-title"><strong>${esc(p.name)}</strong><span class="badge">${esc(p.grade||'待分级')}</span></span><small>${esc(p.category||'类目待补充')}${p.source_row?' · 原表第'+p.source_row+'行':''}</small><small>${esc(p.specification||'规格待补充')}</small><span class="product-bottom"><span>${p.framework_count} 套框架</span><span>${p.material?Object.values(p.material.counts).reduce((a,b)=>a+b,0)+' 个镜头':'素材待关联'} ↗</span></span></span></button>`).join(''):'<p class="muted">没有符合筛选条件的产品。</p>';
        wire();
      };
      root.querySelector('#browser-filter').onsubmit=e=>{e.preventDefault();const f=new FormData(e.currentTarget);gallery.q=String(f.get('q')).trim();gallery.category=String(f.get('category'));gallery.content=String(f.get('content'));draw();};
      root.querySelector('#browser-clear').onclick=()=>{gallery.q='';gallery.category='';gallery.content='';go('products');};draw();return;
    }
    if(parts[1]==='local'&&parts.length===3){
      const local=(await api('/products')).find(p=>p.id===parts[2]);
      if(!local)throw new Error('该素材产品不存在');
      const product={...local,categories:local.config.categories.map(x=>x.name)};
      await showMaterials(product,product,null,null,crumb(product,'素材预览')+hero(product)+'<div class="notice">此素材产品尚未确认与框架产品的关联。这里仅展示它自己原有的素材。</div>');return;
    }
    if(parts[1]!=='source'||!/^[A-Za-z0-9_-]{1,160}$/.test(parts[2]||''))throw new Error('产品浏览路径无效');
    const source=await api('/browser/products/'+encode(parts[2]));if(!alive())return;
    const product=source.product;
    rememberWorkflowContext({productId:product.product_id,productName:product.name});
    if(parts[3]==='history'&&parts.length===5){
      const module=await import('/static/framework-history.js');if(alive())await module.renderHistory(ctx,product,parts[4]);return;
    }
    if(parts[3]==='production'&&(parts.length===5||parts.length===6)){
      const step=parts[5]||'master';
      if(step==='path'){
        const module=await import('/static/framework-path.js');
        if(alive())await module.renderFrameworkPath(ctx,product,parts[4]);
        return;
      }
      if(!['reference','copy','voices','audio','master','policy','materials','sound','captions','batches'].includes(step))throw new Error('制作步骤不存在');
      const child=mountWorkflow(ctx,product,parts[4],step);
      try{
        if(step==='reference'||step==='copy')await renderWorkflowRecord(child,product,parts[4],step);
        else if(step==='master'||step==='policy'){const module=await import('/static/master-workspace.js');if(child.isCurrent())await module.renderMaster(child,product,parts[4],{policy:step==='policy'});}
        else if(step==='materials'){const module=await import('/static/material-workspace.js');if(child.isCurrent())await module.renderMaterials(child,product,parts[4]);}
        else if(step==='batches'){const module=await import('/static/batch-workspace.js');if(child.isCurrent())await module.renderBatches(child,product,parts[4]);}
        else if(step==='sound'||step==='captions'){const module=await import('/static/finishing-workspace.js');if(child.isCurrent())await module.mountFinishing(child,product,parts[4],step==='sound'?'sound':'captions');}
        else{const module=await import('/static/production-workspace.js');if(child.isCurrent())await module.renderProduction(child,product,parts[4],{view:step});}
      }catch(error){if(child.isCurrent()){child.root.innerHTML=`<section class="panel"><h2>这一步暂时无法读取</h2><p class="error-text" role="alert">${esc(error.message)}</p><button data-workflow-retry>重新读取这一步</button></section>`;child.root.querySelector('[data-workflow-retry]').onclick=()=>navigate(route);}}
      return;
    }
    if(parts[3]==='extract'&&(parts.length===4||parts.length===5)){
      if(!params.has('production'))rememberWorkflowContext({productId:product.product_id,productName:product.name,productionId:null});
      const intake=await import('/static/framework-extract.js');
      const child=params.has('production')?mountWorkflow(ctx,product,params.get('production'),params.get('step')==='copy'?'copy':'reference'):ctx;
      if(alive())await intake.renderExtract(child,product,parts[4]||null);
      return;
    }
    if((parts[3]==='new'&&parts.length===4)||(parts[3]==='edit'&&parts.length===5)){
      if(!params.has('production'))rememberWorkflowContext({productId:product.product_id,productName:product.name,productionId:null});
      const editor=await import('/static/framework-editor.js');
      const child=params.has('production')?mountWorkflow(ctx,product,params.get('production'),'copy'):ctx;
      if(alive())await editor.renderEditor(child,product,parts[3]==='edit'?parts[4]:null);
      return;
    }
    if(parts.length===3){
      const offset=Number(params.get('offset')||0);
      if(!Number.isInteger(offset)||offset<0)throw new Error('框架页码无效');
      const catalog=await api('/integrations/frameworks?'+new URLSearchParams({source_product_id:product.product_id,offset,limit:20}));
      paint(crumb(product,'框架库')+hero(product)+notice(source)+tabs(product)+
        `<div class="panel-head"><h2>产品框架库</h2><div class="actions"><small>共 ${catalog.total} 套 · 已审核 ${product.approved_framework_count} 套</small>${button('从视频提取框架',sourceRoute(product.product_id)+'/extract',true)}${button('手动新增框架',sourceRoute(product.product_id)+'/new')}</div></div>`+
        (catalog.items.length?catalog.items.map(f=>`<article class="framework-entry"><div><div class="tag-list">${badge(f.review_status)}<span class="badge">${f.requirement_count} 段分镜要求</span></div><h2>${esc(f.name)}</h2><p class="muted">查看中泰文案、参考时码和画面要求，再浏览同产品素材。</p></div><div class="actions" data-framework-workflow="${esc(f.framework_id)}" data-framework-revision="${esc(f.revision)}">${button('查看框架与分镜 →',frameworkRoute(product.product_id,f.framework_id,f.revision))}</div></article>`).join(''):
          `<div class="product-empty">${empty('这个产品还没有框架','点击上方“新增框架”，录入文案和分镜要求，保存后会出现在这里。',button('先查看同产品素材',sourceRoute(product.product_id)+'/materials'))}</div>`)+
        `<div class="pagination"><small>第 ${catalog.total?Math.floor(offset/20)+1:0} / ${Math.ceil(catalog.total/20)} 页</small><div class="actions">${offset?button('上一页',sourceRoute(product.product_id)+'?offset='+(offset-20)):''}${offset+20<catalog.total?button('下一页',sourceRoute(product.product_id)+'?offset='+(offset+20)):''}</div></div>`);
      if(alive()){
        const outcomes=await Promise.allSettled([api('/browser/production?product_id='+encode(product.product_id)),api('/browser/intake?product_id='+encode(product.product_id))]);
        if(alive()){
          const sections=outcomes.map((outcome,i)=>outcome.status==='fulfilled'?outcome.value.items.map(item=>`<article class="framework-entry"><div><h3>${esc(item.name||item.title||'视频文案')}</h3><p>${esc(item.message||item.stage||item.status||'已保存提取记录')}</p></div><div class="actions">${button(i?'继续文案整理':'查看制作路径',i?sourceRoute(product.product_id)+'/extract/'+encode(item.id):workflowRoute(product,item.id,'path'),!i)}${i?'':button('角色音色',workflowRoute(product,item.id,'voices'))}</div></article>`).join(''):`<p class="error-text">${i?'文案':'制作'}进度读取失败，请重试；已保存记录仍保留。</p>`).join('');
          root.insertAdjacentHTML('beforeend','<section class="panel"><h2>视频工作流与文案进度</h2>'+ (sections||'<p>尚无提取或制作记录。</p>')+'</section>');wire();
          if(outcomes[0].status==='fulfilled')for(const entry of root.querySelectorAll('[data-framework-workflow]')){
            const production=outcomes[0].value.items.find(item=>item.saved?.framework_id===entry.dataset.frameworkWorkflow&&item.saved?.revision===entry.dataset.frameworkRevision);
            if(production){entry.insertAdjacentHTML('afterbegin',button('查看制作路径 →',workflowRoute(product,production.id,'path'),true));wire();}
          }
        }
      }
      if(alive())try{const success=JSON.parse(sessionStorage.getItem('framework-editor-success')||'null');if(success?.product===product.product_id){root.insertAdjacentHTML('afterbegin',`<div class="notice" role="status">“${esc(success.name)}”已保存到工作台，可从下方框架库打开并继续编辑。</div>`);sessionStorage.removeItem('framework-editor-success');}}catch{}
      return;
    }
    if(parts[3]==='framework'&&parts.length===6){
      rememberWorkflowContext({productId:product.product_id,productName:product.name,productionId:null});
      const result=await api('/browser/framework?'+new URLSearchParams({source_product_id:product.product_id,framework_id:parts[4],revision:parts[5]}));
      const framework=result.framework;
      const toMaterials=req=>sourceRoute(product.product_id)+'/materials?'+new URLSearchParams({framework_id:framework.framework_id,revision:framework.revision,...(req?{requirement_id:req}:{})});
      paint(crumb(product,'框架与分镜')+hero(product)+notice(framework)+
        `<div class="page-head"><div><div class="tag-list">${badge(framework.review_status)}<span class="badge">${esc(framework.declared_version||'版本待标注')}</span>${!framework.is_current?'<span class="badge warning">历史版本</span>':''}</div><h2>${esc(framework.name)}</h2><p>共 ${framework.requirements.length} 段 · 查看要求不等于执行切割</p></div><div class="actions">${button('查看同产品素材',toMaterials())}</div></div>`+
        (!result.material?'<div class="notice">这个框架产品尚未确认素材库关联。可以浏览要求；素材页会说明缺口，不会混入其他产品镜头。</div>':'')+
        `<div class="requirements">${framework.requirements.map((r,index)=>`<article class="requirement" id="requirement-${esc(r.requirement_id)}"><header><h2><span class="requirement-number">${String(index+1).padStart(2,'0')}</span>${esc(r.role||'结构作用待补充')}</h2><span class="badge ${r.confirmed?'approved':'pending'}">${r.confirmed?'要求已确认':'要求待确认'}</span></header><div class="script-pair"><section><h3>中文口播</h3><p>${esc(r.script_zh||'中文文案待补充')}</p></section><section><h3>泰文口播</h3><p lang="th">${esc(r.script_th||'泰文文案待补充')}</p></section></div><div class="visual-requirements"><section><h3>需要的素材画面</h3><p>${esc(r.material_description||'素材要求待补充')}</p></section><section><h3>动作完整性</h3><p>${esc(r.completeness||'尚未确认动作起止要求')}</p></section><section><h3>参考画面与替换建议</h3><p>${esc(r.visual_description||'参考画面待补充')}<br>${esc(r.replacement_description||'替换建议待补充')}</p></section><section><h3>参考时间</h3><p>${esc(r.reference.start??'?')}–${esc(r.reference.end??'?')} 秒 · ${r.reference.status==='verified'?'已核准':'未核准，仅供参考'}</p></section></div><details><summary>原文、剪辑提示与详细条件</summary><p>${esc(r.script_original||'原文待补充')}</p><p>${esc(r.edit_notes||'剪辑提示待补充')}</p><p>必须包含：${esc(r.must_include.join('；')||'未指定')}<br>排除：${esc(r.must_exclude.join('；')||'未指定')}</p></details>${button('查看这一段的同产品素材 →',toMaterials(r.requirement_id),true)}</article>`).join('')||empty('尚无分镜要求','请先在框架模块补充真实分段资料。')}</div>`+
        `<div class="editor-footer">${button('编辑框架',sourceRoute(product.product_id)+'/edit/'+encode(framework.framework_id),true)}${framework.source_kind==='workbench'?button('查看版本记录',sourceRoute(product.product_id)+'/history/'+encode(framework.framework_id)):''}</div><details class="product-meta"><summary>来源与固定版本</summary><p>产品记录：${esc(product.product_id)}<br>框架记录：${esc(framework.framework_id)}<br>固定版本：${esc(framework.revision)}</p></details>`);
      try{const jobs=await api('/browser/production?product_id='+encode(product.product_id));if(alive()){const job=jobs.items.find(item=>item.saved?.framework_id===framework.framework_id&&item.saved?.revision===framework.revision);if(job){rememberWorkflowContext({productId:product.product_id,productName:product.name,productionId:job.id,frameworkName:job.name||framework.name});root.querySelector('.editor-footer').insertAdjacentHTML('afterbegin',button('查看制作路径 →',workflowRoute(product,job.id,'path'),true));wire();}}}catch(error){if(alive())root.querySelector('.editor-footer').insertAdjacentHTML('beforeend',`<p class="error-text">制作记录读取失败：${esc(error.message)}</p>`);}
      return;
    }
    if(parts[3]==='materials'&&parts.length===4){
      let framework=null,requirement=null;
      if(params.has('framework_id')||params.has('revision')){
        const result=await api('/browser/framework?'+new URLSearchParams({source_product_id:product.product_id,framework_id:params.get('framework_id')||'',revision:params.get('revision')||''}));
        framework=result.framework;requirement=framework.requirements.find(r=>r.requirement_id===params.get('requirement_id'));
        if(params.has('requirement_id')&&!requirement)throw new Error('当前框架没有这一段分镜要求');
      }
      await showMaterials(product,product.material,framework,requirement,crumb(product,'素材预览')+hero(product)+notice(source)+tabs(product));return;
    }
    throw new Error('页面路径无效');
  }catch(error){paint(head('PRODUCT WORKSPACE','暂时无法读取这一步',esc(error.message))+button('返回产品工作台','products')+button('重新读取',route));}

  async function showMaterials(product,material,framework,requirement,prefix){
    const returnTo=framework?frameworkRoute(product.product_id,framework.framework_id,framework.revision):product.product_id?sourceRoute(product.product_id):'products';
    const production=params.get('production');
    const productionBack=production&&/^[A-Za-z0-9_-]{1,160}$/.test(production)?sourceRoute(product.product_id)+'/production/'+encode(production)+'/materials':null;
    const context=productionBack?`<div class="product-material-context">${button('返回当前框架选材',productionBack)}<span>产品库共用，返回后继续当前分段。</span></div>`:framework?`<div class="product-material-context"><strong>${esc(framework.name)}${requirement?' / '+esc(requirement.role):''}</strong><p>${esc(requirement?.material_description||'浏览此产品素材；尚未执行自动匹配。')}</p>${button('返回框架与分镜',returnTo)}</div>`:'';
    if(!material){paint(prefix+context+`<div class="product-empty">${empty('尚未确认同产品素材库','需要负责人先核对这个产品与已有素材产品的归属。名称相同不能自动合并，也不会显示其他产品镜头。',button('查看产品与已有素材','products'))}</div><section class="panel"><h2>关联本产品的共用素材库</h2><p>关联一次，同产品的所有框架共用；不会重新切分已有素材。</p><form id="product-material-associate"><label>已有素材产品<select name="product" required><option value="">正在读取…</option></select></label><button type="submit">确认归属并关联</button><p role="status" id="product-material-message"></p></form></section>`);
      const locals=await api('/products');if(!alive())return;const form=root.querySelector('#product-material-associate');
      form.elements.product.innerHTML='<option value="">请选择素材产品</option>'+locals.map(p=>`<option value="${esc(p.id)}">${esc(p.name)}</option>`).join('');
      form.onsubmit=async e=>{e.preventDefault();const local=locals.find(p=>p.id===form.elements.product.value);if(!local)return;const submit=form.querySelector('button');submit.disabled=true;try{await api('/integrations/product-material','POST',{source_product_id:product.product_id,material_product_id:local.id,expected_material_revision:local.revision,mapping_confirmed:true,evidence:'用户在产品共用素材库明确确认归属'});go(route);}catch(error){form.querySelector('[role=status]').textContent=error.message;}finally{if(submit.isConnected)submit.disabled=false;}};return;}
    const offset=Number(params.get('offset')||0),category=params.get('category')||'',q=params.get('q')||'',status=params.get('status')||'all';
    if(!Number.isInteger(offset)||offset<0)throw new Error('素材页码无效');
    const data=await api('/assets?'+new URLSearchParams({product_id:material.id,offset,limit:100,category,q,status}));
    // Both entrances share the same review component and persisted labels.
    if(!Object.values(material.counts||{}).some(Number)){
      const evaluation=await api('/products/'+encode(material.id)+'/evaluation');
      if(evaluation.samples?.length){
        if(!paint(context+`<div class="panel-head"><h1>${esc(product.name)} · 共用素材库</h1><div class="actions"><button id="product-material-import">导入本产品素材</button><button id="product-material-review">在素材中心继续审核</button></div></div><p class="muted">本产品所有框架共用。当前展示已分类的抽样镜头；正式入库镜头为 0。</p><section id="product-material-evaluation"></section>`))return;
        root.querySelector('#product-material-import').onclick=()=>ctx.openMaterialProduct?.('import',material.id,route);
        root.querySelector('#product-material-review').onclick=()=>ctx.openMaterialProduct?.('review',material.id,route);
        const {mountEvaluation}=await import('./material-evaluation.js');
        if(alive())await mountEvaluation(ctx,root.querySelector('#product-material-evaluation'),material,true,evaluation);return;
      }
    }
    if(!paint(prefix+context+`<div class="actions"><button id="product-material-import">导入本产品素材</button><button id="product-material-review">审核本产品素材</button></div><p class="muted">素材属于 ${esc(product.name)}，同产品的所有框架共用。鼠标停留静音预览，点击查看；浏览不会提交审核。</p><div class="panel-head"><h2>同产品素材预览</h2><small>${data.total} 个镜头 · 仅浏览，不提交审核</small></div><form id="browser-material-filter" class="product-browser-toolbar"><input name="q" placeholder="搜索来源、分类或标签" aria-label="搜索同产品素材" value="${esc(q)}"><select name="category" aria-label="素材分类"><option value="">全部分类</option>${material.categories.map(c=>`<option ${category===c?'selected':''}>${esc(c)}</option>`).join('')}</select><select name="status" aria-label="素材审核状态">${[['all','全部状态'],['approved','人工通过'],['pending','待审核'],['rejected','已拒绝']].map(([key,label])=>`<option value="${key}" ${key===status?'selected':''}>${label}</option>`).join('')}</select><button type="submit">筛选</button></form>`+
      `<div class="asset-grid product-material-grid">${data.items.map((a,index)=>`<article class="asset-card"><button class="poster" data-hover-src="${esc(a.video_url)}" data-browser-preview="${index}" aria-label="预览${esc(a.category)}"><img src="${esc(a.thumbnail_url)}" alt="${esc(a.category)}代表帧" loading="lazy"><span class="duration">${a.actual_duration.toFixed(2)}s</span></button><div class="asset-body"><h3>${esc(a.category)}</h3><div class="tag-list">${badge(a.status)}${a.quality!=='ok'?'<span class="badge warning">质量异常</span>':''}</div><p class="product-meta">${esc(a.source_name)} · ${a.start.toFixed(1)}–${a.end.toFixed(1)}秒</p><button type="button" data-browser-preview="${index}">${icon('play')}预览镜头</button></div></article>`).join('')}</div>`+
      (!data.items.length?empty('没有符合条件的素材','请调整筛选条件，或先为这个产品补充素材。'):'')+
      `<div class="pagination"><small>第 ${data.total?Math.floor(offset/100)+1:0} / ${Math.ceil(data.total/100)} 页 · 每页100条</small><div class="actions"><button id="browser-assets-prev" ${offset===0?'disabled':''}>上一页</button><button id="browser-assets-next" ${offset+100>=data.total?'disabled':''}>下一页</button></div></div>`))return;
    root.querySelector('#product-material-import').onclick=()=>ctx.openMaterialProduct?.('import',material.id,route);
    root.querySelector('#product-material-review').onclick=()=>ctx.openMaterialProduct?.('review',material.id,route);
    const evaluationHost=document.createElement('section');evaluationHost.id='product-material-evaluation';root.append(evaluationHost);
    import('./material-evaluation.js').then(m=>{if(alive())m.mountEvaluation(ctx,evaluationHost,material,params.has('audit'));}).catch(error=>{if(alive())evaluationHost.textContent='抽样验证暂不可用：'+error.message;});
    const navigatePage=(next,filters)=>{const p=new URLSearchParams(query);p.set('offset',next);if(filters)for(const [k,v]of filters)p.set(k,v);go(pathname+'?'+p);};
    root.querySelector('#browser-material-filter').onsubmit=e=>{e.preventDefault();navigatePage(0,new FormData(e.currentTarget));};
    root.querySelector('#browser-assets-prev').onclick=()=>navigatePage(Math.max(0,offset-100));
    root.querySelector('#browser-assets-next').onclick=()=>navigatePage(offset+100);
    root.querySelectorAll('[data-browser-preview]').forEach(el=>el.onclick=()=>{
      const a=data.items[Number(el.dataset.browserPreview)];
      ctx.openDialog('同产品镜头预览',`<div class="product-material-grid"><video controls autoplay preload="metadata" src="${esc(a.video_url)}"></video><h3>${esc(a.category)}</h3><p>${esc(a.source_name)} · ${a.start.toFixed(2)}–${a.end.toFixed(2)}秒</p><div class="tag-list">${badge(a.status)}${a.quality!=='ok'?'<span class="badge warning">质量异常</span>':''}</div><p class="muted">当前仅预览素材，尚未认定它满足这段框架要求。</p></div>`);
    });
  }
}

async function loadProducts(api){
  let result=null,items=[],offset=0;
  do{
    const page=await api('/browser/products?'+new URLSearchParams({offset,limit:100}));
    if(result&&(page.total!==result.total||page.source_updated_at!==result.source_updated_at))throw new Error('产品目录在读取时发生变化，请重新读取');
    if(!result)result=page;items.push(...page.items);offset+=page.items.length;
    if(page.items.length===0&&offset<result.total)throw new Error('产品目录分页不完整');
  }while(offset<result.total);
  if(new Set(items.map(p=>p.product_id)).size!==items.length)throw new Error('产品目录包含重复记录');
  return {...result,items};
}
