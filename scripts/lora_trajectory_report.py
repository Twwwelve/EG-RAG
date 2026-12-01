"""Publish verified aggregate metrics, keeping model weights and raw runs local."""
import argparse
from collections import Counter
import json
from pathlib import Path

from lora_trajectories import DATA, ROOT, SYSTEM, TOOLS, digest, read_rows, sources, valid_answer
from train_lora_trajectories import summarize
from lora_diagnose import diagnose


def file_info(path):
    import hashlib
    hasher=hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''):
            hasher.update(block)
    return {'filename':path.name,'bytes':path.stat().st_size,'sha256':hasher.hexdigest()}


def aggregate(baseline, adapted, training, model):
    rows=read_rows(DATA/'eval.jsonl')
    hashes={name:digest((DATA/name).read_bytes().replace(b'\r\n',b'\n'))
            for name in ('sources.json','train.jsonl','dev.jsonl','eval.jsonl')}
    train=json.loads((training/'run.json').read_text(encoding='utf-8'))
    if train['data_sha256']!=hashes or train['steps']!=150:
        raise ValueError('Training data changed or the planned two epochs did not finish')
    runs={}
    for label,path in [('base',baseline),('adapter',adapted)]:
        recorded=json.loads(path.with_suffix('.metrics.json').read_text(encoding='utf-8'))
        predictions=read_rows(path)
        recalculated=summarize(rows,predictions)
        if recorded['data_sha256']!=hashes or recorded['split']!='eval' or any(recorded[k]!=v for k,v in recalculated.items()):
            raise ValueError('Evaluation scores/data do not match the saved predictions')
        runs[label]={k:v for k,v in recorded.items() if k!='items'}
        strict={item['id']:item['structured_ok'] for item in recalculated['items']}
        runs[label]['failure_breakdown']={
            'context_budget':sum(p.get('error')=='context_budget' for p in predictions),
            'turn_budget':sum(p.get('error')=='turn_budget' for p in predictions),
            'parse_or_call_format':sum(p.get('error') not in (None,'context_budget','turn_budget') for p in predictions),
            'invalid_final_fields':sum(p.get('error') is None and not valid_answer(p['answer']) for p in predictions),
            'valid_but_wrong_fields':sum(valid_answer(p['answer']) and not strict[p['id']] for p in predictions),
        }
        calls=[call for prediction in predictions for call in prediction['calls']]
        runs[label]['tool_error_counts']=dict(Counter(c['result']['error'] for c in calls
                          if isinstance(c['result'],dict) and 'error' in c['result']))
        runs[label]['calculation_attempts']=dict(Counter(c['arguments'].get('calculation','unspecified')
                          for c in calls if c['name']=='review_circuit_claim'))
        runs[label]['expired_literal_reads']=sum(c['name']=='read_evidence' and
                          c['arguments'].get('chunk_id')=='expired-evidence' for c in calls)
        runs[label]['predictions']=file_info(path)
        fields=diagnose(rows,[{'id':p['id'],'raw':p.get('raw',[''])[-1] if p.get('raw') else ''}
                             for p in predictions])
        runs[label]['posthoc_fields']={k:v for k,v in fields.items() if k!='items'}
    if runs['base']['adapter']!='None' or Path(runs['adapter']['adapter']).resolve()!=training.resolve():
        raise ValueError('Model comparison does not use the intended base/selected adapter')
    for key in ('seed','max_length','batch_size','new_tokens','turns','data_sha256','packages'):
        if runs['base'][key]!=runs['adapter'][key]:
            raise ValueError('Comparison settings differ: '+key)
    dataset_summary={}
    for split in ('train','dev','eval'):
        examples=read_rows(DATA/f'{split}.jsonl')
        dataset_summary[split]={'rows':len(examples),'categories':dict(Counter(r['category'] for r in examples)),
            'tool_calls':sum(len(m.get('tool_calls',[])) for r in examples for m in r['messages']),
            'expected_tool_errors':sum('error' in json.loads(m['content']) for r in examples
                                      for m in r['messages'] if m['role']=='tool')}
    return {'date':'2026-12-01','method':'native tool-call closed loop; deterministic decoding; minimum dev loss checkpoint',
            'dataset_summary':dataset_summary,
            'data_sha256':hashes,'model':file_info(model/'model.safetensors'),
            'protocol_sha256':{'system':digest(SYSTEM.encode('utf-8')),
                               'tools':digest(json.dumps(TOOLS,ensure_ascii=False,sort_keys=True).encode('utf-8'))},
            'adapter':file_info(training/'adapter_model.safetensors'),
            'source_groups':{s:[k for k,v in sources().items() if v['split']==s] for s in ('train','dev','eval')},
            'training':train,'evaluation':runs,
            'strict_accuracy_change_pp':100*(runs['adapter']['total']['correct']-runs['base']['total']['correct'])/len(rows),
            'limits':['Nine public author-written summaries; parameterized task templates',
                      'Selection is within a specified family; no open-ended cross-category design',
                      'Single random seed; dev-loss checkpoint selection',
                      'Reason semantics are not scored; no circuit hardware validation',
                      'Timing was not collected in an isolated performance benchmark',
                      'Shared selection/capability task structures across source groups',
                      'Local experimental adapter; production API service unchanged']}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline',type=Path,default=ROOT/'runtime/lora-data/v2-base.jsonl')
    parser.add_argument('--adapted',type=Path,default=ROOT/'runtime/lora-data/v2-adapter.jsonl')
    parser.add_argument('--training',type=Path,default=ROOT/'runtime/lora-v2')
    parser.add_argument('--model',type=Path,default=ROOT/'runtime/qwen15b')
    parser.add_argument('--out',type=Path,default=DATA/'experiment.json')
    args=parser.parse_args()
    if args.out.exists():
        parser.error('Choose a fresh aggregate file')
    result=aggregate(args.baseline,args.adapted,args.training,args.model)
    args.out.parent.mkdir(parents=True,exist_ok=True)
    args.out.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({name:r['total'] for name,r in result['evaluation'].items()},ensure_ascii=False))


if __name__=='__main__':
    main()
