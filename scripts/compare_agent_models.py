"""Credential-safe V4 API evaluation and publication beside real local LoRA runs."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from uuid import uuid4

import lora_curriculum as data
from train_lora_trajectories import parse_completion, stratified_subset
from lora_trajectory_report import file_info
from eg_rag.configuration import Configuration
from eg_rag.integrations.llm import api_chat
from eg_rag.observability import Monitor

ROOT=data.ROOT
LIMITS={'max_length':8192,'new_tokens':2048,'turns':6,'batch_size':4}


def evaluate_case(row, kb, tokenizer, config, call=api_chat):
    session=data.ToolSession(kb)
    messages=[{'role':'system','content':data.SYSTEM},{'role':'user','content':row['question']}]
    state=dict(id=row['id'],answer=None,raw=[],seconds=0,error=None,usage={},model_calls=[])
    started=time.monotonic()
    for turn in range(LIMITS['turns']):
        # Identical visible-context admission check, measured with the local tokenizer.
        context=tokenizer.apply_chat_template(messages,tools=data.TOOLS,tokenize=True,add_generation_prompt=True)
        if len(context)+LIMITS['new_tokens']>LIMITS['max_length']:
            state['error']='context_budget';break
        try:
            response=call(messages,config,tool_schemas=data.TOOLS,
                          max_tokens=LIMITS['new_tokens'],temperature=0)
            metrics=response.pop('_metrics')
            state['model_calls'].append(metrics)
            for key,value in (metrics.get('usage') or {}).items():
                if value is not None:state['usage'][key]=state['usage'].get(key,0)+value
            native=response.get('tool_calls') or []
            content=response.get('content') or ''
            state['raw'].append(content)
            if metrics.get('finish_reason')=='length':
                state['error']='output_budget';break
            if not native:
                calls,final=parse_completion(content)
                if calls:raise ValueError('API response used textual rather than native tool calls')
                state['answer']=final;break
            if len(native)>4:raise ValueError('Excessive tool calls')
            messages.append(response)  # Retain provider-required reasoning_content locally.
            for tool in native:
                function=tool['function']
                arguments=function['arguments']
                if isinstance(arguments,str):arguments=json.loads(arguments)
                if not isinstance(arguments,dict):raise ValueError('Invalid tool arguments')
                result=session.execute(function['name'],arguments)
                messages.append({'role':'tool','tool_call_id':tool['id'],'name':function['name'],
                                 'content':json.dumps(result,ensure_ascii=False)})
        except (ValueError,TypeError,KeyError):
            # Never serialize arbitrary provider bodies, config, request headers or secrets.
            state['error']='model_response_error';break
    else:state['error']='turn_budget'
    state.update(calls=session.calls,seconds=round(time.monotonic()-started,4))
    return state


def protocol():
    return dict(data_sha256=data.data_hashes(),limits=LIMITS,
                system_sha256=data.digest(data.SYSTEM.encode()),
                tools_sha256=data.digest(json.dumps(data.TOOLS,ensure_ascii=False,sort_keys=True).encode()),
                thinking='enabled',reasoning_effort='high',temperature=0,
                scope='V4 regression benchmark; previously evaluated, not a new holdout')


def api_evaluate(args):
    if not args.allow_api:raise ValueError('Real API evaluation requires --allow-api')
    from transformers import AutoTokenizer
    tokenizer=AutoTokenizer.from_pretrained(ROOT/'runtime/qwen15b',local_files_only=True)
    config=Configuration(args.config).read()  # Explicit one-run user authorization.
    config=dict(config,provider='deepseek',reasoning_effort='high')
    rows=stratified_subset(data.read_rows(data.DATA/'eval.jsonl'),args.limit)
    args.run_dir.mkdir(parents=True,exist_ok=True)
    path=args.run_dir/'deepseek.jsonl'
    marker=args.run_dir/'protocol.json'
    spec=protocol()
    # Public model name only; never persist the private configuration or API base.
    spec['api_model']=config.get('model','')
    if marker.exists() and json.loads(marker.read_text())!=spec:raise ValueError('Protocol changed')
    marker.write_text(json.dumps(spec,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    done=data.read_rows(path) if path.exists() else []
    ids=[p['id'] for p in done]
    if len(set(ids))!=len(ids) or set(ids)-{r['id'] for r in data.read_rows(data.DATA/'eval.jsonl')}:
        raise ValueError('Invalid resumed predictions')
    pending=[r for r in rows if r['id'] not in set(ids)]
    started=time.monotonic()
    with TemporaryDirectory() as tmp:
        kb=data.create_knowledge(Path(tmp))
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures=[pool.submit(evaluate_case,row,kb,tokenizer,config) for row in pending]
            for future in as_completed(futures):
                done.append(future.result());data.write_rows(path,done)
                print(f'API evaluated {len(done)}/120; last error={done[-1]["error"]}',flush=True)
    # Sum separate invocation wall times when resuming the 12-case pilot.
    clock=args.run_dir/'api-wall.json'
    elapsed=(json.loads(clock.read_text()) if clock.exists() else 0)+time.monotonic()-started
    clock.write_text(json.dumps(elapsed))
    print(json.dumps({'evaluated':len(done),'wall_s':round(elapsed,2)}))


def aggregate(rows, predictions, wall):
    if len(predictions)!=len(rows) or {p['id'] for p in predictions}!={r['id'] for r in rows}:
        raise ValueError('Both models must have exactly the same complete case IDs')
    result=data.summarize(rows,predictions)
    result.pop('items')
    keys=('prompt_tokens','completion_tokens','total_tokens','reasoning_tokens')
    result['usage']={k:sum(p['usage'][k] for p in predictions if k in p.get('usage',{}))
                     if all(k in p.get('usage',{}) for p in predictions) else None for k in keys}
    latencies=sorted(p['seconds'] for p in predictions)
    result.update(wall_seconds=wall,p50_seconds=latencies[math.ceil(len(latencies)*.5)-1],
                  p95_seconds=latencies[math.ceil(len(latencies)*.95)-1],
                  answer_accuracy=result['total']['correct']/len(rows),
                  strict_accuracy=result['decision_checks']['strict_correct']/len(rows),
                  calculation_input_accuracy=result['tools']['numeric_review_inputs_correct']/result['total']['numeric'] if result['total']['numeric'] else None,
                  tool_success_rate=1-result['tools']['failed_calls']/result['tools']['calls'] if result['tools']['calls'] else None,
                  errors={k:sum(p.get('error')==k for p in predictions) for k in
                          ('context_budget','output_budget','turn_budget','model_response_error')})
    result['reported_models']=sorted({c['model'] for p in predictions for c in p.get('model_calls',[]) if c.get('model')})
    result['tool_error_counts']=dict(Counter(c['result']['error'] for p in predictions for c in p['calls'] if 'error' in c['result']))
    return result


def publish(args):
    rows=data.read_rows(data.DATA/'eval.jsonl')
    spec=json.loads((args.run_dir/'protocol.json').read_text())
    if spec!={**protocol(),'api_model':spec['api_model']}:raise ValueError('Protocol changed')
    local_path=args.run_dir/'qwen.jsonl'
    local_meta=json.loads(local_path.with_suffix('.metrics.json').read_text())
    if (local_meta['data_sha256']!=data.data_hashes() or local_meta['max_length']!=8192 or
        local_meta['new_tokens']!=2048 or local_meta['turns']!=6 or local_meta['batch_size']!=4 or
        Path(local_meta['adapter']).resolve()!=(ROOT/'runtime/lora-v4-offline/expanded').resolve()):
        raise ValueError('Local evaluation protocol mismatch')
    api_rows=data.read_rows(args.run_dir/'deepseek.jsonl')
    result=dict(id=uuid4().hex,created_at=datetime.now(timezone.utc).isoformat(),scope='model_comparison',
                protocol=spec,artifacts={
                    'local_adapter':file_info(ROOT/'runtime/lora-v4-offline/expanded/adapter_model.safetensors'),
                    'local_predictions':file_info(local_path),
                    'api_predictions':file_info(args.run_dir/'deepseek.jsonl')},models={
                    'DeepSeek API':aggregate(rows,api_rows,json.loads((args.run_dir/'api-wall.json').read_text())),
                    'Qwen + LoRA':aggregate(rows,data.read_rows(local_path),None if local_meta.get('prior_segment_elapsed_unknown') else local_meta['elapsed_s'])},
                limits=['API native tokenizer usage vs local tokenizer; tokens not equivalent costs',
                        'Local LoRA trained on this tool protocol and template families; not a general model ranking',
                        'API thinking enabled high; local Qwen has no equivalent reasoning-effort control',
                        'Same visible context and output caps; native context tokenization differs',
                        'API concurrent4 vs local GPU batch4; per-case local latency is concurrent batch latency',
                        'No natural-language reason semantic grading; no new independent holdout'])
    result['models']['Qwen + LoRA'].update(
        measured_batch_generation_s=local_meta.get('measured_batch_generation_s'),
        resumed_cases=local_meta.get('resumed_cases',0),
        current_segment_elapsed_s=local_meta['elapsed_s'])
    result['local_runtime']={k:local_meta[k] for k in ('gpu','packages','seed','usage_basis')}
    if local_meta.get('prior_segment_elapsed_unknown'):
        result['limits'].append('Local process interrupted after saved cases; full wall time unknown; reported generation sum excludes downtime/loading/tools')
        backup=args.run_dir/'qwen.disconnected-64.jsonl'
        result['artifacts']['recovered_checkpoint' if backup.exists() else 'recovery_protocol']=file_info(
            backup if backup.exists() else local_path.with_suffix('.protocol.json'))
    (args.run_dir/'comparison.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    Monitor(ROOT/'runtime/observability.sqlite3').save_evaluation(result)
    public=ROOT/'lora-data/v4/model-comparison.json'
    public.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(result,ensure_ascii=False))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode',choices=['api','publish'])
    parser.add_argument('--run-dir',type=Path,default=ROOT/'runtime/model-comparison-v1')
    parser.add_argument('--config',type=Path,default=ROOT/'config.json')
    parser.add_argument('--allow-api',action='store_true')
    parser.add_argument('--limit',type=int,default=0)
    args=parser.parse_args()
    data.validate_frozen()
    if args.limit not in (0,12):parser.error('Use 12-case pilot or complete benchmark')
    if args.mode=='api':api_evaluate(args)
    else:publish(args)


if __name__=='__main__':main()
