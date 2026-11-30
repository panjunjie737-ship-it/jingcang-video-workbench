export async function mountAudioImport({host,api,esc,base,query,isDirty,onReady,navigate,materialRoute}){
  const alive=()=>host.isConnected;
  let info,task,files=new Map(),working=false,timer;
  const url=base+'/audio/import';
  const seconds=n=>Number(n).toFixed(2)+'秒';
  const say=(text,error=false)=>{if(alive()){const p=host.querySelector('[data-import-message]');p.textContent=text;p.classList.toggle('error-text',error);}};
  const stopPlayers=()=>host.querySelectorAll('audio').forEach(p=>p.pause());
  const taskPath=()=>url+'/'+task.id;
  const fileKey=s=>s.id;
  function refreshFiles(){
    for(const row of info.slots){
      const cell=host.querySelector(`[data-file-name="${row.id}"]`),file=files.get(fileKey(row));
      cell.textContent=file?file.name:'待选择';
      const player=host.querySelector(`[data-local-audio="${row.id}"]`);
      if(previews.has(row.id)){player.src=previews.get(row.id);player.hidden=false;player.onplay=()=>document.querySelectorAll('audio,video').forEach(p=>{if(p!==player)p.pause();});}
    }
    host.querySelector('[data-import-count]').textContent=task?.status==='ready'&&!files.size?`已保存 ${info.slots.length} 段口播。重新选择文件可建立新版本。`:`已对应 ${files.size}/${info.slots.length} 段`;
  }
  function draw(){
    if(!alive())return;
    host.innerHTML=`<h2>导入已有口播 · 检查真实时长</h2><p>已在 MiniMax 网页或其他工具做好口播时，可逐段导入 WAV、MP3、M4A、AAC、FLAC、OGG。每段对应一行泰文和一个说话人；导入不会调用配音 API。</p>
    <div class="actions"><button data-script-download>下载分段文案与命名表</button><button data-check-fit>检查口播与画面时长</button></div>
    <details><summary>选择分段录音与对应文案（${info.slots.length} 段）</summary><p>批量选择时，文件以 S001、S002… 开头，例如 S001-房东.mp3；也可以逐行选文件。请使用完整一句录音，不要加入原片声音或背景音乐。</p>
    <label>批量选择音频<input data-import-many type="file" multiple accept=".wav,.mp3,.m4a,.aac,.flac,.ogg"></label>
    <div class="audio-import-rows">${info.slots.map(row=>`<article class="audio-import-row"><div><strong>${esc(row.id)} · ${esc(row.speaker)}</strong><p>${esc(row.zh)}</p><p lang="th">${esc(row.th)}</p></div><div><label>对应录音<input type="file" data-slot-file="${row.id}" accept=".wav,.mp3,.m4a,.aac,.flac,.ogg"></label><small data-file-name="${row.id}">待选择</small><audio data-local-audio="${row.id}" controls preload="none" hidden></audio></div></article>`).join('')}</div></details>
    <p data-import-count>已对应 ${files.size}/${info.slots.length} 段</p><div class="actions"><button data-import-start class="primary">${task&&task.status==='uploading'?'继续上传并导入':'导入并建立实际分镜时轴'}</button><button data-import-retry ${!task||!['failed','uploading'].includes(task.status)?'hidden':''}>${task?.status==='uploading'?'完成已上传音频的导入':'重试音频处理'}</button><button data-import-cancel ${!task||!['uploading','processing','failed'].includes(task.status)?'hidden':''}>取消本次导入</button></div>
    <p data-import-message role="status">${esc(task?.message||'导入会生成新的音轨版本，保留旧版本和素材安排。文件上传后会检查完整性及实际时长；不会自动识别录音是否念对文案。')}</p><div data-fit-result></div>`;
    const start=host.querySelector('[data-import-start]');start.disabled=working||task?.status==='processing';
    host.querySelectorAll('input[type=file]').forEach(input=>input.disabled=working||task?.status==='processing');
    host.querySelector('[data-import-many]').onchange=event=>{
      const errors=[];
      for(const file of event.target.files){
        const id=file.name.match(/^(S\d{3})(?:[-_. ]|$)/i)?.[1]?.toUpperCase();
        if(!info.slots.some(r=>r.id===id)){errors.push(file.name);continue;}
        setFile(id,file);
      }
      refreshFiles();say(errors.length?'这些文件未能对应段号，请逐行选择：'+errors.join('、'):'已按段号对应文件，请试听检查。',!!errors.length);
    };
    host.querySelectorAll('[data-slot-file]').forEach(input=>input.onchange=()=>{if(input.files[0]){setFile(input.dataset.slotFile,input.files[0]);refreshFiles();}});
    host.querySelector('[data-script-download]').onclick=()=>{
      const text=info.slots.map(r=>`${r.id} · ${r.speaker}\r\n文件名：${r.id}.wav（或 .mp3）\r\n中文理解：${r.zh}\r\n泰文口播：${r.th}`).join('\r\n\r\n');
      const link=document.createElement('a'),href=URL.createObjectURL(new Blob(['\ufeff'+text],{type:'text/plain;charset=utf-8'}));link.href=href;link.download='分段口播文案与文件命名.txt';link.click();setTimeout(()=>URL.revokeObjectURL(href),1000);
    };
    start.onclick=upload;
    host.querySelector('[data-import-retry]').onclick=async()=>{try{task=await api(taskPath()+'/finish'+query,'POST',{});draw();poll();}catch(e){say(e.message,true);}};
    host.querySelector('[data-import-cancel]').onclick=async()=>{try{task=await api(taskPath()+'/cancel'+query,'POST',{});working=false;draw();}catch(e){say(e.message,true);}};
    host.querySelector('[data-check-fit]').onclick=checkFit;
    refreshFiles();
  }
  const previews=new Map();
  function setFile(id,file){
    files.set(id,file);
    if(previews.has(id))URL.revokeObjectURL(previews.get(id));
    const href=URL.createObjectURL(file);previews.set(id,href);
    const player=host.querySelector(`[data-local-audio="${id}"]`);player.src=href;player.hidden=false;
    player.onplay=()=>host.closest('main')?.querySelectorAll('audio,video').forEach(p=>{if(p!==player)p.pause();});
  }
  async function upload(){
    if(working)return;
    if(isDirty()){say('请先保存上方音色安排，再导入录音。',true);return;}
    if(info.slots.some(row=>!files.has(row.id))){say('请为每一段选择对应录音，再开始导入。',true);return;}
    working=true;host.querySelector('[data-import-start]').disabled=true;
    try{
      if(!task||task.status!=='uploading')task=await api(url+query,'POST',{identity:info.identity,voice_revision:info.voice_revision,files:info.slots.map(r=>({slot_id:r.id,name:files.get(r.id).name,size:files.get(r.id).size}))});
      draw();
      for(const item of task.files){
        const file=files.get(item.slot_id);
        if(file.name!==item.name||file.size!==item.size)throw Error('续传文件与首次选择不同，请取消本次导入后重新开始。');
        // Re-send from zero: server verifies bytes already stored instead of silently accepting a changed prefix.
        for(let offset=0;offset<file.size;offset+=512*1024){
          if(!alive()||!working)return;
          say(`正在上传 ${item.slot_id} · ${Math.min(100,Math.round(offset/file.size*100))}%`);
          const response=await fetch('/api'+taskPath()+'/'+item.slot_id+'/chunk'+query+'&offset='+offset,{method:'POST',headers:{'X-Workbench':'1','Content-Type':'application/octet-stream'},body:file.slice(offset,offset+512*1024)});
          if(!response.ok){const result=await response.json();throw Error(result.detail||'上传失败');}
        }
      }
      task=await api(taskPath()+'/finish'+query,'POST',{});working=false;draw();poll();
    }catch(e){working=false;draw();say(e.message,true);}
  }
  async function poll(){
    clearTimeout(timer);if(!alive()||task?.status!=='processing')return;
    timer=setTimeout(async()=>{try{task=await api(taskPath()+query);if(!alive())return;say(task.message);if(task.status==='ready'){stopPlayers();previews.forEach(URL.revokeObjectURL);await onReady();return;}if(task.status!=='processing')draw();poll();}catch(e){say(e.message,true);poll();}},1500);
  }
  async function checkFit(){
    const button=host.querySelector('[data-check-fit]');button.disabled=true;
    try{
      const fit=await api(base+'/audio/fit'+query);if(!alive())return;
      const result=host.querySelector('[data-fit-result]');
      result.innerHTML=`<h3>口播与画面时长</h3><p>${esc(fit.message)}</p>${fit.audio_ready?`<p>实际口播 ${seconds(fit.audio_duration)} · 素材安排 v${fit.material_revision}</p><p class="muted">${esc(fit.limitations)}</p><div class="audio-fit-rows">${fit.rows.map(row=>`<article><strong>${row.id} · ${esc(row.speaker)}</strong><span>口播 ${seconds(row.audio_seconds)}</span><span>${row.clips.length?row.clips.length+'个镜头接满':row.fit_found?'本段可接满；整条尚未接通':row.missing_seconds>0?'本次尚缺 '+seconds(row.missing_seconds):'组合受限，需补充候选'}</span><p>${esc(row.zh)}</p></article>`).join('')}</div><button data-fit-materials>进入素材页补充或核对画面 →</button>`:''}`;
      const go=result.querySelector('[data-fit-materials]');if(go)go.onclick=()=>navigate(materialRoute);
    }catch(e){say(e.message,true);}finally{if(alive())button.disabled=false;}
  }
  try{info=await api(url+query);if(!alive())return;task=info.latest;draw();poll();}
  catch(e){if(alive())host.textContent=e.message;}
}
