import {rememberWorkflowContext,getWorkflowContext,getWorkflowView,saveWorkflowView} from './workflow-context.js';
const encode=encodeURIComponent;
export const workflowSteps=[
  ['reference','原片与框架','核对原片与提取记录'],['copy','中泰文案','查看并编辑框架文案'],
  ['voices','角色音色','安排角色、对照试听'],['audio','口播与字幕','生成或导入真实口播'],
  ['master','框架母版','对照音画与分镜时轴'],['policy','保留与替换','设置剧情与素材范围'],
  ['materials','分镜素材','补充、匹配与审核镜头'],['sound','配乐与音效','选择配乐与安排音效'],['captions','字幕与贴图','整理字幕与商品包装'],['batches','批量成片','生成组合、检查与导出']
];
export const workflowRoute=(product,id,step='master')=>'products/source/'+encode(product.product_id)+'/production/'+encode(id)+'/'+step;

function masterCoverage(master,summary){
  let gapSlots=summary.gap_slots,pictureStale=Boolean(master.picture_plan?.stale),pictureInvalid=false;
  for(const slot of master.slots||[]){
    const plan=slot.picture_plan;
    if(!plan)continue;
    if(plan.stale||plan.status==='stale'){pictureStale=true;continue;}
    if(plan.status!=='assigned')continue;
    const segments=plan.segments,start=slot.master_start_sample,end=slot.master_end_sample;
    let cursor=start,hasGap=false;
    const valid=plan.applied===true&&Number.isInteger(start)&&Number.isInteger(end)&&end>start&&Array.isArray(segments)&&segments.length>0&&segments.every(segment=>{
      if(!['asset','reference','gap'].includes(segment.kind)||!Number.isInteger(segment.start_sample)||!Number.isInteger(segment.end_sample)||segment.start_sample!==cursor||segment.end_sample<=cursor||segment.end_sample>end)return false;
      cursor=segment.end_sample;hasGap||=segment.kind==='gap';return true;
    })&&cursor===end;
    if(!valid){pictureInvalid=true;continue;}
    const previousGap=slot.master_gap_duration??slot.gap_duration;
    if(Number.isInteger(gapSlots)&&typeof previousGap==='number'&&Number.isFinite(previousGap))gapSlots+=Number(hasGap)-Number(previousGap>1e-7);
  }
  return {gapSlots:Number.isInteger(gapSlots)?Math.max(0,gapSlots):gapSlots,pictureStale,pictureInvalid};
}

function unadoptedAlignmentPlan(master){
  const plan=master.alignment?.plan;
  if(master.alignment?.applied||!plan||plan.version!=='anchored-master-alignment-v2'||plan.stale||plan.status==='stale'||
      !master.audio_signature||!master.document_digest||plan.source_signature!==master.audio_signature||plan.document_digest!==master.document_digest||
      !plan.reference||!master.reference||['intake_id','sha256','duration'].some(key=>plan.reference[key]!==master.reference[key])||
      !Array.isArray(plan.slots)||!plan.slots.length||plan.slots.some(row=>!row||!Number.isFinite(row.picture_speed)||row.picture_speed<.8||row.picture_speed>1||!Number.isFinite(row.gap_seconds)||row.gap_seconds<0))return null;
  return plan;
}

export function workflowStatuses(data){
  const state=data.production,audio=data.audio,material=data.materials,master=data.master,batch=data.batch,render=data.render;
  const states=Object.fromEntries(workflowSteps.map(([key])=>[key,{label:'正在读取',tone:'loading'}]));
  const set=(key,label,tone='pending')=>states[key]={label,tone};
  set('sound','打开配置查看');set('captions','打开配置查看');
  if(state){
    set('reference',state.reference?'原片可对照':'尚无原片',state.reference?'available':'pending');
    const rows=state.segments||[],complete=rows.filter(s=>s.zh?.trim()&&s.th?.trim()).length;
    set('copy',state.saved?`${complete}/${rows.length} 段双语已保存`:state.stage==='save_failed'?'保存失败':'尚未保存',state.saved&&complete===rows.length&&rows.length?'available':state.stage==='save_failed'?'error':'pending');
    const voices=Object.values(state.voices||{}),chosen=voices.filter(v=>typeof v==='string'&&v.trim()).length;
    set('voices',`${chosen}/${voices.length} 角色已安排`,chosen===voices.length&&voices.length?'available':'pending');
    if(state.stage==='generating')set('audio',`生成中 ${state.completed_segments||0}/${rows.length}`,'loading');
  }
  if(audio&&state?.stage!=='generating')set('audio',audio.ready?`${Number(audio.duration).toFixed(2)} 秒 · 待试听`:'口播尚未就绪',audio.ready?'available':state?.stage==='failed'?'error':'pending');
  if(material){const summary=material.summary;set('materials',Number.isInteger(summary?.total)&&Number.isInteger(summary?.with_candidates)?`${summary.with_candidates}/${summary.total} 段有候选 · 待核对`:'素材状态待核对');}
  if(master){
    const summary=master.master_summary??master.summary??{};
    const coverage=masterCoverage(master,summary);
    const reviewPlan=unadoptedAlignmentPlan(master);
    const playback=master.master_audio??master.audio;
    const structureStale=Boolean(master.master_structure?.stale);
    const counts=Array.isArray(master.slots)?master.slots.reduce((result,slot)=>{if(slot.mode in result)result[slot.mode]++;return result;},{locked:0,replaceable:0,review:0}):{locked:summary.locked||0,replaceable:summary.replaceable||0,review:summary.review||0};
    if(structureStale)set('master','母版结构已过期 · 待核对','error');
    else if(coverage.pictureStale)set('master','母版画面计划已过期 · 待核对','error');
    else if(coverage.pictureInvalid)set('master','母版画面计划不可用 · 待核对','error');
    else if(reviewPlan)set('master',`对齐预案：${reviewPlan.slots.filter(row=>row.status==='red').length}段仍需调整 · ${reviewPlan.slots.filter(row=>row.review_status==='confirmed').length}/${reviewPlan.slots.length}已确认`);
    else set('master',!playback?.ready?(master.audio?.ready?'母版时轴待重建':'等待真实口播'):coverage.gapSlots?`${coverage.gapSlots} 段画面覆盖有缺口`:'母版可对照 · 待核对');
    const hasSavedPolicy=Boolean(master.policy?.saved||master.master_structure?.saved&&(counts.locked||counts.replaceable));
    if(structureStale)set('policy','母版结构已过期 · 保留范围待核对','error');
    else if(master.policy?.stale)set('policy','策略已过期 · 待核对','error');
    else if(hasSavedPolicy)set('policy',`${counts.locked} 段锁定 · ${counts.replaceable} 段替换${counts.review?' · '+counts.review+' 段待确认':''}`,counts.review?'pending':'available');
    else set('policy','尚未保存策略');
  }
  if(data.history){
    if(!data.history.items?.length)set('batches','尚无有声批次');
    else if(batch)set('batches',batch.stale?'历史批次已过期':render?.status==='ready'?`${render.outputs?.length||0} 条检查片 · 待核对`:`${batch.actual_count||0} 套组合 · 待检查`,batch.stale?'pending':'available');
  }
  for(const [name,error]of Object.entries(data.errors||{})){
    const keys={production:['reference','copy','voices'],audio:['audio'],materials:['materials'],master:['master','policy'],history:['batches'],batch:['batches'],render:['batches']}[name]||[];
    for(const key of keys)set(key,'读取失败 · 可重试','error');
  }
  return states;
}

export function mountWorkflow(ctx,product,id,step='master'){
  const previous=getWorkflowContext(product.product_id);
  rememberWorkflowContext({productId:product.product_id,productName:product.name,productionId:id,frameworkName:previous?.productionId===id?previous.frameworkName:''});
  if(!document.querySelector('link[data-workflow-style]')){
    const style=document.createElement('link');style.rel='stylesheet';style.href='/static/workflow-shell.css';style.dataset.workflowStyle='';document.head.append(style);
  }
  const {root,esc,navigate,api}=ctx,base='/browser/production/'+encode(id),query='?product_id='+encode(product.product_id);
  const data={errors:{}},active=()=>ctx.isCurrent()&&root.isConnected,reads=new Map();
  const read=path=>{if(!reads.has(path)){const request=api(path).finally(()=>reads.delete(path));reads.set(path,request);}return reads.get(path);};
  const tabs=['reference','copy'].includes(step)?[['copy','中泰文案'],['reference','原片对照']]:['voices','audio'].includes(step)?[['voices','角色与音色'],['audio','分段口播']]:['master','policy','materials'].includes(step)?[['master','母版时间轴'],['policy','保留与替换'],['materials','分镜素材']]:[];
  root.innerHTML=`<section class="workflow-shell"><div class="workflow-path-entry"><button data-framework-path-entry>← 查看完整框架制作路径</button></div><header class="workflow-header"><div><p class="eyebrow">${esc(product.name)}</p><h1 data-workflow-name>正在读取当前框架…</h1><p class="workflow-current-state" data-workflow-current-state role="status"></p></div><details class="workflow-more"><summary>更多</summary><div class="workflow-more-menu"><button data-workflow-back>返回产品框架库</button><button data-workflow-refresh>刷新制作状态</button><button data-workflow-history hidden>历史与恢复</button><details><summary>全部制作状态</summary><div data-workflow-status-list></div></details></div></details></header>${tabs.length?`<nav class="tabs workflow-local-tabs" aria-label="当前工作区">${tabs.map(([key,label])=>`<button data-workflow-step="${key}" class="${step===key?'active':''}" ${step===key?'aria-current="page"':''}>${label}</button>`).join('')}</nav>`:''}<p class="workflow-feedback" data-workflow-feedback role="status" hidden></p><div class="workflow-layout"><div class="workflow-content" data-workflow-content><div class="panel" role="status">正在打开这一步…</div></div></div></section>`;
  const content=root.querySelector('[data-workflow-content]'),feedback=root.querySelector('[data-workflow-feedback]');
  const alive=()=>active()&&content.isConnected;
  let running=null,pending=false;
  function draw(){
    if(!alive())return;
    const statuses=workflowStatuses(data);
    root.querySelector('[data-workflow-name]').textContent=data.production?.name||'当前框架';
    const current=root.querySelector('[data-workflow-current-state]');current.textContent=statuses[step]?.label||'';current.className='workflow-current-state workflow-state '+(statuses[step]?.tone||'pending');
    root.querySelector('[data-workflow-status-list]').innerHTML=workflowSteps.map(([key,label])=>`<p><strong>${label}</strong><span class="workflow-state ${statuses[key].tone}">${esc(statuses[key].label)}</span></p>`).join('');
    if(data.production){rememberWorkflowContext({productId:product.product_id,productName:product.name,productionId:id,frameworkName:data.production.name});}
    const history=root.querySelector('[data-workflow-history]');history.hidden=!data.production?.saved?.framework_id;
    if(!history.hidden)history.onclick=()=>navigate('products/source/'+encode(product.product_id)+'/history/'+encode(data.production.saved.framework_id));
    root.querySelectorAll('[data-workflow-step]').forEach(button=>button.onclick=()=>navigate(workflowRoute(product,id,button.dataset.workflowStep)));
    const errors=Object.entries(data.errors);feedback.hidden=!errors.length;feedback.textContent=errors.length?errors.map(([name,error])=>({production:'制作记录',audio:'口播时轴',materials:'素材安排',master:'母版',history:'批次历史',batch:'有声组合',render:'导出状态'}[name]||name)+'：'+error).join('；'):'';
  }
  async function refresh(){
    if(!alive())return;
    if(running){pending=true;return running;}
    const button=root.querySelector('[data-workflow-refresh]');button.disabled=true;
    running=(async()=>{
      const names=['production','materials','master','history'];
      const paths=[base+query,base+'/materials'+query,base+'/master'+query,base+'/voiced-batches'+query];
      const outcomes=await Promise.allSettled(paths.map(read));
      if(!alive())return;
      data.errors={};data.batch=null;data.render=null;
      outcomes.forEach((result,index)=>{if(result.status==='fulfilled')data[names[index]]=result.value;else{data[names[index]]=null;data.errors[names[index]]=result.reason?.message||'无法读取';}});data.audio=data.master?.audio||null;if(data.errors.master)data.errors.audio=data.errors.master;draw();
      const latest=data.history?.items?.[0];
      if(latest){
        const batchPath=base+'/voiced-batches/'+encode(latest.id);
        const details=await Promise.allSettled([read(batchPath+query),read(batchPath+'/render'+query)]);
        if(!alive())return;
        details.forEach((result,index)=>{const name=index?'render':'batch';if(result.status==='fulfilled')data[name]=result.value;else data.errors[name]=result.reason?.message||'无法读取';});draw();
      }
    })().catch(error=>{if(alive())feedback.textContent='状态读取失败：'+error.message;}).finally(()=>{running=null;if(alive())button.disabled=false;if(pending&&alive()){pending=false;refresh();}});
    return running;
  }
  root.querySelector('[data-framework-path-entry]').onclick=()=>navigate(workflowRoute(product,id,'path'));
  root.querySelector('[data-workflow-back]').onclick=()=>navigate('products/source/'+encode(product.product_id));
  root.querySelector('[data-workflow-refresh]').onclick=()=>refresh();draw();refresh();
  const childApi=async(path,method,...args)=>{
    const result=await (!method||method==='GET'?read(path):api(path,method,...args));
    if(alive()){
      const key=path===base+query?'production':path===base+'/audio/timeline'+query?'audio':path===base+'/materials'+query?'materials':path===base+'/master'+query?'master':null;
      if(key){data[key]=result;delete data.errors[key];if(key==='master'){data.audio=result.audio;delete data.errors.audio;}draw();}
      if(method&&method!=='GET')refresh();
    }
    return result;
  };
  return {...ctx,root:content,api:childApi,isCurrent:alive,workflow:{refresh,data,context:()=>getWorkflowContext(product.product_id),view:()=>getWorkflowView(product.product_id,id),updateView:patch=>saveWorkflowView(product.product_id,id,patch),route:key=>workflowRoute(product,id,key)}};
}

export async function renderWorkflowRecord(ctx,product,id,view){
  const {root,api,esc,navigate,isCurrent}=ctx,query='?product_id='+encode(product.product_id);
  const state=await api('/browser/production/'+encode(id)+query);if(!isCurrent())return;
  const reference=state.reference,back='products/source/'+encode(product.product_id),rows=state.segments||[];
  if(view==='copy'){
    if(reference?.intake_id){const module=await import('./framework-extract.js');if(isCurrent())await module.renderExtract(ctx,product,reference.intake_id);return;}
    if(state.saved?.framework_id){const module=await import('./framework-editor.js');if(isCurrent())await module.renderEditor(ctx,product,state.saved.framework_id);return;}
  }
  const link=reference?back+'/extract/'+encode(reference.intake_id)+'?production='+encode(id)+'&step='+view:view==='copy'&&state.saved?.framework_id?back+'/edit/'+encode(state.saved.framework_id)+'?production='+encode(id):null;
  root.innerHTML=`<div class="page-head"><div><h2>${view==='reference'?'原片与提取记录':'中泰文案'}</h2><p>${esc(state.name)} · ${rows.length} 段</p></div>${link?`<button class="primary" data-record-edit>${view==='reference'?'打开原片提取记录':reference?'打开原文与三列文案编辑':'编辑框架文案'}</button>`:''}</div>${view==='reference'?`<section class="panel">${reference?`<video class="workflow-reference-video" controls playsinline preload="metadata" src="/api/browser/intake/${encode(reference.intake_id)}/media${query}"></video><p class="muted">原片保持原始时长；段落参考时间与新口播时轴分别核对。</p>`:'<p>此制作记录尚未关联原片。可从产品框架库导入视频并提取。</p>'}</section>`:`<div class="notice">${state.saved?'下方为已保存的中泰制作稿摘要。原文、中文理解稿与泰文编辑沿用原提取记录；请打开上方编辑入口完整核对。修改并保存后，下游口播和母版需按对应版本重新核对。':'框架尚未保存成功，请先处理保存状态。'}</div>`}<div class="workflow-script-list">${rows.map((row,index)=>`<article class="panel"><div class="panel-head"><h3>S${String(index+1).padStart(3,'0')} · ${esc(row.speaker||'旁白')}</h3><span class="badge">${esc(row.role||'作用待补充')}</span></div>${view==='reference'?`<p class="muted">原片参考：${row.start==null?'未填写':Number(row.start).toFixed(2)}–${row.end==null?'未填写':Number(row.end).toFixed(2)} 秒</p>`:''}<div class="script-pair"><section><h3>中文</h3><p>${esc(row.zh||'待补充')}</p></section><section><h3>泰文</h3><p lang="th">${esc(row.th||'待补充')}</p></section></div></article>`).join('')}</div>`;
  const button=root.querySelector('[data-record-edit]');if(button)button.onclick=()=>navigate(link);
}
