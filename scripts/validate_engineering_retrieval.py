"""Real local retrieval measurements; no fabricated scores or API calls."""
import json
import time
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from eg_rag.knowledge import Knowledge
from eg_rag.evaluation import RetrievalEvaluation

root=Path(__file__).resolve().parents[1]
kb=Knowledge(root/'config.json');kb.index()
cases=json.loads((root/'benchmarks/electronics.json').read_text(encoding='utf-8'))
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
