export function createReference({root,isCurrent},id,query,getDraft){
  let opened=false,host=null;
  const panel=document.createElement('section');panel.className='copy-reference-panel panel';
  panel.innerHTML='<header><strong>原片对照</strong><button type="button" class="quiet" data-reference-close>收起</button></header><video id="copy-reference" controls preload="metadata" playsinline></video><div class="copy-reference-caption"><p data-reference-position class="muted">点击文案时间可定位原片</p><p data-reference-text></p><button type="button" data-reference-locate>定位当前文案</button><small>原片时码仅供对照，新口播会重新定时。</small></div>';
  const video=panel.querySelector('video');video.src='/api/browser/intake/'+id+'/media'+query;
  let active=null;
  function update(){
    const draft=getDraft();const row=draft?.lines.find(s=>video.currentTime>=s.start&&video.currentTime<s.end);
    active=row?.id||null;
    root.querySelectorAll('[data-copy-line]').forEach(el=>el.classList.toggle('copy-active-line',el.dataset.copyLine===active));
    panel.querySelector('[data-reference-position]').textContent=row?`${video.currentTime.toFixed(1)} 秒 · ${draft.speakers[row.speaker_id].label}`:`${video.currentTime.toFixed(1)} 秒 · 当前无口播文案`;
    panel.querySelector('[data-reference-text]').textContent=row?.zh||'';
    panel.querySelector('[data-reference-locate]').disabled=!active;
  }
  video.addEventListener('timeupdate',update);
  video.addEventListener('error',()=>{panel.querySelector('[data-reference-position]').textContent='原片加载失败，请重新进入本条提取记录后重试。';});
  video.addEventListener('play',()=>{if(!isCurrent())video.pause();});
  function sync(){if(host){host.hidden=!opened;host.parentElement.classList.toggle('with-reference',opened);}const button=root.querySelector('#copy-preview');if(button)button.textContent=opened?'收起原片对照':'边看原片边对照';}
  panel.querySelector('[data-reference-close]').onclick=()=>{opened=false;video.pause();sync();};
  panel.querySelector('[data-reference-locate]').onclick=()=>{const row=[...root.querySelectorAll('[data-copy-line]')].find(el=>el.dataset.copyLine===active);row?.scrollIntoView({behavior:'smooth',block:'start'});};
  // A route change must not leave an off-screen reference playing.
  const observer=new MutationObserver(()=>{if(!isCurrent()){video.pause();observer.disconnect();}});observer.observe(root,{childList:true});
  return {
    mount(slot){const resume=!video.paused;host=slot;host.appendChild(panel);sync();update();if(resume)video.play().catch(()=>{});},
    show(seconds){opened=true;sync();if(typeof seconds==='number'){
      const seek=()=>{video.currentTime=seconds;update();video.play().catch(()=>{});};
      if(video.readyState>=1)seek();else video.addEventListener('loadedmetadata',seek,{once:true});
    }},
    toggle(){opened=!opened;if(!opened)video.pause();sync();if(opened){host?.scrollIntoView({behavior:'instant',block:'start'});video.play().catch(()=>{});}},
  };
}
