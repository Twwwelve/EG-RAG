"""Rescore the old and new adapters on the same fresh V3 holdout."""
import argparse
from collections import Counter
import json
from pathlib import Path
import lora_engineering_data as data
from train_lora_trajectories import summarize
from lora_trajectory_report import file_info


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--old',type=Path,default=data.ROOT/'runtime/lora-data/v3-old.jsonl')
    parser.add_argument('--new',type=Path,default=data.ROOT/'runtime/lora-data/v3-new.jsonl')
    parser.add_argument('--training',type=Path,default=data.ROOT/'runtime/lora-v3-clean')
    parser.add_argument('--out',type=Path,default=data.DATA/'experiment.json')
    args=parser.parse_args()
    if args.out.exists():parser.error('Choose a new output file')
    data.validate_frozen()
    rows=data.read_rows(data.DATA/'eval.jsonl')
    result={}
    for label,path in [('v2_adapter',args.old),('v3_adapter',args.new)]:
        predictions=data.read_rows(path)
        metrics=json.loads(path.with_suffix('.metrics.json').read_text(encoding='utf-8'))
        recomputed=summarize(rows,predictions)
        if metrics['data_sha256']!=data.data_hashes() or metrics['split']!='eval':raise ValueError('Wrong data/split')
        if any(metrics[k]!=v for k,v in recomputed.items()):raise ValueError('Scores do not match raw predictions')
        calls=[c for p in predictions for c in p['calls']]
        metrics.pop('items')
        metrics['calculation_attempts']=dict(Counter(c['arguments'].get('calculation') if isinstance(c['arguments'].get('calculation'),str) else '<invalid>' for c in calls if c['name']=='review_circuit_claim'))
        metrics['invented_literal_ids']=sum(c['name']=='read_evidence' and isinstance(c['arguments'].get('chunk_id'),str) and c['arguments']['chunk_id'].startswith(('expired-','outdated-','missing-')) for c in calls)
        metrics['tool_errors']=dict(Counter(c['result']['error'] for c in calls if isinstance(c['result'],dict) and 'error' in c['result']))
        by_id={p['id']:p for p in predictions}
        metrics['formula_diagnostics']={
            'numeric_cases':sum(r['target']['value'] is not None for r in rows),
            'cases_with_correct_method_attempt':sum(r['target']['value'] is not None and any(
                 c['name']=='review_circuit_claim' and c['arguments'].get('calculation')==r['calculation']['calculation']
                 for c in by_id[r['id']]['calls']) for r in rows),
            'wrong_method_calls':sum(c['name']=='review_circuit_claim' and c['arguments'].get('calculation')!=r['calculation']['calculation']
                 for r in rows if r['calculation'] for c in by_id[r['id']]['calls']),
            'successful_calculations_on_missing_input_cases':sum(r['category']=='conflict' and r['target']['value'] is None and any(
                 c['name']=='review_circuit_claim' and isinstance(c['result'],dict) and 'error' not in c['result']
                 for c in by_id[r['id']]['calls']) for r in rows)}
        metrics['predictions']=file_info(path)
        result[label]=metrics
    for key in ('seed','max_length','new_tokens','turns','batch_size','data_sha256','dataset_version'):
        if result['v2_adapter'][key]!=result['v3_adapter'][key]:raise ValueError('Unmatched protocol '+key)
    training=json.loads((args.training/'run.json').read_text(encoding='utf-8'))
    if training['data_sha256']!=data.data_hashes() or training['steps']!=128:raise ValueError('Incomplete training')
    if Path(result['v3_adapter']['adapter']).resolve()!=args.training.resolve():raise ValueError('Wrong adapter')
    if Path(result['v2_adapter']['adapter']).resolve()!=(data.ROOT/'runtime/lora-v2').resolve():raise ValueError('Wrong V2 baseline adapter')
    output=dict(date='2026-12-01',data_sha256=data.data_hashes(),
                model=file_info(data.ROOT/'runtime/qwen15b/model.safetensors'),
                old_adapter=file_info(data.ROOT/'runtime/lora-v2/adapter_model.safetensors'),
                sizes={s:len(data.read_rows(data.DATA/f'{s}.jsonl')) for s in ('train','dev','eval')},
                training=training,evaluation=result,adapter=file_info(args.training/'adapter_model.safetensors'),
                protocol='same V3 sources, original tools, greedy decoding; fresh source groups and questions',
                limits=['parameterized cases and shared formula families; not novel-tool generalization',
                        'author-written circuit derivations cite primary background, not verbatim source equations',
                        'single seed, dev-loss checkpoint selection; reason semantics not scored',
                        'no production model replacement; no hardware validation'])
    args.out.parent.mkdir(parents=True,exist_ok=True)
    args.out.write_text(json.dumps(output,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({k:v['total'] for k,v in result.items()}))


if __name__=='__main__':main()
