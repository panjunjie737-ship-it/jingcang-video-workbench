export function qualityPanel(ctx){
  const {root,api,esc,base,query,alive,plan,getSlot,dirty,note}=ctx;
  let data=null,stopped=false,timer=null,loading=false,localStale=false,filter='text';
  const active=()=>!stopped&&alive();
  function draw(){
    if(!active())return;const el=root.querySelector('#material-quality');if(!el)return;
    const report=data?.report,summary=report?.summary,stale=report?.stale||localStale||dirty();
    el.innerHTML=`<div class="panel-head"><h2>画面文字与品牌复核</h2><span class="badge">本机离线 · 抽样检查</span></div><p role="status">${esc(data?.message||'正在读取检查记录…')}${data?.status==='running'?` · ${data.done||0}/${data.total||0}`:''}</p><p>先保存候选和区间，再检查。每个区间抽查4帧；识别到文字只提示核对，不自动判定是字幕，也不自动确认瓶身品牌。没有识别到字，仍不能认定画面干净。</p>${report?`<p>${summary.ranges} 个使用区间 · ${summary.frames} 帧 · ${summary.with_text} 个区间有文字 · ${summary.subtitle_suspects} 个疑似字幕位置 · ${summary.failed_ranges} 个区间识别失败 · ${summary.brand_review_ranges} 个包装／瓶身区间待核对 · ${summary.short_ranges} 个区间不足1秒</p><p class="muted">本次识别语言：${esc(report.recognizer_language)}；本机可用：${esc(report.languages.join('、'))}。未安装的语言不保证识别；修补痕迹、模糊和品牌一致性未自动判定。</p>${stale?'<p class="error-text">候选、区间或文案已变化：旧检查仅供参考，请保存并重新检查。</p>':''}`:''}<div class="actions"><button id="quality-start" ${!data||data.status==='running'||loading?'disabled':''}>${report?'重新':'开始'}检查已保存候选</button><button id="quality-refresh">刷新检查进度</button>${report?`<a href="/api${base}/quality/export${query}" download="material-quality.json">导出文字检查记录</a>`:''}</div><div id="quality-queue"></div><p class="muted">详情在下方各候选内。过短画面仍需补充素材，等待真实口播时长后拼接。</p>`;
    el.querySelector('#quality-start').onclick=async()=>{
      if(dirty()){note('请先点击“保存素材安排”，再检查当前候选和区间。',true);return;}
      loading=true;draw();try{data=await api(base+'/quality'+query,'POST',{revision:plan.revision});localStale=false;draw();drawDetails();schedule();}catch(e){note(e.message,true);}finally{loading=false;draw();}
    };
    el.querySelector('#quality-refresh').onclick=load;drawQueue();
  }
  function drawQueue(){
    const el=root.querySelector('#quality-queue'),report=data?.report;if(!el||!report)return;
    const filters={text:'识别到文字',brand:'包装／瓶身待核对',short:'不足1秒',failed:'识别失败'};
    const entries=Object.values(report.entries).filter(e=>filter==='short'?e.end-e.start<1:filter==='brand'?e.brand_review_slots?.length:filter==='failed'?e.frames.some(f=>f.error):e.frames.some(f=>f.lines.length));
    el.innerHTML=`<label>定位需要核对的区间<select id="quality-filter">${Object.entries(filters).map(([k,v])=>`<option value="${k}" ${filter===k?'selected':''}>${v}</option>`).join('')}</select></label><p class="muted">包装提示来自分镜要求或分类，不是机器已认出瓶身品牌。点击分镜编号可查看对应候选。</p><div class="quality-links">${entries.map(e=>`<p>${esc(e.asset_id.slice(0,8))} · ${(e.end-e.start).toFixed(2)}秒 ${(filter==='brand'?e.brand_review_slots:e.slots).map(slot=>`<button data-quality-slot="${slot}" data-quality-key="${e.asset_id}">${slot}</button>`).join('')}</p>`).join('')||'<p>当前分类没有记录；这不代表其他风险已排除。</p>'}</div>`;
    el.querySelector('#quality-filter').onchange=e=>{filter=e.target.value;drawQueue();};
    el.querySelectorAll('[data-quality-slot]').forEach(button=>button.onclick=()=>{
      const index=plan.slots.findIndex(s=>s.id===button.dataset.qualitySlot);if(index<0)return;
      root.querySelector(`[data-slot="${index}"]`)?.click();
      const target=root.querySelector(`[data-quality-asset="${button.dataset.qualityKey}"]`);const details=target?.querySelector('details');if(details)details.open=true;
      target?.scrollIntoView({block:'center',behavior:'smooth'});
    });
  }
  function drawDetails(){
    if(!active())return;const report=data?.report,slot=getSlot();
    root.querySelectorAll('[data-quality-asset]').forEach(el=>{
      const id=el.dataset.qualityAsset,a=slot.candidates.find(a=>a.id===id),range=slot.ranges?.[id]||{start:0,end:a?.actual_duration};
      const entry=report&&Object.values(report.entries).find(e=>e.asset_id===id&&e.sha256===a?.sha256&&e.start===range.start&&e.end===range.end&&e.slots.includes(slot.id));
      if(!entry){el.innerHTML='<small class="muted">这个使用区间尚无文字检查记录。</small>';return;}
      const stale=report.stale||localStale||dirty(),textFrames=entry.frames.filter(f=>f.lines.length),suspect=entry.frames.some(f=>f.lines.some(l=>l.subtitle_zone));
      el.innerHTML=`<details><summary>${stale?'旧记录 · ':''}${suspect?'疑似字幕位置 · ':''}${textFrames.length?`${textFrames.length}/4 帧有文字，查看并核对来源`:'抽样未识别到文字 · 仍需核对'}</summary>${entry.brand_review_slots?.includes(slot.id)?'<p>本分镜涉及包装／瓶身要求：品牌仍待核对，未识别到文字也不会自动放行。</p>':''}<p class="muted">文字可能来自字幕、包装或场景装饰；以下为机器识别原文，可能错字。品牌匹配尚未确认。</p><div class="quality-frames">${entry.frames.map(f=>`<figure><div class="quality-image"><img loading="lazy" src="/api${base}/quality/frames/${report.run_id}/${f.name}${query}" alt="镜头内${f.time.toFixed(2)}秒文字检查画面"><svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">${f.lines.map(l=>`<rect x="${l.box.x*100}" y="${l.box.y*100}" width="${l.box.width*100}" height="${l.box.height*100}"></rect>`).join('')}</svg></div><figcaption>${f.time.toFixed(2)}秒 · ${f.error?esc(f.error):f.lines.length?f.lines.map(l=>esc(l.text)+(l.subtitle_zone?'（疑似字幕位置）':'')).join(' / '):'未识别到文字'}</figcaption></figure>`).join('')}</div></details>`;
    });
  }
  function schedule(){clearTimeout(timer);if(active()&&data?.status==='running')timer=setTimeout(load,3000);}
  async function load(){try{data=await api(base+'/quality'+query);if(active()){draw();drawDetails();schedule();}}catch(e){if(active())note(e.message,true);}}
  load();
  return {drawDetails,invalidate(){localStale=true;draw();drawDetails();},stop(){stopped=true;clearTimeout(timer);}};
}
