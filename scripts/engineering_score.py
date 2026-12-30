"""Offline, rubric-based scoring. Never send answers back to the tested model."""
import argparse
import csv
from html import escape
import json
import math
import re
from collections import Counter
from statistics import median

from scripts.engineering_benchmark import HOME, MODEL, digest, isolation, load, require, save, suite


def assess(row, rule, rating):
    marks = rating['points']
    require(isinstance(marks, str) and len(marks)==len(rule['points']) and set(marks)<=set('+-?'),
            'invalid points: '+row['id'])
    require(type(rating['over']) is bool and type(rating['extra_error']) is bool and rating['note'].strip(),
            'missing review: '+row['id'])
    ok = row['status']=='completed'
    citation = not rule['retrieval'] or bool(row.get('local') and row.get('sources'))
    omission = not ok or '?' in marks
    correct = ok and not omission and '-' not in marks and not rating['extra_error'] and not rating['over']
    correct = correct and citation and not row.get('missing_refs')
    return dict(id=row['id'], correct=correct, omitted=omission, over=rating['over'],
                missing=len(marks) if not ok else marks.count('?'), points=len(marks),
                evidence=citation and not row.get('missing_refs'), complete=ok,
                marks=marks, correct_points=marks.count('+') if ok else 0,
                extra_error=rating['extra_error'], **{key:row.get(key) for key in
                ('duration','first','updates','stable','tokens','calls','dense','local','rerank','fallback','history')})


def summary(rows):
    good = [r for r in rows if r['complete']]
    def total(k):
        return sum(r[k] for r in good)
    def timing(k):
        values = sorted(r[k] for r in good)
        if not values:
            return {}
        return dict(total=round(sum(values),4), median=round(median(values),4),
                    p95=values[math.ceil(len(values)*0.95)-1])
    return dict(n=len(rows), completed=len(good),
                **{k:sum(r[k] for r in rows) for k in ('correct','omitted','over','missing','points','correct_points')},
                **{k:total(k) for k in ('calls','tokens','dense','local','rerank','fallback','stable','history')},
                early=sum(r['updates']>0 for r in good), multi=sum(r['updates']>1 for r in good),
                early_stable=sum(r['updates']>0 and r['stable'] for r in good),
                duration=timing('duration'), first=timing('first'))


def receipts(folder, rows):
    stages, tools, truncated = Counter(), Counter(), []
    for row in rows:
        if row['status'] != 'completed':
            continue
        events = load(folder/'runtime/runs'/(row['run_id']+'.json'))['events']
        replies = [e['metrics'] for e in events if e['kind']=='model_response']
        require(replies and len(replies)==row['calls'] and all(m['model']==MODEL for m in replies)
                and sum(m['usage']['total_tokens'] for m in replies)==row['tokens']
                and events[-1].get('answer')==row['answer'], 'receipt mismatch: '+row['id'])
        tools.update(e['name'] for e in events if e['kind']=='tool_result')
        for m in replies:
            stages[m['stage']] += m['usage']['total_tokens']
            if m.get('finish_reason')=='length':
                truncated.append([row['id'],m['stage']])
    return dict(stage_tokens=stages, tools=tools, truncated=truncated)


def render(folder, groups, rubric, rows, review, scored, stats, breakdown, audit):
    def fmt(t):
        return '—' if t is None else f'{t:.2f} s'
    def rate(k):
        return f"{stats[k]}/{stats['n']} · {stats[k]/stats['n']:.1%}"
    html = ['''<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>EG Agent 工程评测 v1</title>
<style>body{font:16px/1.7 system-ui,sans-serif;background:#f5f6f3;color:#243a35;max-width:1040px;margin:36px auto;padding:0 16px}
header{border-bottom:2px solid #395f52}small{color:#566764}details,section{padding:16px;margin:12px 0;background:white;border:1px solid #ccd9d0;border-radius:12px}
summary{cursor:pointer;font-weight:600}article{white-space:pre-wrap;overflow-wrap:anywhere;background:#f4f6f5;padding:16px}
table{width:100%;white-space:nowrap}th,td{text-align:right;padding:4px 10px;border-bottom:1px solid #dde6de}
section{overflow:auto}th:first-child{text-align:left}.pass{color:#186552}.fail{color:#a83f23}li{margin:6px 0}h2{font-size:20px}a{color:#215f69}</style>
<header><small>EG Agent　/　工程评测 v1　/　DeepSeek Flash</small><h1>独立工程问答基线</h1></header>''',
            f"<section>完整答对　{rate('correct')}　 ·　漏答　{rate('omitted')}　 ·　过度推断　{rate('over')}<br>",
            f"{stats['tokens']:,} tokens　·　{stats['calls']} 次调用　·　首段中位数 {fmt(stats['first'].get('median'))}　·　完成中位数 {fmt(stats['duration'].get('median'))}<br>",
            f"正文提前显示 {stats['early']} 轮　·　多次更新 {stats['multi']} 轮　·　提前显示且前缀稳定 {stats['early_stable']} 轮<br>",
            f"正确要点 {stats['correct_points']}/{stats['points']}　·　历史一致 {stats['history']} 轮　·　模型截断 {len(audit['truncated'])} 次</section>",
            '<section><table><tr><th>类别</th><th>答对 / 总轮数</th><th>漏答</th><th>过度推断</th><th>Token</th><th>完成中位数</th></tr>']
    for category, item in breakdown.items():
        html.append(f"<tr><th>{escape(category)}</th><td>{item['correct']}/{item['n']}</td><td>{item['omitted']}</td><td>{item['over']}</td><td>{item['tokens']:,}</td><td>{fmt(item['duration'].get('median'))}</td></tr>")
    html += ['</table><small>追问跨类别统计，不重复计入总数。</small></section>',
            '<p>展开每轮核对题设、逐项判据和原答。漏答和过度推断可重叠。原答可能有误，不能作为施工或实测依据。未提前显示正文时以完成时间计首段。</p>']
    by_id = {r['id']:r for r in rows}
    for group in groups:
        html.append('<h2>'+escape(group['category']+' · '+group['name'])+'</h2>')
        for i, q in enumerate(group['turns'],1):
            label = group['id']+'-'+str(i)
            r, grade, score, rule = by_id[label], review[label], scored[label], rubric[label]
            badges = [name for name,k in [('漏答','omitted'),('过度推断','over')] if score[k]]
            if not score['evidence']:
                badges.append('引用不满足要求')
            if grade['extra_error'] or '-' in grade['points']:
                badges.append('有误')
            status = '通过' if score['correct'] else ' · '.join(badges) or '未通过'
            html.append(f'<details><summary class="{"pass" if score["correct"] else "fail"}">{label}　{status}　·　{escape(q)}</summary>')
            html.append('<p>'+escape(grade['note'])+'</p><ul>')
            if score['stable'] is False:
                html.append('<li class="fail">预览出现回退或与终稿前缀不一致</li>')
            for turn, stage in audit['truncated']:
                if turn == label:
                    html.append('<li class="fail">模型截断 · '+escape(stage)+'</li>')
            for mark, criterion in zip(grade['points'],rule['points']):
                html.append('<li>'+{'+':'符合','-':'有误','?':'缺失'}[mark]+'　'+escape(criterion)+'</li>')
            basis = ' '.join(f'<a href="{escape(v)}">核对资料</a>' if v.startswith('https://') else escape(v)
                             for v in rule['basis'].split())
            html.append('</ul><p>'+basis+(' · 要求本轮查库' if rule['retrieval'] else '')+'</p>')
            html.append(f'<small>首段 {fmt(score["first"])} · 完成 {fmt(score["duration"])} · {score["updates"]} 次更新 · {score["calls"]} 次调用 · {score["tokens"]} tokens · 向量候选返回 {score["dense"]} 次</small>')
            html.append('<article>'+escape(r.get('answer','无已提交答案'))+'</article></details>')
    (folder/'review.html').write_text(''.join(html)+'</html>', encoding='utf-8')


def report(folder):
    groups, rubric, lock = suite()
    manifest = load(folder/'manifest.json')
    labels = [f"{g['id']}-{i}" for g in groups for i in range(1,len(g['turns'])+1)]
    rows = [load(folder/(label+'.json')) for label in labels]
    require(manifest['suite']==digest(lock) and manifest['rows']==digest(rows)
            and [r['id'] for r in rows]==labels, 'run or suite changed')
    counts = isolation(folder, rows)
    audit = receipts(folder, rows)
    path = folder/'review.json'
    if not path.exists():
        save(path, {k:dict(points='.'*len(rule['points']),over=None,extra_error=None,note='')
                    for k,rule in rubric.items()})
        print('Created an ungraded review sheet in the isolated directory.')
        return
    review = load(path)
    require(review.keys()==rubric.keys(), 'incomplete review')
    items = {r['id']:assess(r,rubric[r['id']],review[r['id']]) for r in rows}
    all_rows = list(items.values())
    stats = summary(all_rows)
    categories = {g['id']:g['category'] for g in groups}
    breakdown = {cat:summary([r for r in all_rows if categories[r['id'][:3]]==cat])
                 for cat in sorted(set(categories.values()))}
    breakdown['追问'] = summary([r for r in all_rows if not r['id'].endswith('-1')])
    stats['sessions_passed'] = sum(all(r['correct'] for r in all_rows if r['id'].startswith(k)) for k in categories)
    save(folder/'summary.json',dict(overall=stats, groups=breakdown, monitors=counts, review=digest(review), audit=audit))
    with (folder/'scores.csv').open('w',encoding='utf-8-sig',newline='') as file:
        writer = csv.DictWriter(file,fieldnames=list(all_rows[0]))
        writer.writeheader()
        writer.writerows(all_rows)
    render(folder, groups, rubric, rows, review, items, stats, breakdown, audit)
    print(json.dumps(stats,ensure_ascii=False))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run')
    run = parser.parse_args().run
    require(re.fullmatch('[a-f0-9]{12}', run), 'invalid run identifier')
    report(HOME/run)
