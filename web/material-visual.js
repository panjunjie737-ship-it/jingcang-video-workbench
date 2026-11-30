// Shared product-level evidence panel. No automatic review/admission mutation.
export function visualSummary(data,esc){
  const state=data.visual||{},r=state.report,m=r?.metrics,percent=x=>x==null?'暂无可计算数据':(100*x).toFixed(1)+'%';
  return trialSummary(data,esc)+`<div class="panel-head"><h3>本地视觉核验</h3><div class="actions"><button data-visual-start ${state.status==='running'?'disabled':''}>${r?'重新核验与验证':'核验本批画面'}</button><button data-visual-refresh>刷新核验结果</button></div></div><p role="status">${esc(state.message||'尚未核验')} ${state.status==='running'?`${state.done||0} / ${state.total||data.samples.length}`:''}</p>${r?`<p class="${r.stale?'error-text':'muted'}">${r.stale?'审核记录、分类或媒体已变化，旧报告仅供参考，请重新核验。':`已检查 ${r.checked} 条 · 失败 ${r.failed} 条 · 准确性未达自动放行条件`}</p><details><summary>准确性验证与能力边界</summary><p>按原片及近重复画面分组排除回测：${r.labeled_source_groups} 个有人工记录的独立组。${m.labeled} 条人工判断中，模型给出明确建议 ${m.decided} 条，无法判断 ${m.abstained} 条。</p><p>明确建议与人工一致率 ${percent(m.accuracy)}；覆盖率 ${percent(m.coverage)}；建议通过的精确率 ${percent(m.precision)}，95% 区间下限 ${percent(m.precision_lower_95)}。</p><p>独立产品外观回测：${r.appearance_metrics?.labeled??0} 条有明确外观依据，明确建议 ${r.appearance_metrics?.decided??0} 条，误建议通过 ${r.appearance_metrics?.false_pass??0} 条。切分反例 ${r.split_cases?.length??0} 条，跳变检测命中 ${r.split_cases?.filter(x=>x.flagged).length??0} 条；跨帧分类变化提示 ${r.split_cases?.filter(x=>x.semantic_flagged).length??0} 条。样本不足以宣称切分准确率。</p><p>误建议通过 ${m.false_pass} 条 · 误建议不通过 ${m.false_reject} 条。以上是现有辅助审核记录的回测，不是独立盲测准确率。</p><p>人工通过样本的分类一致：${r.category_agreement.correct} / ${r.category_agreement.count}；原分类基线 ${r.category_agreement.baseline_correct} / ${r.category_agreement.count}。</p><p>${(r.limitations||[]).map(esc).join(' ')}</p></details>`:'<p class="muted">本机抽帧检查分类、画面变化，并与其他原片的人工案例比较；不上传视频，不自动改变审核或入库结果。</p>'}`;
}

export function visualEvidence(data,s,esc){
  const r=data.visual?.report,v=r?.samples?.[s.id];const trial=trialEvidence(data,s,esc);if(!v)return trial;
  const prefix=`/api/products/${encodeURIComponent(data.product_id)}/evaluation/visual/${encodeURIComponent(r.run_id)}/`;
  const names={usable:'实验相似案例倾向通过（未达标，不作为审核结论）',unusable:'实验相似案例倾向不通过（未达标，不作为审核结论）',uncertain:'视觉案例不足，待人工核查'};
  return trial+`<details><summary>视觉核验依据${r.stale?'（已过期）':''}</summary><p>${esc(v.predicted_category?`视觉分类建议：${v.predicted_category}`:'画面核验失败，请重试')}</p><p>${esc(names[v.reference_review?.decision]||'尚无可用判断')}</p>${v.appearance_review?`<p>产品外观：${esc(names[v.appearance_review.decision])}；相似外观不等于同品牌。</p>`:''}<div class="visual-frame-strip">${(v.frames||[]).map((f,i)=>`<figure><a href="${prefix+encodeURIComponent(f.name)}" target="_blank" rel="noopener"><img loading="lazy" src="${prefix+encodeURIComponent(f.name)}" alt="${esc(f.time)}秒核验画面"></a><figcaption>${esc(f.time)} 秒<br>${esc(v.frame_categories?.[i]||'')}</figcaption></figure>`).join('')}</div><p>${(v.risks||[]).map(esc).join('；')}</p><p>${v.cut_suspects?.length?'画面跳变位置：'+v.cut_suspects.map(x=>esc(x.time)+'秒').join('、'):''}</p>${(v.reference_review?.references||[]).map(ref=>{const other=data.samples.find(x=>x.id===ref.id);return `<p>其他原片案例 ${esc(ref.id.slice(0,6))} · ${esc(other?.source_group||'')} · 人工${ref.decision==='usable'?'通过':'不通过'} · 相似度 ${(ref.similarity*100).toFixed(1)}%（不是通过概率）${other?.human?.note?' · '+esc(other.human.note):''}</p>`;}).join('')}</details>`;
}

function trialSummary(data,esc){
  const t=data.visual?.experiment;if(!t)return '';
  const rows=Object.values(t.samples||{}),done=rows.filter(x=>x.state==='checked');
  return `<details open><summary>深度识别试验 · ${done.length} 条${t.stale?'（已过期）':''}</summary><p>${esc(t.model)} · ${esc(t.summary||'小样本能力验证，未开启自动审核')}</p><p>这部分是研发对照结果，未接管审核按钮，也不修改分类或正式素材。${t.stale?'输入依据已变化，以下结果仅作历史参考。':'展开相应卡片可查看具体观察。'}</p></details>`;
}
function trialEvidence(data,s,esc){
  const t=data.visual?.experiment,x=t?.samples?.[s.id];if(!x||x.state!=='checked')return '';
  const v=x.result;
  return `<details><summary>深度识别观察${t.stale?'（已过期）':''}</summary><p>试验分类：${esc(v.category)} · 耗时 ${Number(x.seconds).toFixed(1)} 秒</p>${(v.observations||[]).map(o=>`<p>抽帧 ${esc(o.frame)}：${esc(o.text)}</p>`).join('')}<p>包装文字：${esc(v.package_text)}（模型读数，需核查）</p><p>${v.mixed_content?'提示不同内容混入，需核查切分。':'未提示内容混入；不代表切分已通过。'}</p><p>${(v.uncertainties||[]).map(esc).join('；')}</p><small>试验结果不等于审核通过，人工判断保持原样。</small></details>`;
}
