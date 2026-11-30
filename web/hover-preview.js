// One transient player for all product galleries. Browsing never records approval.
export function installHoverPreview(doc = document, delay = 200) {
  let target = null, video = null, timer = null, generation = 0;
  const listeners = [];
  const listen = (node, type, fn, options) => {
    node.addEventListener(type, fn, options);
    listeners.push(() => node.removeEventListener(type, fn, options));
  };
  function stop() {
    generation++; clearTimeout(timer); timer = null; target = null;
    if (video) { video.pause(); video.removeAttribute('src'); video.load(); video.remove(); video = null; }
  }
  function schedule(element) {
    if (!element || target === element || doc.hidden || doc.querySelector('dialog[open]')) return;
    stop(); target = element;
    const token = generation;
    timer = setTimeout(() => {
      if (token !== generation || !element.isConnected || doc.hidden) return;
      const src = element.dataset.hoverSrc;
      // Preview only our existing authenticated media route, never arbitrary URLs.
      if (!/^\/api\/media\/[A-Za-z0-9_-]+$/.test(src || '') &&
          !/^\/api\/products\/[A-Za-z0-9_-]+\/evaluation\/media\/[A-Za-z0-9_-]+\?kind=video$/.test(src || '')) return;
      doc.querySelectorAll('video,audio').forEach(media => media.pause());
      const player = doc.createElement('video'); video = player;
      player.className = 'material-hover-video'; player.muted = true;
      player.playsInline = true; player.preload = 'none'; player.setAttribute('aria-hidden', 'true');
      player.src = src; element.append(player);
      player.onerror = () => { if (video === player) stop(); };
      Promise.resolve(player.play()).catch(() => { if (video === player) stop(); });
    }, delay);
  }
  listen(doc, 'pointerover', e => { if (e.pointerType !== 'touch') schedule(e.target.closest?.('[data-hover-src]')); });
  listen(doc, 'pointerout', e => { if (target && target.contains(e.target) && !target.contains(e.relatedTarget)) stop(); });
  listen(doc, 'focusin', e => schedule(e.target.closest?.('[data-hover-src]')));
  listen(doc, 'focusout', e => { if (target?.contains(e.target)) stop(); });
  listen(doc, 'click', stop, true);
  listen(doc, 'play', e => { if (e.target !== video) stop(); }, true);
  listen(doc, 'visibilitychange', () => { if (doc.hidden) stop(); });
  listen(doc.defaultView, 'hashchange', stop);
  listen(doc.defaultView, 'pagehide', stop);
  const observer = new MutationObserver(() => { if (target && !target.isConnected) stop(); });
  observer.observe(doc.body, {childList: true, subtree: true});
  return () => { stop(); observer.disconnect(); listeners.forEach(remove => remove()); };
}
