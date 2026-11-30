import {playRange} from './range-player.js';

const emptyObservation=()=>({purpose:'unknown',object:'',action:'',status:'needs_review',evidence:''});
const entry=(view,target,id)=>(target==='slot'?view?.slots:view?.assets)?.find(item=>item.id===id);
const key=(target,id)=>target+':'+id;
const eligibleAsset=item=>item?.status==='approved'&&item.quality==='ok'&&item.available===true;

export function usageSuggestion(view,target,id){
  const item=entry(view,target,id),suggestion=item?.usage_suggestion;
  if(!suggestion||suggestion.source!==(target==='slot'?'framework_requirement':'approved_category'))return null;
  if(target==='asset'&&!eligibleAsset(item))return null;
  const fields=suggestion.fields;
  if(!fields||(view.purposes||[]).every(p=>p.value!==fields.purpose)||fields.purpose==='unknown')return null;
  if(typeof fields.object!=='string'||typeof fields.action!=='string'||fields.object.length>100||fields.action.length>100)return null;
  return {purpose:fields.purpose,object:fields.object.trim(),action:fields.action.trim(),status:'needs_review',evidence:''};
}

export function reviewTargets(view,slotId){
  const ids=new Set(entry(view,'slot',slotId)?.review_candidates||[]);
  return (view?.assets||[]).filter(item=>ids.has(item.id)&&eligibleAsset(item));
}

export function copySlotRequirements(view,slotId){
  const source=entry(view,'slot',slotId)?.observation;
  if(!source)throw new Error('请先保存当前分镜的原片用途，再沿用其对象和动作。');
  return {purpose:source.purpose,object:source.object,action:source.action,status:'needs_review',evidence:''};
}

// This request never carries product identity, source timing or a claimed AI review.
// The server resolves those fields and verifies both evidence revisions.
export function usageRequest(view,target,id,value,confirmed=false){
  if(!view?.writable)throw new Error(view?.message||'当前用途记录只读，不能保存。');
  if(!['slot','asset'].includes(target))throw new Error('核对目标无效。');
  const item=entry(view,target,id);
  if(!item)throw new Error('核对目标不存在，请刷新记录。');
  if(target==='asset'&&!item.available)throw new Error('素材文件不可用，请先恢复文件。');
  const observation={};
  for(const field of ['purpose','object','action','status','evidence'])observation[field]=String(value[field]??'').trim();
  if(!(view.purposes||[]).some(item=>item.value===observation.purpose))throw new Error('请选择有效的画面用途。');
  if(!['observed','needs_review'].includes(observation.status))throw new Error('请选择核对状态。');
  if(!observation.object||observation.object.length>100)throw new Error('请填写画面对象，最多100字。');
  if(!observation.action||observation.action.length>100)throw new Error('请填写画面动作，最多100字。');
  if(!observation.evidence||observation.evidence.length>2000)throw new Error('请填写实际观察说明，最多2000字。');
  if(observation.status==='observed'){
    if(observation.purpose==='unknown')throw new Error('用途待核对时不能保存为已核对。');
    if(!confirmed)throw new Error('请完整查看画面并确认以上用途，再保存为已核对。');
  }
  const body={target,id,context_digest:view.context_digest,expected_slot_signature:view.slot_signature,
    expected_asset_signature:view.asset_signature,material_revision:view.material_revision,observation};
  if(target==='asset'){body.asset_revision=item.revision;body.asset_sha256=item.sha256;}
  return body;
}

// Kept outside the DOM so ordinary plan redraws cannot discard purpose drafts.
export function usageState(api,url){
  let view=null,busy=false,blocked=false,version=0;
  const drafts=new Map();
  function draft(target,id){
    return drafts.get(key(target,id))||{value:{...emptyObservation(),...(entry(view,target,id)?.observation||usageSuggestion(view,target,id)||{})},confirmed:false,version:0};
  }
  return {
    get view(){return view;},get busy(){return busy;},get blocked(){return blocked;},
    draft,isDirty:()=>drafts.size>0,
    edit(target,id,values){const old=draft(target,id);drafts.set(key(target,id),{value:{...old.value,...values},confirmed:false,version:++version});},
    attest(target,id,confirmed){const old=draft(target,id);drafts.set(key(target,id),{...old,confirmed:!!confirmed,version:++version});},
    async load(){
      if(busy)throw new Error('用途记录正在保存中，请稍后刷新。');
      const next=await api(url);view=next;blocked=false;
      drafts.forEach(value=>{value.confirmed=false;});
      return view;
    },
    async save(target,id){
      if(busy)throw new Error('用途记录正在保存中。');
      if(blocked)throw new Error('请先刷新用途记录，再核对保留的文字并保存。');
      const current=draft(target,id),body=usageRequest(view,target,id,current.value,current.confirmed);
      busy=true;
      try{
        view=await api(url,'PUT',body);
        if(drafts.get(key(target,id))?.version===current.version)drafts.delete(key(target,id));
        return view;
      }catch(error){
        // The shared API wrapper does not expose status codes. Never retry an
        // uncertain write automatically, including a server-side conflict.
        blocked=true;drafts.forEach(value=>{value.confirmed=false;});throw error;
      }finally{busy=false;}
    }
  };
}

export function usagePanel({root,api,esc,base,query,alive,getSlot,pause=()=>{},isBusy=()=>false,onSaved=()=>{}}){
  const state=usageState(api,base+'/usage'+query);
  let target='slot',selected='',reviewSlot='',opened=false,loading=false,message='',error=false,container=null;
  const clock=value=>Number.isFinite(value)?Number(value).toFixed(2)+' 秒':'无时码';
  const current=()=>entry(state.view,target,selected);
  const announce=(text,failed=false)=>{message=text;error=failed;updateMessage();};
  function updateMessage(){
    const node=container?.querySelector('#usage-feedback');if(!node)return;
    node.textContent=message;node.classList.toggle('error-text',error);
  }
  function syncControls(){
    const form=container?.querySelector('#usage-form');if(!form)return;
    const value=state.draft(target,selected),confirm=form.elements.confirmed;
    if(confirm)confirm.checked=value.confirmed;
    let reason='';try{usageRequest(state.view,target,selected,value.value,value.confirmed);}catch(e){reason=e.message;}
    const save=form.querySelector('[type=submit]');
    save.disabled=loading||state.busy||isBusy()||state.blocked||!!reason;
    save.title=state.blocked?'请刷新用途记录后复核':reason;
    form.querySelector('#usage-save-hint').textContent=state.blocked?'保存未确认：请刷新记录，保留的文字不会丢失。':reason;
  }
  function render(){
    if(!alive()||!container?.isConnected)return;
    const view=state.view,c=view?.coverage||{},list=target==='slot'?view?.slots:view?.assets;
    if(!list?.some(item=>item.id===selected))selected=target==='slot'?(list?.find(item=>item.id===(reviewSlot||getSlot()?.id))?.id||list?.[0]?.id||''):(list?.[0]?.id||'');
    if(target==='slot'&&selected)reviewSlot=selected;
    const item=current(),draft=state.draft(target,selected),value=draft.value,readOnly=!view?.writable;
    const suggestion=usageSuggestion(view,target,selected),reviewing=entry(view,'slot',reviewSlot),matches=reviewTargets(view,reviewSlot);
    const matchedSlots=[...new Set(view?.assistance?.matched_slots||[])].map(id=>entry(view,'slot',id)).filter(slot=>slot&&reviewTargets(view,slot.id).length);
    const provenance=suggestion&&!item?.observation?(target==='slot'?'建议来自文案画面要求':'建议来自已审核分类「'+item.usage_suggestion.category+'」')+'；已有信息已预填，空白动作请结合画面补充。观察说明与确认由你填写。':'';
    const options=(view?.purposes||[]).map(p=>`<option value="${esc(p.value)}" ${value.purpose===p.value?'selected':''}>${esc(p.label)}</option>`).join('');
    container.innerHTML=`<details id="material-usage-details" ${opened?'open':''}><summary><strong>画面用途核对</strong> · 原片 ${c.observed_slots||0}/${c.total_slots||0} 段 · 产品共用素材 ${c.observed_assets||0}/${c.total_assets||0} 条</summary>
      <p class="muted">原片段记录本框架需要什么画面；素材用途保存在产品库，所有框架共用。分类和审核结果保持不变。组合推荐同时核对用途、对象和动作。</p>
      <p>${esc(view?.message||(loading?'正在读取用途记录…':view?'已读取用途记录；素材是否过审与画面用途分别保存。':'用途记录尚未读取。'))}</p>
      <div class="actions"><button type="button" data-usage-mode="slot" aria-pressed="${target==='slot'}">本框架原片段</button><button type="button" data-usage-mode="asset" aria-pressed="${target==='asset'}">产品共用素材</button><button type="button" id="usage-refresh" ${loading||state.busy?'disabled':''}>刷新用途记录</button></div>
      ${view?.assistance?`<details><summary>先核对有同类素材的原片段 · ${matchedSlots.length} 段</summary><p class="muted">${esc(view.assistance.note||'以下只用于快速找到可对照的画面，尚未核对用途。')}</p><div class="actions">${matchedSlots.map(slot=>`<button type="button" data-usage-slot-jump="${esc(slot.id)}">核对 ${esc(slot.id)} · ${reviewTargets(view,slot.id).length} 条素材可对照</button>`).join('')||'<span class="muted">暂无可对照素材，仍可逐段核对。</span>'}</div></details>`:''}
      <p id="usage-feedback" role="status"></p>
      <label>${target==='slot'?'核对原片段':'核对产品镜头'}<select id="usage-target" ${!list?.length?'disabled':''}>${list?.map(row=>`<option value="${esc(row.id)}" ${row.id===selected?'selected':''}>${target==='slot'?esc(row.id+' · '+(row.zh||'').slice(0,42)):esc(row.category+' · '+row.id.slice(0,8)+' · '+clock(row.duration))} · ${row.observation?.status==='observed'?'已核对用途':'待核对用途'}</option>`).join('')||'<option>暂无可核对画面</option>'}</select></label>
      ${reviewing?`<p class="muted">${esc(reviewing.id)} · ${esc(reviewing.assistance_note||'先核对原片画面，再对照同产品素材。')}</p>${matches.length?`<div class="actions">${target==='asset'?`<button type="button" data-usage-slot-jump="${esc(reviewSlot)}">返回 ${esc(reviewSlot)} 原片用途</button>`:''}${matches.map(asset=>`<button type="button" data-usage-review-asset="${esc(asset.id)}">核对素材 ${esc(asset.category)} · ${esc(asset.id.slice(0,8))}</button>`).join('')}</div><p class="muted">快捷入口仅切换核对画面，不保存、不加入框架候选。</p>`:''}`:''}
      ${provenance?`<p class="notice">${esc(provenance)}</p>`:''}
      ${item?`<div class="detail"><section><h3>${target==='slot'?'原片段画面':'产品镜头画面'}</h3><p>${target==='slot'?esc(clock(item.start)+'–'+clock(item.end)+' · '+(item.zh||'')):esc((item.category||'')+' · 整段 '+clock(item.duration))}</p><video id="usage-video" controls playsinline preload="none" class="evaluation-preview-video" aria-label="${target==='slot'?'原片段用途核对':'产品素材用途核对'}"></video><div class="actions"><button type="button" id="usage-play" ${target==='asset'?!item.available?'disabled':'':!view.reference_url?'disabled':''}>${target==='asset'?'播放此素材':'播放本段原片'}</button></div><p class="muted">${target==='asset'?'鼠标停留在播放器上静音预览，移开暂停；点击播放可听原声。':'仅播放该段原片时码，播放不会自动确认用途。'}</p></section>
      <form id="usage-form"><fieldset ${readOnly||loading||state.busy||target==='asset'&&!item.available?'disabled':''}><legend>${target==='slot'?'本段原片用途':'产品共用用途'}</legend><label>画面用途<select name="purpose">${options}</select></label><div class="field-row"><label>画面对象<input name="object" value="${esc(value.object)}" maxlength="100" required placeholder="例如：眼周"></label><label>画面动作<input name="action" value="${esc(value.action)}" maxlength="100" required placeholder="例如：展示使用前状态"></label><label>核对状态<select name="status"><option value="needs_review" ${value.status==='needs_review'?'selected':''}>待复核／画面有多种用途</option><option value="observed" ${value.status==='observed'?'selected':''}>已完整核对，整段用途一致</option></select></label></div><label>实际观察说明<textarea name="evidence" maxlength="2000" required placeholder="记录实际看到的对象和动作；拿不准或一段混有多个用途时，选择待复核。">${esc(value.evidence)}</textarea></label><label class="check-label"><input type="checkbox" name="confirmed" ${draft.confirmed?'checked':''}>我已完整查看这段画面，并核对以上用途</label><p class="muted">对象与动作相同的原片和素材，请使用相同说法；剧情对白选择“保留原片”。</p><p id="usage-save-hint" class="muted"></p><button type="submit" class="primary">保存${target==='slot'?'本段':'产品共用'}用途</button></fieldset></form></div>`:'<p class="muted">关联本产品素材并确认原片可读取后，可在这里核对用途。</p>'}</details>`;
    container.querySelector('#material-usage-details').ontoggle=e=>{opened=e.currentTarget.open;if(!opened)container.querySelector('#usage-video')?.pause();};
    container.querySelectorAll('[data-usage-mode]').forEach(button=>button.onclick=()=>{pause();target=button.dataset.usageMode;selected=target==='slot'?reviewSlot||getSlot()?.id||'':'';render();});
    container.querySelector('#usage-target').onchange=e=>{pause();selected=e.target.value;render();};
    container.querySelectorAll('[data-usage-slot-jump]').forEach(button=>button.onclick=()=>{pause();target='slot';selected=button.dataset.usageSlotJump;opened=true;render();});
    container.querySelectorAll('[data-usage-review-asset]').forEach(button=>button.onclick=()=>{pause();target='asset';selected=button.dataset.usageReviewAsset;opened=true;render();});
    container.querySelector('#usage-refresh').onclick=()=>refresh();
    const form=container.querySelector('#usage-form');
    if(form){
      if(target==='asset'){
        const button=document.createElement('button'),slotId=reviewSlot||getSlot()?.id;
        button.type='button';button.id='usage-copy-requirements';button.textContent=`沿用核对中分镜 ${slotId||''} 的用途要求`;
        button.disabled=readOnly||loading||state.busy||!entry(view,'slot',slotId)?.observation;
        button.onclick=()=>{state.edit('asset',selected,copySlotRequirements(state.view,slotId));announce('已复制用途、对象和动作；请查看素材，填写本镜头的实际观察说明后再确认。');render();};
        form.querySelector('fieldset').prepend(button);
      }
      form.oninput=e=>{
        if(e.target.name==='confirmed')state.attest(target,selected,e.target.checked);
        else if(['purpose','object','action','status','evidence'].includes(e.target.name))state.edit(target,selected,{[e.target.name]:e.target.value});
        syncControls();
      };
      form.onsubmit=async event=>{
        event.preventDefault();const savedTarget=target,savedId=selected;
        if(isBusy()){announce('素材安排正在保存，请稍后保存用途。',true);return;}
        try{
          const saving=state.save(savedTarget,savedId);render();await saving;
          announce(savedTarget==='asset'?'素材用途已保存，同产品的其他框架可复用。':'本段原片用途已保存。');onSaved(state.view);
        }catch(e){announce(e.message+'；填写内容已保留。'+(state.blocked?'请刷新用途记录后重新核对再保存。':''),true);}
        finally{render();}
      };
      wireVideo(item);
    }
    updateMessage();syncControls();
  }
  function wireVideo(item){
    const video=container.querySelector('#usage-video'),button=container.querySelector('#usage-play');
    const src=target==='slot'?state.view.reference_url:item.url;
    const range=target==='slot'?{start:item.start,end:item.end}:{start:0,end:item.duration};
    let hover=false,session=0;
    const start=muted=>{if(!src||button.disabled)return;const id=++session;pause(video);video.muted=muted;playRange(video,src,range,()=>{},text=>{if(id===session)announce(text,true);});};
    button.onclick=()=>{hover=false;start(false);};
    video.onplay=()=>{if(!video.isConnected||!alive())video.pause();else pause(video);};
    if(target==='asset'){
      video.onpointerenter=()=>{hover=true;start(true);};
      video.onpointerleave=()=>{if(hover){hover=false;session++;video.pause();}};
      // Metadata may arrive after the pointer has left; never resume off-screen.
      video.addEventListener('play',()=>{if(video.muted&&!hover)video.pause();});
    }
  }
  async function refresh({quiet=false}={}){
    if(loading||state.busy)return;loading=true;render();
    try{await state.load();if(!quiet)announce(state.isDirty()?'已读取最新记录，填写文字保留；请复核后重新勾选完整查看。':'用途记录已刷新。');}
    catch(e){announce(e.message,true);}finally{loading=false;render();}
  }
  return {
    mount(){container=root.querySelector('#material-usage-panel');if(!container)return;if(!state.view&&!loading)refresh({quiet:true});else render();},
    selectSlot(id,open=false){if(target==='slot'||open){target='slot';selected=id;opened=opened||open;pause();render();if(open)container?.scrollIntoView({block:'center',behavior:'smooth'});}},
    selectAsset(id){target='asset';selected=id;opened=true;pause();render();container?.scrollIntoView({block:'center',behavior:'smooth'});},
    refresh,isDirty:state.isDirty,get busy(){return state.busy;},
    planSaved(){return refresh({quiet:true});}
  };
}
