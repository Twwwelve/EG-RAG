"""Explicit live API smoke and historical evaluator replay; never rewrite old scores."""
import json
import os
import sys
import time
from pathlib import Path
from uuid import uuid4

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from eg_rag.agent import run_query
from eg_rag.config.settings import Configuration
from eg_rag.tools.knowledge import Knowledge
from eg_rag.monitoring.runs import Monitor
from eg_rag.monitoring.review import review_answer
from eg_rag.memory.tasks import Tasks
from eg_rag.memory.workspaces import Workspaces


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true')
    parser.add_argument('--replay-history', action='store_true')
    parser.add_argument('--run-id', help='显式指定允许重评的运行记录')
    args = parser.parse_args()
    if args.replay_history and not args.run_id:
        parser.error('--replay-history 需要明确的 --run-id。')
    if not args.live:
        print('Pass --live to invoke the configured API and consume provider tokens.'); return
    settings=Configuration(ROOT/'config.json'); config=settings.read(); ws=Workspaces(settings)
    kb=Knowledge(settings.path,overrides=ws.overrides(ws.get('default')))
    report={}; started=time.monotonic()
    result=run_query(kb,'你是什么模型 介绍一下你的功能',session_id='harness_identity_'+uuid4().hex[:12])
    model=os.environ.get(config.get('model_env','EG_RAG_MODEL')) or config.get('model','')
    answer=result['answer']
    report['identity']={'answer':answer,'elapsed_seconds':round(time.monotonic()-started,2),
        'run_id':result['run_id'],'model_name_present':model.casefold() in answer.casefold(),
        'no_unsolicited_device_details':not any(s in answer for s in ('TMP117','WSON','0x48','0x49')),
        'concise':len(answer)<600,'characters':len(answer),'usage':result.get('usage')}
    print(json.dumps({'identity':report['identity']},ensure_ascii=False),flush=True)
    identity_passed=all(report['identity'][key] for key in ('model_name_present','no_unsolicited_device_details','concise'))
    if not args.replay_history:
        report.update(passed=identity_passed, historical_replay='not_requested')
        (ROOT/'runtime/harness-live-validation.json').write_text(json.dumps(report,indent=2,ensure_ascii=False),encoding='utf-8')
        print('Identity-only validation passed:',identity_passed,flush=True)
        if not identity_passed:raise SystemExit(1)
        return
    monitor=Monitor(ROOT/'runtime/observability.sqlite3')
    sample=monitor.run(args.run_id)
    # Snapshot fact source is the original recorded tool result, not new CAD claims.
    review=review_answer(sample,config)
    report['cad_review_replay']={'run_id':sample['run_id'],'previous_status':(sample.get('automatic_review') or {}).get('status'),
        'recorded_designs':len(sample.get('designs',[])),'new_review':review}
    print(json.dumps({'cad_review_replay':report['cad_review_replay']},ensure_ascii=False),flush=True)
    tasks=Tasks(ROOT/'runtime/tasks.sqlite3').list()
    report['completed_tasks']=[{k:t[k] for k in ('task_id','goal','status','gate','usage')} for t in tasks if t['status']=='completed']
    report['passed']=identity_passed and review['status']=='completed'
    target=ROOT/'runtime/harness-live-validation.json';target.write_text(json.dumps(report,indent=2,ensure_ascii=False),encoding='utf-8')
    print('Live validation passed:',report['passed'],flush=True)
    if not report['passed']:raise SystemExit(1)


if __name__=='__main__':main()
