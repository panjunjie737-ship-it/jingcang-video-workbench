const providerNames={dashscope:'百炼官方 Qwen',existing:'现有兼容连接'};
const categoryNames={transient_failure:'瞬时服务故障',auth_failure:'鉴权或权限故障',client_failure:'请求或结果校验故障'};

export function providerHealthSummary(value,now=Date.now()){
  const entries=Object.entries(value?.providers||{}).filter(([,item])=>item&&typeof item==='object');
  if(!entries.length)return {provider:'尚无调用记录',status:'等待首次请求',tone:'muted',retrySeconds:0,lastSuccessAt:0,lastFailureAt:0,lastCategory:''};
  entries.sort(([left],[right])=>(left==='dashscope'?-1:right==='dashscope'?1:left.localeCompare(right)));
  const [name,item]=entries[0];
  const raw=String(item.status||'closed');
  const retrySeconds=raw==='open'?Math.max(0,Math.ceil((Number(item.openUntil||0)-now)/1000)):0;
  const status=raw==='open'?'熔断中':raw==='half_open'||raw==='probe_in_progress'?'恢复探测中':'正常';
  const tone=raw==='open'?'warning':raw==='half_open'||raw==='probe_in_progress'?'warning':'ok';
  return {
    provider:providerNames[name]||'已配置模型连接',status,tone,retrySeconds,
    lastSuccessAt:Number(item.lastSuccessAt||0),lastFailureAt:Number(item.lastFailureAt||0),
    lastCategory:categoryNames[item.lastCategory]||'',
  };
}

