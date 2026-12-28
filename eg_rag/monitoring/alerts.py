"""Automatic quality gates and trend aggregation, without ground-truth claims."""
from collections import defaultdict

POLICY = {'faithfulness_min':.8,'relevance_min':.7,'context_relevance_min':.5,
          'latency_ms_max':30000,'tokens_max':12000}


def assess(run):
    review=run.get('automatic_review') or {}
    alerts=[]; state='unassessed'; reasons=[]
    def flag(kind,reason): alerts.append({'kind':kind,'reason':reason})
    if run['status'] in {'failed','interrupted'}: flag('execution','运行失败或中断')
    if run.get('tool_failures',0): flag('tool','工具调用失败')
    if run.get('empty_retrievals',0): flag('retrieval','知识检索返回空结果')
    if run.get('retrieval_failures'): flag('retrieval','资料检索失败')
    if run.get('retrieval_fallbacks'): flag('retrieval','检索组件不可用，已降级')
    if any(s.get('stage')=='electrical' and s.get('passed') is False for s in run.get('support_checks',[])):
        flag('quality','电气条件不满足或待核实，已暂缓交付')
    if any(s.get('stage')=='engineering' and s.get('passed') is False for s in run.get('support_checks',[])):
        flag('quality','工程事实与回执不一致，已拦截')
    if run.get('citations',0)>run.get('valid_citations',0): flag('citation','存在未知证据引用')
    if run.get('latency_ms',0)>POLICY['latency_ms_max']: flag('latency','响应超过30秒')
    if (run.get('usage',{}).get('total_tokens') or 0)>POLICY['tokens_max']: flag('tokens','单轮用量超过12000 Tokens')
    if review.get('status')=='completed':
        state='pass'
        requires = review.get('needs_evidence') is True or run.get('retrieval_calls',0)>0 or run.get('citations',0)>0
        if review.get('relevance',0)<POLICY['relevance_min']: reasons.append('回答相关性低于阈值')
        if review.get('context_relevance') is not None and review['context_relevance']<POLICY['context_relevance_min']: reasons.append('召回证据相关性低')
        if review.get('conditions')=='conflict' or any(c['verdict']=='unsupported' for c in review.get('claims',[])):
            state='fail'; reasons.append('发现事实或工程条件冲突')
        if requires:
            if review.get('faithfulness') is None: reasons.append('器件事实缺少可核验证据')
            elif review['faithfulness']<POLICY['faithfulness_min']: reasons.append('证据支持度低于阈值')
            if review.get('conditions') in {None,'unknown'}: reasons.append('工程条件未能确认')
        if review.get('context_truncated'): reasons.append('评估输入发生截断')
        if review.get('validation_issues'): reasons.append('评审判定存在未通过的原文摘录检查')
        if state!='fail' and reasons: state='warning'
        for reason in reasons: flag('quality',reason)
    elif review.get('status') in {'failed','interrupted'}:
        flag('evaluator','自动评估失败或中断')
    return {'state':state,'scope':'evidence_and_relevance' if run.get('retrieval_calls',0) or run.get('citations',0) or review.get('needs_evidence') else 'relevance',
            'alerts':alerts,'reasons':reasons,'policy_version':'online-gates-v1'}


def report(runs):
    for run in runs: run['quality']=assess(run)
    completed=[r for r in runs if r['status']=='completed']
    scored=[r for r in completed if (r.get('automatic_review') or {}).get('status')=='completed']
    alerts=[{'run_id':r['run_id'],'question':r['question'],'started_at':r['started_at'],**a}
            for r in runs for a in r['quality']['alerts']]
    days=defaultdict(list)
    for r in runs: days[r['started_at'][:10]].append(r)
    trends=[]
    for day,group in sorted(days.items())[-14:]:
        judged=[r for r in group if r['quality']['state']!='unassessed']
        support=[r['automatic_review']['faithfulness'] for r in judged if r['automatic_review'].get('faithfulness') is not None]
        trends.append({'day':day,'runs':len(group),'assessed':len(judged),'pass_rate':sum(r['quality']['state']=='pass' for r in judged)/len(judged) if judged else None,
                       'faithfulness':sum(support)/len(support) if support else None,
                       'latency_ms':sum(r['latency_ms'] for r in group)/len(group)})
    summary={'auto_pass_rate':sum(r['quality']['state']=='pass' for r in scored)/len(scored) if scored else None,
             'assessment_coverage':len(scored)/len(completed) if completed else None,
             'assessed_runs':len(scored),'completed_runs':len(completed),
             'attention_runs':sum(bool(r['quality']['alerts']) for r in runs),'alert_count':len(alerts),
             'pending_reviews':sum((r.get('automatic_review') or {}).get('status') in {'queued','running'} for r in runs),
             'failed_reviews':sum((r.get('automatic_review') or {}).get('status') in {'failed','interrupted'} for r in runs)}
    return summary,alerts,trends
