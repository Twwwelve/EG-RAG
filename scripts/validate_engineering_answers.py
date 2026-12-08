"""Exercise actual DeepSeek Agent runs, saving outputs for source-based review."""
import json
import sys
import time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from eg_rag.tools.knowledge import Knowledge
from eg_rag.agent import run_query

root=Path(__file__).resolve().parents[1]
questions=[
 ('temperature','TMP117 在 150 °C 时最低供电是多少？70 °C 时呢？请保留温度条件，简短回答并引用。'),
 ('bypass','TMP117 旁路电容用多大、接在哪里？简短回答并引用。'),
 ('variants','比较 LM358A 与 LM358BA 的典型增益带宽，是否相同？简短回答并引用。'),
 ('package','TMP117 WSON-6 的 V+ 是第几脚？若当前证据不足，请指出缺口，不能用另一封装的脚号代替。')]
def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true', help='明确允许真实 API 请求')
    parser.add_argument('--config', type=Path, default=root/'config.example.json')
    args = parser.parse_args()
    if not args.live:
        parser.error('真实问答检查需要 --live；私有配置须显式通过 --config 指定。')
    (root/'benchmarks').mkdir(exist_ok=True)
    out=[]
    for strategy in ('hybrid','adaptive'):
        kb=Knowledge(args.config,overrides={'retrieval_strategy':strategy})
        kb.search('TMP117 bypass capacitor',strategy=strategy)
        for name,question in questions:
            start=time.monotonic()
            result=run_query(kb,question)
            row={'case':name,'strategy':strategy,'elapsed_seconds':round(time.monotonic()-start,3),**result}
            out.append(row)
            (root/'benchmarks/engineering-answers.json').write_text(json.dumps(out,ensure_ascii=False,indent=2),encoding='utf-8')
            print(json.dumps({'case':name,'strategy':strategy,'seconds':row['elapsed_seconds'],'answer':result['answer']},ensure_ascii=True),flush=True)


if __name__ == '__main__':
    main()
