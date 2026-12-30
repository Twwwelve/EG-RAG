"""Paired comparison of two *already reviewed* engineering V1 runs, offline."""
import argparse
import csv
import re
from html import escape

from scripts.engineering_benchmark import HOME, digest, load, require, suite
from scripts.engineering_score import report


def render(first, second, changed, rows):
    groups, _, _ = suite()
    prompts = {f"{group['id']}-{i}":q for group in groups for i,q in enumerate(group['turns'],1)}
    before, after = load(first/'review.json'),load(second/'review.json')
    html = ['''<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>EG Agent · V1 逐题对比</title>
<style>body{font:16px/1.7 system-ui,sans-serif;color:#223932;background:#f6f7f5;margin:32px auto;padding:0 16px;max-width:1100px}
summary{cursor:pointer;font-weight:600}small{color:#5f706a}
section,details{padding:16px;border:1px solid #d8e3df;border-radius:12px;background:white;margin:12px 0}
table{border-collapse:collapse;width:100%}td,th{padding:6px;border-bottom:1px solid #e3e9e6;text-align:right}th:first-child{text-align:left}
article{display:grid;gap:18px;grid-template-columns:1fr 1fr}div{min-width:0;overflow-wrap:anywhere}
p{white-space:pre-wrap}aside{background:#f2f5f3;padding:10px}
@media(max-width:700px){article{grid-template-columns:1fr}td,th{font-size:14px;padding:4px}}</style>
<small>EG Agent　/　独立工程评测 V1</small><h1>工程回答逐题对比</h1>
<section><table><tr><th>全批指标</th><th>基线</th><th>本次</th><th>变化</th></tr>''']
    names = ['完整答对率 %','漏答率 %','过度推断率 %','提前显示 %','多次更新 %','完成轮数',
             'Token','模型调用','预览稳定且提前','历史一致','完成中位秒数','完成 P95 秒数','首段中位秒数','首段 P95 秒数']
    for name, (_,_,x,y,delta) in zip(names,rows):
        values = ''.join('<td>'+('—' if v is None else f'{v:,.2f}')+'</td>' for v in (x,y,delta))
        html.append(f'<tr><th>{name}</th>{values}</tr>')
    html.append('</table><small>比率差按百分点计。展开题目可核对两版评分及原答，原答可能有误。</small></section>')
    for key,title in [('gained','转为通过'),('lost','出现回退'),('both_failed','均未通过'),('both_correct','均通过')]:
        html.append(f'<h2>{title} · {len(changed[key])}</h2>')
        for label in changed[key]:
            html.append(f'<details><summary>{label}　{escape(prompts[label])}</summary><article>')
            for version,path,review in [('基线',first,before),('本次',second,after)]:
                row = load(path/(label+'.json'))
                html.append(f"<div><h3>{version} · {row.get('tokens',0):,} Token · {row.get('duration',0):.2f} 秒</h3>"
                            f"<aside>{escape(review[label]['note'])}</aside><p>{escape(row.get('answer','未完成'))}</p></div>")
            html.append('</article></details>')
    (second/('vs-'+first.name+'.html')).write_text(''.join(html)+'</html>',encoding='utf-8')


def compare(first, second):
    require(first != second, 'choose distinct runs')
    _, _, lock = suite()
    records = []
    for path in (first,second):
        manifest = load(path/'manifest.json')
        require(manifest['suite']==digest(lock) and (path/'review.json').is_file(),
                'expected identical suite, initial corpus and reviewed runs')
        report(path)
        stats = load(path/'summary.json')
        with (path/'scores.csv').open(encoding='utf-8-sig', newline='') as file:
            scores = {r['id']:r for r in csv.DictReader(file)}
        records.append((manifest, stats, scores))
    (before, base, left), (after, candidate, right) = records
    require(before['model']==after['model'] and left.keys()==right.keys(), 'unpaired results')
    changed = {'gained':[], 'lost':[], 'both_correct':[], 'both_failed':[]}
    for label in left:
        was = left[label]['correct']=='True'
        now = right[label]['correct']=='True'
        key = ('both_correct' if now else 'lost') if was else ('gained' if now else 'both_failed')
        changed[key].append(label)
    rows = []
    for section in ['overall',*base['groups']]:
        def metrics(item):
            s = item['overall'] if section=='overall' else item['groups'][section]
            rates = ['correct','omitted','over','early','multi']
            return {**{k+' (%)':100*s[k]/s['n'] for k in rates},
                    **{k:s[k] for k in ['completed','tokens','calls','early_stable','history']},
                    **{k+' '+p:s[k].get(p) for k in ('duration','first') for p in ('median','p95')}}
        a,b = metrics(base),metrics(candidate)
        for metric, x in a.items():
            y = b[metric]
            delta = round(y-x,4) if None not in (x,y) else None
            rows.append([section,metric,x,y,delta])
    dest = second/('vs-'+first.name+'.csv')
    with dest.open('w',encoding='utf-8-sig',newline='') as file:
        writer = csv.writer(file)
        writer.writerow(['group','metric',first.name,second.name,'delta (pp for rates)'])
        writer.writerows(rows)
    render(first,second,changed,rows)
    print(changed)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('before')
    parser.add_argument('after')
    args = parser.parse_args()
    require(all(re.fullmatch('[a-f0-9]{12}', x) for x in (args.before,args.after)), 'invalid run ID')
    compare(HOME/args.before,HOME/args.after)
