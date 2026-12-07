/* Automatic production quality monitoring. */
(() => {
  let snapshot, selected = null, detail = null, revision = '', refreshing = false;
  const number = n => n == null ? '—' : n.toLocaleString(undefined, {maximumFractionDigits:2});
  const percent = n => n == null ? '—' : `${(n*100).toFixed(1)}%`;
  const statuses = {completed:'完成',failed:'失败',running:'执行中',queued:'等待中',interrupted:'中断',skipped:'未评审'};
  const qualityNames = {pass:'自动检查通过',warning:'风险提示',fail:'发现冲突',unassessed:'尚未评估'};
  const version = r => JSON.stringify([r.status,r.automatic_review]);
  function error(message='') { $('#monitor-error').textContent=message; $('#monitor-error').classList.toggle('hidden',!message); }
  function cards(values) {
    const target=$('#monitor-summary'); target.replaceChildren();
    for(const [label,value] of values) {const card=element('div','metric-card'); card.append(element('span','',label),element('strong','',value)); target.append(card);}
  }
  function renderRuns(runs) {
    const grid=element('table','monitor-table'), head=element('tr'), header=element('thead'), body=element('tbody');
    ['问题 / 查看详情','状态','质量状态','自动评审','证据支持度','Tokens','耗时'].forEach(t=>head.append(element('th','',t)));
    header.append(head); grid.append(header);
    const filter=$('#monitor-filter').value, query=$('#monitor-search').value.trim().toLowerCase();
    for(const run of runs.filter(r=>(filter==='all'||(filter==='attention'?r.quality.alerts.length>0:r.quality.state==='unassessed'))&&(!query||r.question.toLowerCase().includes(query)))) {
      const row=element('tr'), question=element('td'), button=element('button','run-link',run.question||'恢复执行');
      button.title=run.question; button.onclick=()=>selectRun(run.run_id); button.setAttribute('aria-pressed',String(run.run_id===selected)); question.append(button);
      if(run.benchmark_case) question.append(element('small','monitor-note',['实测',run.benchmark_case,run.benchmark_model].filter(Boolean).join(' · ')));
      row.append(question);
      const auto=run.automatic_review;
      for(const value of [statuses[run.status]||run.status,qualityNames[run.quality?.state]||'尚未评估',statuses[auto?.status]||'未评审',percent(auto?.faithfulness),number(run.usage.total_tokens),`${number(run.latency_ms/1000)} s`]) row.append(element('td','',value));
      body.append(row);
    }
    grid.append(body); $('#monitor-runs').replaceChildren(grid);
    if(!runs.length) $('#monitor-runs').append(element('p','monitor-note','新问答运行后会出现在这里。'));
  }
  async function selectRun(id) {
    selected=id; error();
    try {
      const run=await api(`/api/monitor/runs/${encodeURIComponent(id)}`);
      if (selected!==id) return;
      detail=run; renderDetail(detail);
    } catch(e) {if(selected===id) error(e.message);}
  }
  function renderDetail(run) {
    revision=version(run); const box=$('#run-quality-detail'); box.replaceChildren();
    box.append(element('h3','','运行详情'),element('p','',run.question),element('pre','quality-answer',run.answer||'回答尚未完成或旧记录没有快照。'));
    if(run.error) box.append(element('p','quality-alert',run.error));
    const auto=run.automatic_review; box.append(element('h3','',qualityNames[run.quality?.state]||'尚未评估'));
    for(const alert of run.quality?.alerts||[]) box.append(element('p','quality-alert',alert.reason));
    box.append(element('p','monitor-note',`状态：${statuses[auto?.status]||'未评审'} · 证据支持度 ${percent(auto?.faithfulness)} · 回答相关性 ${percent(auto?.relevance)} · 评审 Tokens ${number(auto?.usage?.total_tokens)}`));
    if(auto?.reason||auto?.error) box.append(element('p','',auto.reason||auto.error));
    if(auto?.status==='completed') box.append(element('p','monitor-note',`召回相关性 ${percent(auto.context_relevance)} · 工程条件 ${ {consistent:'与证据一致',conflict:'存在冲突',unknown:'证据不足',not_applicable:'不适用'}[auto.conditions]||'未评估' }`));
    if(auto?.context_truncated) box.append(element('p','monitor-note','评审输入有截断，分数只反映已提供的内容。'));
    for(const claim of auto?.claims||[]) {
      const item=element('details','case-hits'), label={supported:'有证据支持',unsupported:'与证据矛盾',uncertain:'待核实'}[claim.verdict];
      item.append(element('summary','',`${label} · ${claim.text}`),element('p','',claim.reason));
      if(claim.quote) item.append(element('p','',`[${claim.evidence_id}] ${claim.quote}`)); box.append(item);
    }
    for(const turn of run.circuit_trace||[]) {
      const panel=element('details','case-hits');
      const lookups=turn.steps.filter(s=>s.name==='search_knowledge').length;
      const reads=turn.steps.filter(s=>s.name==='read_evidence').length;
      const title=turn.round ? `模型第 ${turn.round} 轮${turn.final_answer?' · 最终答复':''}` : '编排预检';
      panel.append(element('summary','',[title,turn.model,`检索 ${lookups} 次`,`回读 ${reads} 次`].filter(Boolean).join(' · ')));
      for(const step of turn.steps) {
        if(step.name==='review_circuit_claim') {
          panel.append(element('strong','',step.method||'电路核查'));
          if(step.source_id) panel.append(element('p','',`核查片段 · ${step.source_id}`));
          if(step.inputs.length) panel.append(element('p','',`${step.accepted?'工具确认的输入':'提交的输入'} · ${step.inputs.map(i=>`${i.field} = ${i.value} ${i.unit||''}`).join('，')}`));
          if(step.requirements) panel.append(element('p','',`器件筛选条件 · ${JSON.stringify(step.requirements)}`));
          if(step.numeric_claim) panel.append(element('p','',`比较目标 · ${JSON.stringify(step.numeric_claim)}`));
          if(step.result) {
            const fields=Object.entries(step.result).map(([field,value])=>{
              const unit=step.result_units?.[field];
              return [field,'=',value,unit==='boolean'?'':unit].filter(v=>v!==undefined && v!=='').join(' ');
            });
            panel.append(element('pre','quality-answer',fields.join('\n')));
          }
        } else {
          panel.append(element('strong','',step.query||step.chunk_id||step.name));
          if(step.part) panel.append(element('p','',`型号条件 · ${step.part}`));
          for(const hit of step.hits) panel.append(element('p','',`${hit.path} · ${hit.heading} [${hit.id}]`),element('pre','quality-answer',hit.excerpt));
          if(!step.hits.length&&!step.error) panel.append(element('p','monitor-note','未命中片段'));
        }
        if(step.error) panel.append(element('p','quality-alert',step.error));
      }
      box.append(panel);
    }
    const sources=element('details','case-hits'); sources.append(element('summary','',`本轮引用证据 · ${run.evidence?.length||0}`));
    for(const source of run.evidence||[]) sources.append(element('p','',`${source.path||source.title||''} · ${source.heading||''} [${source.id}]`),element('pre','quality-answer',source.text||''));
    box.append(sources);
    const trace=element('details','case-hits'); trace.append(element('summary','','模型与工具耗时'));
    for(const model of run.model_spans||[]) trace.append(element('p','',`${model.model||'模型调用'} · ${number(model.latency_ms)} ms · 重试 ${model.retries||0}`));
    for(const tool of run.tools||[]) trace.append(element('p','',`${tool.name} · ${number(tool.latency_ms)} ms · ${tool.failed?'失败':'完成'}`));
    box.append(trace);
    if(auto?.model) box.append(element('p','monitor-note',`评估模型 ${auto.model} · ${auto.prompt_version||'旧版'} · 耗时 ${number(auto.latency_ms/1000)} s · 尝试 ${auto.attempt||1} 次`));
  }
  async function refresh() {
    if(refreshing) return; refreshing=true;
    try {
      snapshot=await api('/api/monitor'); const s=snapshot.summary;
      renderComparisons();
      cards([['自动检查通过率',percent(s.auto_pass_rate)],['评估覆盖率',percent(s.assessment_coverage)],
        ['已评估 / 完成问答',`${s.assessed_runs} / ${s.completed_runs}`],['异常运行',number(s.attention_runs)],
        ['证据支持度',percent(s.automatic_faithfulness)],['回答相关性',percent(s.automatic_relevance)],
        ['等待 / 评估失败',`${s.pending_reviews} / ${s.failed_reviews}`],['Agent Tokens',number(s.usage.total_tokens)],
        ['评估 Tokens（额外）',number(s.review_tokens)],['引用 ID 有效率',percent(s.citation_validity)],
        ['运行成功率',percent(s.success_rate)],['P50 / P95 响应',`${number(s.p50_latency_ms==null?null:s.p50_latency_ms/1000)} / ${number(s.p95_latency_ms==null?null:s.p95_latency_ms/1000)} s`]]);
      renderTrends(); renderAlerts();
      renderRuns(snapshot.runs);
      const current=snapshot.runs.find(r=>r.run_id===selected);
      if(current&&!$('#run-quality-detail').contains(document.activeElement)&&version(current)!==revision) await selectRun(selected);
    } catch(e) {error(e.message);} finally {refreshing=false;}
  }
  function renderTrends() {
    const target=$('#monitor-trend'); target.replaceChildren();
    for(const day of snapshot.trends) {
      const item=element('div','trend-day'); const bar=element('div','trend-bar');
      bar.style.height=`${day.pass_rate==null?2:Math.max(2,day.pass_rate*72)}px`;
      bar.title=`${day.day} · ${day.assessed}/${day.runs} 已评估 · 通过率 ${percent(day.pass_rate)}`;
      item.append(element('span','',percent(day.pass_rate)),bar,element('span','',day.day.slice(5))); target.append(item);
    }
    if(!snapshot.trends.length) target.append(element('p','monitor-note','问答完成后自动累计趋势。'));
  }
  function renderComparisons() {
    const target=$('#model-comparisons'); target.replaceChildren();
    const result=(snapshot.model_comparisons||[])[0];
    if(!result) return;
    target.append(element('h3','','模型对照'),element('p','monitor-note',`${result.created_at} · 同题、同资料、同工具 · V4 回归集`));
    const table=element('table','monitor-table'),head=element('thead'),tr=element('tr'),body=element('tbody');
    ['模型','答案正确','全链路正确','计算输入','工具成功率','Tokens','P50 / P95','整批耗时'].forEach(t=>tr.append(element('th','',t)));
    head.append(tr);table.append(head);
    for(const [name,r] of Object.entries(result.models)) {
      const row=element('tr');
      [name,`${r.total.correct}/${r.total.n}`,`${r.decision_checks.strict_correct}/${r.total.n}`,
        `${r.tools.numeric_review_inputs_correct}/${r.total.numeric}`,percent(r.tool_success_rate),
        number(r.usage.total_tokens),`${number(r.p50_seconds)} / ${number(r.p95_seconds)} s`,
        r.wall_seconds==null?`生成 ${number(r.measured_batch_generation_s)} s`:`${number(r.wall_seconds)} s`]
        .forEach(t=>row.append(element('td','',t)));
      body.append(row);
    }
    table.append(body);target.append(table);
    const details=element('details');details.append(element('summary','','用量与评测范围'));
    for(const [name,r] of Object.entries(result.models)) details.append(element('p','monitor-note',`${name} · 输入 ${number(r.usage.prompt_tokens)} · 输出 ${number(r.usage.completion_tokens)} · 推理 ${number(r.usage.reasoning_tokens)}`));
    details.append(element('p','monitor-note','Token 使用各自 tokenizer；本地耗时包含并行批生成。中断恢复时仅显示可核实的生成累计，不补造完整墙钟时间。数值按工具核验，文字理由未评分。'));
    target.append(details);
  }
  function renderAlerts() {
    const target=$('#monitor-alerts'); target.replaceChildren();
    const groups=new Map();
    for(const alert of snapshot.alerts) {
      if(!groups.has(alert.run_id)) groups.set(alert.run_id,{question:alert.question,reasons:[]});
      groups.get(alert.run_id).reasons.push(alert.reason);
    }
    for(const [id,alert] of [...groups].slice(0,8)) {
      const button=element('button','alert-row'); button.append(element('strong','',alert.question),element('span','',alert.reasons.join(' · ')));
      button.onclick=()=>selectRun(id); target.append(button);
    }
    if(!groups.size) target.append(element('p','monitor-note','当前未触发异常规则。未评估的问答不计为通过。'));
  }
  $('#monitor-filter').onchange=()=>{if(snapshot) renderRuns(snapshot.runs);};
  $('#monitor-search').oninput=()=>{if(snapshot) renderRuns(snapshot.runs);};
  $('#monitor-button').onclick=()=>{setSidebar(false); $('#monitor-dialog').showModal(); error(); refresh();};
  $('#close-monitor').onclick=()=>$('#monitor-dialog').close();
  $('#refresh-monitor').onclick=()=>{error(); refresh();};
  setInterval(()=>{if($('#monitor-dialog').open&&!document.hidden) refresh();},3000);
  $('#export-monitor').onclick=()=>{const url=URL.createObjectURL(new Blob([JSON.stringify({...snapshot,selected_run:detail},null,2)],{type:'application/json'})); const link=element('a'); link.href=url; link.download='agent-runtime-monitor.json'; link.click(); setTimeout(()=>URL.revokeObjectURL(url),1000);};
})();
