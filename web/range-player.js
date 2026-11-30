// Shared preview control; range times are local to the clip, never voice timings.
const disposers=new WeakMap();
export function playRange(video,src,range={},onEnd=()=>{},onError=()=>{}){
  disposers.get(video)?.();let finished=false,frame=null;
  const start=Number(range.start||0);let end=Number(range.end??Infinity);
  function stop(){if(frame!==null&&video.cancelVideoFrameCallback)video.cancelVideoFrameCallback(frame);frame=null;video.removeEventListener('loadedmetadata',ready);video.removeEventListener('timeupdate',check);video.removeEventListener('ended',finish);video.removeEventListener('error',fail);video.removeEventListener('seeking',seek);video.removeEventListener('play',restart);}
  function restart(){playRange(video,src,range,onEnd,onError);}
  function finish(){if(finished)return;finished=true;video.pause();stop();if(Number.isFinite(end))video.currentTime=Math.max(start,end-.015);video.addEventListener('play',restart,{once:true});onEnd();}
  function check(){if(!finished&&video.currentTime>=end-.015)finish();}
  function tick(){check();if(!finished&&video.requestVideoFrameCallback)frame=video.requestVideoFrameCallback(tick);}
  function fail(){if(finished)return;finished=true;stop();onError('镜头文件不可播放，请刷新素材状态。');}
  function seek(){if(!finished&&video.currentTime<start-.02)video.currentTime=start;check();}
  function ready(){end=Math.min(end,video.duration);if(!Number.isFinite(end)||start>=end){fail();return;}video.currentTime=start;video.play().catch(()=>onError('请点击播放器的播放按钮。'));tick();}
  stop();video.pause();video.src=src;video.hidden=false;
  video.addEventListener('loadedmetadata',ready,{once:true});video.addEventListener('timeupdate',check);video.addEventListener('ended',finish);video.addEventListener('error',fail);video.addEventListener('seeking',seek);
  disposers.set(video,()=>{finished=true;stop();video.pause();});video.load();
}
