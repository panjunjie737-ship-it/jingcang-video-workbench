// Read-only evidence. All review changes continue through existing review controls.
export function casebookIsStale(cal,visual){
  return !!cal?.stale || !!visual?.stale || (cal?.casebook?.visual_run_id||null)!==(visual?.run_id||null);
}
export function casebookSummary(cal,esc){
  if(!cal?.casebook)return '';
  if(cal.stale)return '<section data-casebook><p class="muted">本地案例与质量队列已过期，请点击“根据我的记录校准”更新。</p></section>';
  const b=cal.casebook,s=b.summary,q=b.quality,c=b.classification_check;
  const decision={usable:'通过',unusable:'不通过',uncertain:'待核查'};
  const focus=id=>`<button class="quiet" data-case-focus="${esc(id)}">定位片段</button>`;
  return `<section data-casebook><h3>本地案例与重点抽查</h3>
    <p>已整理 ${s.reviewed} 条审核案例 · 分类明确 ${s.category_confirmed} 条 · 拒绝但分类尚未确认 ${s.category_unconfirmed} 条 · 已接受短片 ${s.accepted_short} 条。</p>
    <p class="muted">已读取 ${q.checked||0} 条当前画面证据；${q.cut_suspects||0} 条有跳变提示，${q.technical_exceptions||0} 条有技术异常。提示不等于不合格，原人工判断保持。</p>
    <p>已有明确分类的案例回看：${c.correct} / ${c.evaluated} 与当前视觉分类一致；不代表独立准确率。自动放行未开启。</p>
    ${localComparison(b.local_comparison,esc)}
    <details><summary>优先查看的未确认片段（${b.review_queue.length} 条）</summary><p class="muted">先列前 12 条；定位后可在原有卡片预览、下拉审核。不会因定位或浏览自动通过。</p>
      ${b.review_queue.slice(0,12).map(r=>`<p>${esc(r.category)} · ${esc(r.reasons.join('；'))} ${focus(r.id)}</p>`).join('')||'<p>当前没有待抽查片段。</p>'}</details>
    <details><summary>你的审核案例（${b.cases.length} 条）</summary>
      ${b.cases.map(r=>`<p>${esc(r.category_label||r.recorded_category||'未分类')} · ${esc(decision[r.usability]||'待核查')} · ${r.category_label?'分类已明确':'分类尚未确认'} · 已记录操作 ${r.recorded_actions} 次 ${focus(r.id)}${r.note?`<br><small>${esc(r.note)}</small>`:''}</p>`).join('')}</details>
  </section>`;
}

export function localComparison(d,esc){
  if(!d)return '';
  if(d.status!=='ready')return `<p class="muted">本地分类对照未完成：${esc(d.reason||'证据不足')}。</p>`;
  const m=d.metrics,plan=d.sample_plan||[],wrong=(d.rows||[]).filter(r=>!r.correct);
  const focus=id=>`<button class="quiet" data-case-focus="${esc(id)}">定位片段</button>`;
  return `<h4>本地案例分类对照</h4>
    <p>复用 ${d.feature_count} 条缓存，按同源与近重复分成 ${d.group_count} 组；每条验证都排除自身整组。</p>
    <p>同一批 ${m.paired_count} 条对照：案例分类 ${m.candidate_paired_correct} / ${m.paired_count}，原视觉分类 ${m.baseline_correct} / ${m.paired_count}。这是已有反馈对照，不是独立盲测，不自动改分类或审核。</p>
    <p class="muted">明确分类共 ${m.labeled} 条；${m.unsupported} 条在排除自身组后缺少同类案例，${m.missing_features} 条缺少缓存。</p>
    <details><summary>按分类查看验证与误分</summary>
      ${(d.categories||[]).map(c=>`<p>${esc(c.category)}：${c.labeled} 条明确案例 / ${c.groups} 个来源组；命中 ${c.correct} 条${!c.labeled?' · 尚无分类验证依据':''}。</p>`).join('')}
      ${wrong.map(r=>`<p>已确认 ${esc(r.expected)}；案例预测 ${esc(r.prediction||'证据不足')} ${focus(r.id)}</p>`).join('')}
    </details>
    <details><summary>本轮建议抽查（${plan.length} 条，按来源去重）</summary>
      <p class="muted">优先覆盖缺少案例的分类与未审核来源组；无需重看已通过或不通过的片段。分类仅供对照，下拉审核仍由你决定。</p>
      ${plan.length?'<button data-case-round-start class="primary">审核本轮 '+plan.length+' 条</button>':''}
      ${plan.map(r=>`<p>${esc(r.category)} · ${r.new_source_group?'未审核来源组':'已有记录的来源组'} · ${esc(r.reasons.join('；'))} ${focus(r.id)}</p>`).join('')||'<p>当前没有待抽查片段。</p>'}
    </details>`;
}
