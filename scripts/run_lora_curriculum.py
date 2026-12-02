"""Run a resumable, local-only V4 rank pilot, data expansion and blinded comparison."""
import argparse
import copy
from datetime import datetime
import json
from pathlib import Path
import subprocess
import sys

import lora_curriculum as data
from lora_trajectory_report import file_info


def validate_completed(mode, out, report, extra):
    """Resume only complete artifacts matching this job's frozen protocol."""
    options=dict(zip(extra[::2],extra[1::2]))
    if report.get('data_sha256')!=data.data_hashes() or report.get('dataset_version')!='v4' or report.get('seed')!=42 or report.get('max_length')!=6144:
        raise ValueError('Stale completed job')
    if mode=='train':
        count=int(options.get('--train-limit',1080))
        if (not (out/'adapter_model.safetensors').is_file() or not report.get('base_frozen') or
                report.get('rank')!=int(options['--rank']) or report.get('train_rows')!=count or
                report.get('steps')!=(count+3)//4 or report.get('epochs')!=1 or
                report.get('alpha')!=2*int(options['--rank']) or report.get('learning_rate')!=.0001):
            raise ValueError('Incomplete or mismatched training artifact')
    else:
        from train_lora_trajectories import stratified_subset
        split=options.get('--split','eval')
        rows=stratified_subset(data.read_rows(data.DATA/f'{split}.jsonl'),int(options.get('--eval-limit',0)))
        if (not out.is_file() or report.get('split')!=split or report.get('new_tokens')!=768 or
                report.get('turns')!=6 or report.get('batch_size')!=4 or
                Path(report.get('adapter','')).resolve()!=Path(options['--adapter']).resolve()):
            raise ValueError('Incomplete or mismatched evaluation artifact')
        recomputed=data.summarize(rows,data.read_rows(out))
        if any(report.get(k)!=v for k,v in recomputed.items()):raise ValueError('Completed scores differ from predictions')


def normalize_report(result):
    """Evaluation partition size is not the evaluated adapter's training size."""
    result=copy.deepcopy(result)
    records=list(result.get('evaluation',{}).values())
    records += [p['dev'] for p in result.get('pilots',{}).values()]
    for record in records:
        for old,new in [('train_rows','dataset_train_partition_rows'),
                        ('train_ids_sha256','dataset_train_partition_ids_sha256')]:
            if old in record:
                if new in record and record[new]!=record[old]:raise ValueError('Conflicting partition metadata')
                record[new]=record.pop(old)
    return result


def publish_report(path, result):
    result=normalize_report(result)
    if path.exists():
        existing=json.loads(path.read_text(encoding='utf-8'))
        normalized=normalize_report(existing)
        if {k:v for k,v in normalized.items() if k!='date'}!={k:v for k,v in result.items() if k!='date'}:
            raise ValueError('Existing public experiment differs; never overwrite it')
        if normalized!=existing:
            path.write_text(json.dumps(normalized,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        return
    path.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-dir',type=Path,default=data.ROOT/'runtime/lora-v4-offline')
    parser.add_argument('--model',type=Path,default=data.ROOT/'runtime/qwen15b')
    args=parser.parse_args()
    data.validate_frozen()
    root=args.run_dir.resolve();root.mkdir(parents=True,exist_ok=True)
    protocol=dict(dataset_hashes=data.data_hashes(),seed=42,pilot_rows=256,expanded_rows=1080,
                  epochs=1,ranks=[8,16,32],dev_cases=60,final_cases=120,max_length=6144,new_tokens=768,
                  base_frozen=True,alpha_rule='2*rank',learning_rate=.0001,
                  selection='maximum dev decision_checks.strict_correct, then structured correct, then lower dev loss; final unseen',
                  limits=['single seed; rank selected on 256-row pilot, not proof of best rank at expanded scale',
                          'same epochs, not equal supervised tokens or compute between data sizes',
                          'parameterized author-written cases; new references do not mean new physical laws',
                          'related amplifier/LDO architectures may cross source groups; not architecture-disjoint',
                          'initial selection covers explicitly listed constraints, not complete circuit design'])
    frozen=root/'protocol.json'
    if frozen.exists() and json.loads(frozen.read_text())!=protocol:raise ValueError('Run protocol changed')
    frozen.write_text(json.dumps(protocol,indent=2)+'\n')
    def job(label,mode,out,extra):
        marker=out/'run.json' if mode=='train' else out.with_suffix('.metrics.json')
        if marker.exists():
            result=json.loads(marker.read_text(encoding='utf-8'))
            validate_completed(mode,out,result,extra)
            print('resume completed '+label,flush=True)
            return result
        if out.exists():raise ValueError('Incomplete output exists: '+str(out))
        cmd=[sys.executable,'-X','utf8',str(data.ROOT/'scripts/train_lora_trajectories.py'),mode,
             '--dataset-version','v4','--model',str(args.model),'--out',str(out),
             '--max-length','6144',*extra]
        print(datetime.now().isoformat(timespec='seconds')+' start '+label,flush=True)
        with (root/(label+'.log')).open('w',encoding='utf-8') as log:
            result=subprocess.run(cmd,cwd=data.ROOT,stdout=log,stderr=subprocess.STDOUT)
        if result.returncode:raise RuntimeError(label+' failed; see '+str(root/(label+'.log')))
        print(datetime.now().isoformat(timespec='seconds')+' completed '+label,flush=True)
        report=json.loads(marker.read_text(encoding='utf-8'))
        validate_completed(mode,out,report,extra)
        return report
    pilots={}
    for rank in protocol['ranks']:
        label=f'pilot-r{rank}'
        train=job(label,'train',root/label,['--epochs','1','--train-limit','256','--rank',str(rank)])
        dev=job(label+'-dev','evaluate',root/(label+'-dev.jsonl'),[
            '--adapter',str(root/label),'--split','dev','--eval-limit','60','--new-tokens','768'])
        pilots[str(rank)]=dict(training=train,dev=dev)
    chosen=max(pilots,key=lambda r:(pilots[r]['dev']['decision_checks']['strict_correct'],
                                    pilots[r]['dev']['total']['correct'],-pilots[r]['training']['best_dev_loss']))
    selection=dict(rank=int(chosen),basis='dev only',data_sha256=data.data_hashes())
    (root/'selection.json').write_text(json.dumps(selection,indent=2)+'\n')
    print('selected rank '+chosen+' on development only',flush=True)
    train=job('expanded','train',root/'expanded',['--epochs','1','--rank',chosen])
    evaluations={}
    adapters={'v3_control':data.ROOT/'runtime/lora-v3-clean','v4_small':root/f'pilot-r{chosen}','v4_expanded':root/'expanded'}
    rows=data.read_rows(data.DATA/'eval.jsonl')
    for label,adapter in adapters.items():
        out=root/(label+'-final.jsonl')
        metrics=job(label+'-final','evaluate',out,['--adapter',str(adapter),'--new-tokens','768'])
        recomputed=data.summarize(rows,data.read_rows(out))
        if any(metrics[k]!=v for k,v in recomputed.items()):raise ValueError('Raw predictions disagree: '+label)
        metrics.pop('items')
        metrics.update(predictions=file_info(out),adapter_weights=file_info(adapter/'adapter_model.safetensors'))
        evaluations[label]=metrics
    result=dict(date=datetime.now().date().isoformat(),protocol=protocol,selection=selection,
        sizes={s:len(data.read_rows(data.DATA/f'{s}.jsonl')) for s in ('train','dev','eval')},
        model=file_info(args.model/'model.safetensors'),
        pilots={r:dict(training=p['training'],dev={k:v for k,v in p['dev'].items() if k!='items'}) for r,p in pilots.items()},
        expanded_training=train,evaluation=evaluations)
    output=data.DATA/'experiment.json'
    publish_report(output,result)
    print(json.dumps({k:v['total'] for k,v in evaluations.items()}),flush=True)


if __name__=='__main__':main()
