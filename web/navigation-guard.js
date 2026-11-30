// Keep the existing page's draft when navigating through the shared workflow rail.
export function protectDraft(ctx, isDirty, message) {
  const {root,isCurrent}=ctx;
  const alive=()=>root.isConnected&&isCurrent();
  const removeGuard=ctx.setBeforeNavigate?.(()=>!alive()||!isDirty()||window.confirm(message));
  const unload=event=>{if(alive()&&isDirty()){event.preventDefault();event.returnValue='';}};
  window.addEventListener('beforeunload',unload);
  const observer=new MutationObserver(()=>{
    if(!alive()){
      removeGuard?.();window.removeEventListener('beforeunload',unload);observer.disconnect();
    }
  });
  observer.observe(document.body,{childList:true,subtree:true});
}
