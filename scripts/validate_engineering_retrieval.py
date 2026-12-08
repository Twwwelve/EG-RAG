"""Real local retrieval measurements; no fabricated scores or API calls."""
import json
import time
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from eg_rag.tools.knowledge import Knowledge
from eg_rag.monitoring.retrieval import RetrievalEvaluation

root=Path(__file__).resolve().parents[1]
def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=root/'config.example.json')
    parser.add_argument('--cases', type=Path, default=root/'benchmarks/electronics.json')
    args = parser.parse_args()
    if not args.cases.is_file():
        parser.error('请通过 --cases 提供有效的检索标注集。')
    (root/'benchmarks').mkdir(exist_ok=True)
    kb=Knowledge(args.config);kb.index()
    cases=json.loads(args.cases.read_text(encoding='utf-8'))
    evaluator=RetrievalEvaluation(kb)
    start=time.monotonic();kb.search('TMP117 bypass capacitor',strategy='adaptive')
    warmup=time.monotonic()-start
    results=[]
    for strategy in ('hybrid','adaptive'):
        r=evaluator.run(cases,5,strategy=strategy)
        results.append(r)
        print(json.dumps({'strategy':strategy,**r['metrics']}),flush=True)
    result={'warmup_seconds':warmup,'strategies':results}
    if len({r['corpus_hash'] for r in results})!=1:raise RuntimeError('Corpus changed during evaluation')
    (root/'benchmarks/engineering-comparison.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print('Saved benchmarks/engineering-comparison.json',flush=True)


if __name__ == '__main__':
    main()
