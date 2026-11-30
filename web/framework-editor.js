import {protectDraft} from './navigation-guard.js';
const fieldMap=[['role','结构作用 *','例如：痛点、产品演示、效果对比'],['material_description','需要的素材画面 *','具体写出人物、产品、动作和场景'],['script_zh','中文口播','可直接粘贴已有中文文案'],['script_th','泰文口播','没有时可留空，后续补充'],['script_original','原始口播','保留原文，避免与改写稿混淆'],['original_language','原始语言','例如：中文、泰语'],['visual_description','原画面说明','参考案例中的画面'],['replacement_description','建议替换画面','准备采用什么画面'],['edit_notes','剪辑提示','动作起止、衔接与注意事项']];
const choices={role:['钩子','痛点呈现','痛点放大／错误方法','产品介入','功能演示／效果证明','结果对比','信任强化／异议处理','CTA','过渡'],original_language:['泰语','中文','英语','越南语','印尼语','其他']};
const freshSegment=()=>({key:'new_'+crypto.randomUUID().replaceAll('-',''),...Object.fromEntries(fieldMap.map(([key])=>[key,''])),start:null,end:null});
const draftKey=route=>'framework-editor:'+route;
const readDraft=route=>{try{return JSON.parse(sessionStorage.getItem(draftKey(route))||'null');}catch{return null;}};

export async function renderEditor(ctx,product,frameworkId){
  const {root,route,api,esc,navigate,isCurrent}=ctx;
  const back='products/source/'+encodeURIComponent(product.product_id);
  const old=readDraft(route);
  let draft=old?.document?.product_id===product.product_id?old:null;
  if(!draft){
    const loaded=frameworkId?await api('/browser/editor?'+new URLSearchParams({product_id:product.product_id,framework_id:frameworkId})):null;
    if(!isCurrent())return;
    draft={document:loaded?{...loaded,request_id:crypto.randomUUID()}:{request_id:crypto.randomUUID(),product_id:product.product_id,framework_id:null,expected_revision:null,name:'',declared_version:'v1',source_url:'',source_note:'',segments:[freshSegment()]},dirty:false,job:null};
    if(loaded){draft.copyOnly=!loaded.editable;delete draft.document.editable;delete draft.document.storage;delete draft.document.review_status;}
  }
  for(const s of draft.document.segments)s.original_language=({'zh':'中文','zh-cn':'中文','zh-tw':'中文','th':'泰语','en':'英语','vi':'越南语','id':'印尼语'})[s.original_language.toLowerCase()]||s.original_language;
  const alive=()=>isCurrent()&&root.isConnected;
  let pollTimer;
  protectDraft(ctx,()=>draft.dirty,'框架有未保存修改。离开会保留本页草稿，下游仍使用已保存版本。仍要离开吗？');
  const cleanup=new MutationObserver(()=>{if(!alive()){clearTimeout(pollTimer);cleanup.disconnect();}});
  cleanup.observe(document.body,{childList:true,subtree:true});
  const disabledBefore=new WeakMap();
  function persist(){try{sessionStorage.setItem(draftKey(route),JSON.stringify(draft));}catch{showMessage('浏览器无法暂存输入，请保持本页打开直到保存成功。',true);}}
  function showMessage(message,error=false){if(!alive())return;const el=root.querySelector('#editor-message');if(el){el.textContent=message;el.classList.toggle('error-text',error);}}
  function freeze(value){root.querySelectorAll('#framework-editor-form input,#framework-editor-form textarea,#framework-editor-form select,#framework-editor-form button').forEach(el=>{if(value){if(!disabledBefore.has(el))disabledBefore.set(el,el.disabled);el.disabled=true;}else{el.disabled=disabledBefore.get(el)??false;disabledBefore.delete(el);}});}
  function capture(){
    const form=root.querySelector('#framework-editor-form');if(!form)return;
    const data=new FormData(form);
    for(const key of ['name','declared_version','source_url','source_note'])draft.document[key]=String(data.get(key)||'');
    for(const [index,s]of draft.document.segments.entries()){
      for(const [key]of fieldMap)s[key]=String(data.get(`${index}.${key}`)||'');
      for(const key of ['start','end']){const raw=data.get(`${index}.${key}`);s[key]=raw===null||raw===''?null:Number(raw);}
    }
  }
  function draw(){
    if(!alive())return;
    const d=draft.document;
    root.innerHTML=`<nav class="product-breadcrumb" aria-label="浏览路径"><button type="button" id="editor-back">← 返回${esc(product.name)}框架库</button><span>/</span><span>${frameworkId?'编辑框架':'新增框架'}</span></nav><div class="page-head"><div><div class="eyebrow">FRAMEWORK EDITOR</div><h1>${frameworkId?'编辑框架':'为产品新增框架'}</h1><p>${esc(product.name)}${product.source_row?' · 原表第'+product.source_row+'行':''} · 产品归属已自动带入</p></div></div><div class="notice">保存到工作台产品框架库后，自动进入口播制作。按各说话人的音色生成泰语音轨，再以实际音轨生成中泰字幕和分镜时间。</div>${draft.copyOnly?'<div class="notice">原框架已审核或被任务使用。你可以修改内容后另存为新草稿，原版本保持。</div>':''}<form id="framework-editor-form"><section class="panel editor-basics"><label>框架名称 *<input name="name" maxlength="300" required value="${esc(d.name)}" placeholder="例如：蓬松水 · 发根扁塌改善演示"></label><label>版本名称<input name="declared_version" maxlength="100" value="${esc(d.declared_version)}"></label><label>参考视频链接（可选）<input name="source_url" type="url" maxlength="2000" value="${esc(d.source_url)}" placeholder="https://…"></label><label>来源说明 / 框架备注<textarea name="source_note" maxlength="4000" rows="3" placeholder="案例来源、原作者或已有框架的说明">${esc(d.source_note)}</textarea></label></section><div class="panel-head"><h2>分镜与文案 · ${d.segments.length} 段</h2><small>结构作用与画面要求必填；其他内容可后续补充</small></div><div class="requirements">${d.segments.map((s,index)=>`<section class="requirement editor-segment"><header><h2>第${index+1}段</h2><div class="actions"><button type="button" data-editor-move="${index}" data-direction="-1" ${index===0?'disabled':''}>上移</button><button type="button" data-editor-move="${index}" data-direction="1" ${index===d.segments.length-1?'disabled':''}>下移</button><button type="button" data-editor-remove="${index}" ${d.segments.length===1?'disabled':''}>移除本段</button></div></header><div class="editor-fields">${fieldMap.slice(0,4).map(([key,label,placeholder])=>`<label>${label}<textarea name="${index}.${key}" rows="${key==='role'?2:4}" maxlength="${key==='role'?200:4000}" ${['role','material_description'].includes(key)?'required':''} placeholder="${placeholder}">${esc(s[key])}</textarea></label>`).join('')}</div><details><summary>原始文案、参考时间及其他要求</summary><div class="editor-fields">${fieldMap.slice(4).map(([key,label,placeholder])=>`<label>${label}<textarea name="${index}.${key}" rows="3" maxlength="${key==='original_language'?100:4000}" placeholder="${placeholder}">${esc(s[key])}</textarea></label>`).join('')}<div class="editor-time"><label>参考开始（秒）<input type="number" min="0" max="86400" step="any" name="${index}.start" value="${esc(s.start??'')}"></label><label>参考结束（秒）<input type="number" min="0" max="86400" step="any" name="${index}.end" value="${esc(s.end??'')}"></label><small>未知时两项同时留空；填写时间不等于已人工核准。</small></div></div></details></section>`).join('')}</div><div class="editor-footer"><button type="button" id="editor-add" ${d.segments.length>=100?'disabled':''}>＋ 添加一段分镜</button><button type="submit" class="primary" id="editor-save">${draft.copyOnly?'另存框架并进入口播制作':'保存框架并进入口播制作'}</button></div></form><div id="editor-message" role="status" aria-live="polite">${draft.dirty?'输入尚未保存到工作台。':''}</div><div class="actions"><button type="button" id="editor-retry" hidden>重试同一次保存</button><button type="button" id="editor-reload" ${frameworkId?'':'hidden'}>重新读取已保存版本</button></div>`;
    for(const key of Object.keys(choices))for(const area of root.querySelectorAll(`textarea[name$=".${key}"]`)){
      const select=document.createElement('select');select.name=area.name;select.required=area.required;
      const values=choices[key].includes(area.value)||!area.value?choices[key]:[area.value,...choices[key]];
      select.innerHTML='<option value="">'+(key==='role'?'请选择结构作用':'暂未填写')+'</option>'+values.map(value=>`<option ${value===area.value?'selected':''}>${esc(value)}</option>`).join('');area.replaceWith(select);
    }
    root.querySelector('#editor-back').onclick=()=>{persist();navigate(back);};
    root.querySelector('#framework-editor-form').oninput=()=>{capture();draft.dirty=true;persist();showMessage('输入尚未保存到工作台。');};
    root.querySelector('#editor-add').onclick=()=>{capture();draft.document.segments.push(freshSegment());draft.dirty=true;persist();draw();root.querySelectorAll('.editor-segment')[draft.document.segments.length-1].scrollIntoView({block:'start'});};
    root.querySelectorAll('[data-editor-remove]').forEach(button=>button.onclick=()=>{capture();const index=Number(button.dataset.editorRemove);if(Object.entries(draft.document.segments[index]).some(([k,v])=>!['key','start','end'].includes(k)&&String(v).trim())&&!confirm('移除这一段及其当前输入？保存成功前不会改动已保存框架。'))return;draft.document.segments.splice(index,1);draft.dirty=true;persist();draw();});
    root.querySelectorAll('[data-editor-move]').forEach(button=>button.onclick=()=>{capture();const from=Number(button.dataset.editorMove),to=from+Number(button.dataset.direction);[draft.document.segments[from],draft.document.segments[to]]=[draft.document.segments[to],draft.document.segments[from]];draft.dirty=true;persist();draw();});
    root.querySelector('#editor-reload').onclick=()=>{if(!draft.job&&confirm('重新读取已保存内容？当前未保存的输入将被替换。')){sessionStorage.removeItem(draftKey(route));draft.dirty=false;navigate(route);}};
    root.querySelector('#editor-retry').onclick=()=>submit(true);
    root.querySelector('#framework-editor-form').onsubmit=event=>{event.preventDefault();submit(false);};
    if(draft.job){freeze(true);poll();}
  }
  async function submit(retry){
    if(!retry){
      capture();let last=0;
      if(!draft.document.name.trim()||draft.document.segments.some(s=>!s.role.trim()||!s.material_description.trim())){showMessage('请填写框架名称、每段结构作用与画面要求。',true);return;}
      if(draft.document.source_url){try{const u=new URL(draft.document.source_url);if(!['http:','https:'].includes(u.protocol)||u.username||u.password)throw Error();}catch{showMessage('参考链接请使用不含账号密码的http或https网址。',true);return;}}
      if(new TextEncoder().encode(JSON.stringify(draft.document)).length>520000){showMessage('本次内容过长，请减少内容后再保存。',true);return;}
      for(const [i,s]of draft.document.segments.entries()){if(s.start===null&&s.end===null)continue;if(s.start===null||s.end===null||s.start<last||s.end<=s.start){showMessage(`第${i+1}段参考时间无效或重叠，也可同时留空。`,true);return;}last=s.end;}
      if(draft.copyOnly){draft.document.framework_id=null;draft.document.expected_revision=null;draft.document.segments.forEach(s=>s.key='new_'+crypto.randomUUID().replaceAll('-',''));draft.copyOnly=false;}
      draft.job={request_id:draft.document.request_id,status:'queued'};persist();
    }
    freeze(true);root.querySelector('#editor-retry').hidden=true;showMessage('正在提交保存，请保持本页，结果会自动更新…');
    try{draft.job=await api('/browser/editor','POST',draft.document);persist();if(alive())await poll();}
    catch(error){if(alive()){showMessage(error.message,true);root.querySelector('#editor-retry').hidden=false;if([409,413,422].includes(error.status)){draft.job=null;draft.document.request_id=crypto.randomUUID();persist();freeze(false);root.querySelector('#editor-retry').hidden=true;}}}
  }
  async function poll(){
    if(!alive())return;
    try{
      const job=await api('/browser/editor/jobs/'+draft.document.request_id+'?'+new URLSearchParams({product_id:product.product_id}));
      if(!alive())return;draft.job=job;persist();showMessage(job.message||'正在保存…',job.status==='failed');
      if(job.status==='saved'){
        draft.dirty=false;sessionStorage.removeItem(draftKey(route));sessionStorage.setItem('framework-editor-success',JSON.stringify({product:product.product_id,name:draft.document.name}));navigate(back+'/production/'+draft.document.request_id);return;
      }
      if(job.status==='failed'){showMessage(job.error||job.message,true);root.querySelector('#editor-retry').hidden=false;if(job.can_revise){draft.job=null;draft.document.request_id=crypto.randomUUID();persist();freeze(false);root.querySelector('#editor-retry').hidden=true;}return;}
      pollTimer=setTimeout(poll,1200);
    }catch(error){if(alive()){showMessage(error.message,true);root.querySelector('#editor-retry').hidden=false;}}
  }
  draw();
}
