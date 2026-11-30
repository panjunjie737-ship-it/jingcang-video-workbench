// A transient navigation list, never a new source of review decisions.
export function beginRound(data){
  const comparison=data?.calibration?.casebook?.local_comparison;
  if(!data?.run_id||data.calibration?.stale||comparison?.status!=='ready')return null;
  const samples=new Map(data.samples.map(s=>[s.id,s]));
  const ids=[...new Set((comparison.sample_plan||[]).map(s=>s.id))].filter(id=>{
    const s=samples.get(id);
    return s&&!s.deleted&&!s.admitted&&!['usable','unusable'].includes(s.human?.decision);
  });
  return ids.length?{run_id:data.run_id,ids}:null;
}

export function roundView(round,data){
  const valid=!!round&&round.run_id===data?.run_id;
  if(!valid)return {valid:false,total:0,items:[],done:0,pending:0,skipped:0,nextId:null};
  const samples=new Map(data.samples.map(s=>[s.id,s]));
  const items=[];let done=0,skipped=0;const pending=[];
  for(const id of round.ids){
    const s=samples.get(id);
    if(!s||s.deleted){skipped++;continue;}
    items.push(s);
    if(['usable','unusable'].includes(s.human?.decision))done++;
    else if(s.admitted)skipped++;
    else pending.push(id);
  }
  return {valid:true,total:round.ids.length,items,done,skipped,pending:pending.length,nextId:pending[0]||null};
}

export function roundSummary(round,data,esc){
  if(!round)return '';
  const v=roundView(round,data);
  if(!v.valid)return '<p role="status">审核批次已变化，请返回全部片段重新校准。</p><button data-round-exit>返回全部片段</button>';
  return `<div class="panel-head"><h3>本轮重点抽查 · ${v.total} 条</h3><button data-round-exit>返回全部片段</button></div>
    <p role="status">已保存 ${v.done} / ${v.total} · 待判断 ${v.pending}${v.skipped?' · 已移除或不可操作 '+v.skipped:''}</p>
    <p class="muted">本轮名单保持，按下拉结果即时保存；待核查不计作完成。${data.calibration?.stale?'审核记录已更新，分类对照需重新校准。':'此列表仅用于抽查，不自动通过。'}</p>
    <div class="actions"><button data-round-next ${v.pending?'':'disabled'}>下一条待审核</button><button data-round-calibrate>重新校准</button></div>`;
}
