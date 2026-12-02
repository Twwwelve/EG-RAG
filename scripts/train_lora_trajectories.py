"""Local, credential-free multi-turn QLoRA training and closed-loop evaluation."""
import argparse
import json
import math
import os
import re
import random
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from lora_trajectories import (DATA, SYSTEM, TOOLS, ToolSession, create_knowledge, digest,
                               read_rows, score, sources, validate_splits, write_rows)


def supervised(tokenizer, messages, maximum, tools=TOOLS):
    """Learn every assistant turn; never learn source/tool/user text."""
    full = tokenizer.apply_chat_template(messages, tools=tools, tokenize=True)
    if len(full) > maximum:
        raise ValueError(f'Untruncated trajectory needs {len(full)} tokens, budget {maximum}')
    labels = [-100]*len(full)
    for index, message in enumerate(messages):
        if message['role'] != 'assistant' or message.get('loss_weight',1)==0:
            continue
        before = tokenizer.apply_chat_template(messages[:index], tools=tools, tokenize=True,
                                               add_generation_prompt=True)
        through = tokenizer.apply_chat_template(messages[:index+1], tools=tools, tokenize=True)
        if full[:len(before)] != before or full[:len(through)] != through:
            raise ValueError('Native chat template prefix changed across assistant/tool turns')
        labels[len(before):len(through)] = full[len(before):len(through)]
    if not any(x != -100 for x in labels):
        raise ValueError('No assistant supervision')
    return dict(input_ids=full, attention_mask=[1]*len(full), labels=labels)


def parse_completion(raw):
    """Only native tool calls or a bare JSON final. Never repair malformed answers."""
    blocks = re.findall(r'<tool_call>\s*(.*?)\s*</tool_call>', raw, re.S)
    if blocks:
        if len(blocks)>4 or raw.count('<tool_call>')!=len(blocks) or raw.count('</tool_call>')!=len(blocks):
            raise ValueError('Incomplete or excessive tool calls')
        calls = [json.loads(block) for block in blocks]
        if any(not isinstance(c, dict) or set(c) != {'name','arguments'} or
               not isinstance(c['name'],str) or not isinstance(c['arguments'],dict) for c in calls):
            raise ValueError('Invalid native tool call')
        return calls, None
    final = json.loads(raw)
    if not isinstance(final, dict):
        raise ValueError('Final must be an object')
    return [], final


def blind_messages(question):
    return [{'role':'system','content':SYSTEM}, {'role':'user','content':question}]


def assistant_loss(model, inputs):
    """Exact masked causal CE, projecting only supervised positions to the vocabulary."""
    import torch.nn.functional as functional
    hidden=model.get_base_model().model(input_ids=inputs['input_ids'],
                    attention_mask=inputs['attention_mask'],use_cache=False).last_hidden_state
    shifted=inputs['labels'][:,1:]
    active=shifted!=-100
    logits=model.get_output_embeddings()(hidden[:,:-1,:][active])
    return functional.cross_entropy(logits.float(),shifted[active])


def verify_loss_equivalence(torch):
    """Compare loss and both hidden/head gradients against dense masked CE."""
    from types import SimpleNamespace
    hidden=torch.randn(2,7,11,requires_grad=True)
    head=torch.nn.Linear(11,17,bias=False)
    labels=torch.tensor([[-100,-100,2,3,-100,5,6],[-100,1,-100,3,4,-100,6]])
    fixture=SimpleNamespace(get_base_model=lambda:SimpleNamespace(model=lambda **kw:SimpleNamespace(last_hidden_state=hidden)),
                            get_output_embeddings=lambda:head)
    dense=torch.nn.functional.cross_entropy(head(hidden[:,:-1,:]).reshape(-1,17),labels[:,1:].reshape(-1),ignore_index=-100)
    expected=torch.autograd.grad(dense,(hidden,head.weight),retain_graph=True)
    sparse=assistant_loss(fixture,{'input_ids':labels,'attention_mask':labels,'labels':labels})
    actual=torch.autograd.grad(sparse,(hidden,head.weight))
    if not torch.allclose(dense,sparse,atol=1e-6) or any(not torch.allclose(a,b,atol=1e-6) for a,b in zip(actual,expected)):
        raise ValueError('Masked projection changed causal loss or gradients')
    return {'loss_abs_difference':abs(dense.item()-sparse.item()),
            'maximum_gradient_abs_difference':max((a-b).abs().max().item() for a,b in zip(actual,expected))}


def summarize(rows, predictions):
    result = score(rows,predictions)
    by_id={p['id']:p for p in predictions}
    predictions=[by_id[r['id']] for r in rows]
    grounded=[]
    computed=[]
    for row,prediction in zip(rows,predictions):
        grounded.append(any(c['name']=='read_evidence' and isinstance(c['result'],dict) and
                            c['result'].get('path')==row['source']+'.md' for c in prediction['calls']))
        spec=row['calculation']
        computed.append(any(c['name']=='review_circuit_claim' and isinstance(c['result'],dict) and
                            'error' not in c['result'] and spec and
                            c['arguments'].get('calculation')==spec['calculation'] and
                            c['arguments'].get('inputs')==spec['inputs'] for c in prediction['calls']))
    result['tools'] = {
        'cases':len(rows),
        'searched':sum(any(c['name']=='search_knowledge' for c in p['calls']) for p in predictions),
        'read':sum(any(c['name']=='read_evidence' and 'error' not in c['result'] for c in p['calls']) for p in predictions),
        'reviewed':sum(any(c['name']=='review_circuit_claim' and 'error' not in c['result'] for c in p['calls']) for p in predictions),
        'calls':sum(len(p['calls']) for p in predictions),
        'failed_calls':sum('error' in c['result'] if isinstance(c['result'],dict) else False for p in predictions for c in p['calls']),
        'correct_source_read':sum(grounded),
        'numeric_review_inputs_correct':sum(ok and r['target']['value'] is not None for r,ok in zip(rows,computed)),
        'end_to_end_verified_correct':sum(item['structured_ok'] and g and (r['target']['value'] is None or c)
                 for item,r,g,c in zip(result['items'],rows,grounded,computed)),
    }
    result['batched_generation_latency_s'] = {'mean':sum(p['seconds'] for p in predictions)/len(predictions),
                            'maximum':max(p['seconds'] for p in predictions)}
    return result


def stratified_subset(rows, limit, seed=42):
    """Stable balanced subset; keep full frozen files unchanged."""
    if not limit or limit >= len(rows):
        return rows
    groups = {}
    for row in rows:
        groups.setdefault(row['category'], []).append(row)
    rng = random.Random(seed)
    for group in groups.values():rng.shuffle(group)
    ordered = [r for i in range(max(map(len,groups.values())))
               for key in sorted(groups) for r in groups[key][i:i+1]]
    return ordered[:limit]


def generated_usage(ids, prompt_tokens, eos_ids):
    """Exclude batch padding; include the first generated EOS when present."""
    eos={eos_ids} if isinstance(eos_ids,int) else set(eos_ids or [])
    count=next((j+1 for j,t in enumerate(ids) if t in eos),len(ids))
    return {'prompt_tokens':prompt_tokens,'completion_tokens':count,'total_tokens':prompt_tokens+count}


def evaluation_signature(args, profile):
    return {'dataset_version':args.dataset_version,'data_sha256':profile.data_hashes(),
            'model':str(args.model.resolve()),'adapter':str(args.adapter.resolve()) if args.adapter else None,
            'max_length':args.max_length,'new_tokens':args.new_tokens,'turns':args.turns,
            'batch_size':args.batch_size,'seed':args.seed,'split':args.split,'eval_limit':args.eval_limit,
            'collect_usage':args.collect_usage,
            'system_sha256':digest(profile.SYSTEM.encode()),
            'tools_sha256':digest(json.dumps(profile.TOOLS,ensure_ascii=False,sort_keys=True).encode())}


def resumed_predictions(args, rows, profile):
    if not getattr(args,'resume_evaluation',False):return []
    manifest=json.loads(args.out.with_suffix('.protocol.json').read_text(encoding='utf-8'))
    if manifest['signature']!=evaluation_signature(args,profile):raise ValueError('Resume protocol changed')
    predictions=read_rows(args.out.with_suffix('.partial.jsonl'))
    if (not predictions or [p['id'] for p in predictions]!=[r['id'] for r in rows[:len(predictions)]] or
            len(predictions)>len(rows) or (len(predictions)%args.batch_size and len(predictions)!=len(rows))):
        raise ValueError('Resume requires complete ordered batches from this exact split')
    if args.collect_usage and any(set(p.get('usage',{}))!={'prompt_tokens','completion_tokens','total_tokens'} for p in predictions):
        raise ValueError('Resume token counters missing')
    if args.collect_usage and any(any(type(v) is not int or v<0 for v in p['usage'].values()) or
            p['usage']['total_tokens']!=p['usage']['prompt_tokens']+p['usage']['completion_tokens'] for p in predictions):
        raise ValueError('Resume token counters invalid')
    return predictions


def evaluate(args, model, tokenizer, rows, torch, profile=None):
    import lora_trajectories
    profile=profile or lora_trajectories
    predictions = resumed_predictions(args,rows,profile)
    resumed_count=len(predictions)
    if resumed_count:print(f'resuming {resumed_count}/{len(rows)} completed cases',flush=True)
    tokenizer.padding_side = 'left'
    with TemporaryDirectory() as tmp:
        kb = profile.create_knowledge(Path(tmp))
        for start in range(resumed_count,len(rows),args.batch_size):
            batch = rows[start:start+args.batch_size]
            sessions = [profile.ToolSession(kb) for _ in batch]
            conversations = [[{'role':'system','content':profile.SYSTEM},{'role':'user','content':r['question']}] for r in batch]
            states = [dict(id=r['id'],answer=None,raw=[],seconds=0,error=None) for r in batch]
            if getattr(args,'collect_usage',False):
                for state in states:
                    state['usage']={'prompt_tokens':0,'completion_tokens':0,'total_tokens':0}
            active = list(range(len(batch)))
            for turn in range(args.turns):
                if not active:
                    break
                ready, texts = [], []
                for i in active:
                    text = tokenizer.apply_chat_template(conversations[i],tools=profile.TOOLS, tokenize=False,
                                                          add_generation_prompt=True)
                    if len(tokenizer.encode(text,add_special_tokens=False))+args.new_tokens>args.max_length:
                        states[i]['error']='context_budget'
                    else:
                        ready.append(i)
                        texts.append(text)
                if not ready:
                    break
                tokens = tokenizer(texts,return_tensors='pt',padding=True,add_special_tokens=False).to(model.device)
                clock = time.monotonic()
                with torch.inference_mode():
                    output = model.generate(**tokens, do_sample=False, max_new_tokens=args.new_tokens,
                                            pad_token_id=tokenizer.pad_token_id)
                seconds = time.monotonic()-clock
                active = []
                for i, completion in zip(ready,output[:,tokens.input_ids.shape[1]:]):
                    if getattr(args,'collect_usage',False):
                        ids=completion.tolist()
                        prompt=int(tokens.attention_mask[ready.index(i)].sum().item())
                        usage=states[i]['usage']
                        for key,value in generated_usage(ids,prompt,model.generation_config.eos_token_id).items():
                            usage[key]+=value
                    raw = tokenizer.decode(completion,skip_special_tokens=False)
                    raw = raw.split(tokenizer.eos_token)[0].strip()
                    states[i]['raw'].append(raw)
                    states[i]['seconds']+=seconds  # concurrent batch latency, not GPU compute per case
                    try:
                        calls, final = parse_completion(raw)
                        if not calls:
                            states[i]['answer']=final
                            continue
                        native = []
                        for call in calls:
                            native.append({'id':f'call_{len(sessions[i].calls)+len(native)+1}',
                                           'type':'function','function':call})
                        content=re.sub(r'<tool_call>.*?</tool_call>','',raw,flags=re.S).strip()
                        conversations[i].append({'role':'assistant','content':content,'tool_calls':native})
                        for call in native:
                            result = sessions[i].execute(call['function']['name'],call['function']['arguments'])
                            conversations[i].append({'role':'tool','tool_call_id':call['id'],
                                                      'name':call['function']['name'],
                                                      'content':json.dumps(result,ensure_ascii=False)})
                        active.append(i)
                    except (ValueError,TypeError,KeyError) as exc:
                        states[i]['error']=str(exc)
            for i in active:
                states[i]['error']='turn_budget'
            for state,session in zip(states,sessions):
                state['calls']=session.calls
                predictions.append(state)
            partial=args.out.with_suffix('.partial.jsonl')
            temporary=partial.with_suffix('.tmp')
            write_rows(temporary,predictions)
            os.replace(temporary,partial)
            print(f'evaluated {len(predictions)}/{len(rows)}',flush=True)
    write_rows(args.out,predictions)
    result=profile.summarize(rows,predictions) if hasattr(profile,'summarize') else summarize(rows,predictions)
    if getattr(args,'collect_usage',False):
        result['usage']={k:sum(p['usage'][k] for p in predictions) for k in ('prompt_tokens','completion_tokens','total_tokens')}
        result['usage_basis']='native tokenizer attention-mask input; generated tokens through first EOS, including EOS; excludes batch padding'
    if getattr(args,'collect_usage',False) or resumed_count:
        result['measured_batch_generation_s']=sum(max(p['seconds'] for p in predictions[i:i+args.batch_size]) for i in range(0,len(predictions),args.batch_size))
        result['resumed_cases']=resumed_count
        result['prior_segment_elapsed_unknown']=bool(resumed_count)
    return result


def run(args):
    started=time.monotonic()
    allocator=args.cuda_allocator
    if allocator is None:
        allocator='garbage_collection_threshold:0.75' if args.mode=='train' and args.dataset_version=='v4' else os.environ.get('PYTORCH_CUDA_ALLOC_CONF','')
    if allocator:
        os.environ['PYTORCH_CUDA_ALLOC_CONF']=allocator
    import torch
    from peft import LoraConfig, PeftModel, get_peft_model, prepare_model_for_kbit_training
    from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig, Trainer, TrainingArguments, set_seed
    from importlib.metadata import version
    set_seed(args.seed)
    import importlib
    profile=importlib.import_module({'v2':'lora_trajectories','v3':'lora_engineering_data','v4':'lora_curriculum'}[args.dataset_version])
    data=profile.DATA
    loss_check=verify_loss_equivalence(torch)
    set_seed(args.seed)
    splits={s:read_rows(data/f'{s}.jsonl') for s in ('train','dev','eval')}
    profile.validate_splits(splits,profile.sources())
    if hasattr(profile,'validate_frozen'):profile.validate_frozen()
    splits['train']=stratified_subset(splits['train'],args.train_limit,args.seed)
    if args.eval_limit:
        splits[args.split]=stratified_subset(splits[args.split],args.eval_limit,args.seed)
    tokenizer=AutoTokenizer.from_pretrained(args.model,local_files_only=True)
    report={'mode':args.mode,'seed':args.seed,'max_length':args.max_length,'loss_equivalence':loss_check,
            'dataset_version':args.dataset_version,
            'cuda_allocator':allocator or 'default',
            'train_rows':len(splits['train']),'train_ids_sha256':digest('\n'.join(r['id'] for r in splits['train']).encode()),
            'data_sha256':{name:digest((data/name).read_bytes().replace(b'\r\n',b'\n'))
                           for name in ('sources.json','train.jsonl','dev.jsonl','eval.jsonl')},
            'packages':{n:version(n) for n in ('torch','transformers','peft','bitsandbytes','accelerate')}}
    if args.mode=='evaluate':
        report['dataset_train_partition_rows']=report.pop('train_rows')
        report['dataset_train_partition_ids_sha256']=report.pop('train_ids_sha256')
        if args.dataset_version=='v4':
            signature=evaluation_signature(args,profile)
            manifest=args.out.with_suffix('.protocol.json')
            if args.resume_evaluation:
                resumed_predictions(args,splits[args.split],profile)  # Validate before loading GPU weights.
            else:manifest.write_text(json.dumps({'signature':signature},ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    if args.mode in {'inspect','train'}:
        encoded={s:[supervised(tokenizer,r['messages'],args.max_length,profile.TOOLS) for r in splits[s]] for s in ('train','dev')}
        report['tokens']={s:{'maximum':max(len(r['input_ids']) for r in rs),
                              'mean':sum(len(r['input_ids']) for r in rs)/len(rs),
                              'supervised':sum(sum(t!=-100 for t in r['labels']) for r in rs)} for s,rs in encoded.items()}
        if args.mode=='inspect':
            print(json.dumps(report,ensure_ascii=False,indent=2))
            return
    if not torch.cuda.is_available():
        raise ValueError('Existing Conda must provide CUDA')
    fraction=args.gpu_memory_fraction
    if fraction is None and args.mode=='train' and args.dataset_version=='v4':fraction=.9
    if fraction is not None:
        # PyTorch 2.5 native GC is conditional on explicitly setting this fraction.
        torch.cuda.set_per_process_memory_fraction(fraction,0)
    report['gpu_memory_fraction']=fraction
    bf16=torch.cuda.is_bf16_supported()
    dtype=torch.bfloat16 if bf16 else torch.float16
    quant=BitsAndBytesConfig(load_in_4bit=True,bnb_4bit_quant_type='nf4',
                            bnb_4bit_use_double_quant=True,bnb_4bit_compute_dtype=dtype)
    model=AutoModelForCausalLM.from_pretrained(args.model,local_files_only=True,device_map={'':0},
                                              torch_dtype=dtype,quantization_config=quant)
    if args.mode=='train':
        model.config.use_cache=False
        model=prepare_model_for_kbit_training(model)
        model=get_peft_model(model,LoraConfig(task_type='CAUSAL_LM',r=args.rank,lora_alpha=args.alpha or 2*args.rank,lora_dropout=.05,
                                             target_modules='all-linear',bias='none'))
        if any(p.requires_grad and '.lora_' not in n for n,p in model.named_parameters()):
            raise ValueError('Base weight unexpectedly unfrozen')
        report['trainable_parameters']=sum(p.numel() for p in model.parameters() if p.requires_grad)
        trainable,total=model.get_nb_trainable_parameters()
        report.update(rank=args.rank,alpha=args.alpha or 2*args.rank,learning_rate=args.learning_rate,
                      base_frozen=True,total_parameters=total,trainable_percent=100*trainable/total)
        settings=TrainingArguments(output_dir=str(args.out),num_train_epochs=args.epochs,max_steps=args.max_steps,
             per_device_train_batch_size=1,per_device_eval_batch_size=1,gradient_accumulation_steps=4,
             learning_rate=args.learning_rate,logging_steps=10,save_strategy='epoch',eval_strategy='epoch',
             load_best_model_at_end=True,metric_for_best_model='eval_loss',greater_is_better=False,
             save_total_limit=2,report_to='none',bf16=bf16,fp16=not bf16,gradient_checkpointing=True,
             torch_empty_cache_steps=1,
             seed=args.seed,dataloader_num_workers=0,disable_tqdm=True)
        class AssistantTrainer(Trainer):
            def compute_loss(self,model,inputs,return_outputs=False,num_items_in_batch=None):
                loss=assistant_loss(model,inputs)
                return (loss,{'loss':loss}) if return_outputs else loss
        training=sorted(encoded['train'],key=lambda r:len(r['input_ids']),reverse=True)[:4] if args.max_steps==1 else encoded['train']
        trainer=AssistantTrainer(model=model,args=settings,train_dataset=training,eval_dataset=encoded['dev'])
        trainer.model_accepts_loss_kwargs=False
        trainer.train()
        model.save_pretrained(args.out)
        tokenizer.save_pretrained(args.out)
        report.update(epochs=args.epochs,steps=trainer.state.global_step,
                      best_checkpoint=trainer.state.best_model_checkpoint,
                      best_dev_loss=trainer.state.best_metric,history=trainer.state.log_history,
                      selection='minimum dev loss; no final evaluation used for selection')
        report['loss']='exact assistant-only causal CE; project only supervised hidden positions'
        path=args.out/'run.json'
    else:
        if args.adapter:
            model=PeftModel.from_pretrained(model,args.adapter,local_files_only=True)
        model.eval()
        report.update(evaluate(args,model,tokenizer,splits[args.split],torch,profile))
        report.update(split=args.split,adapter=str(args.adapter),batch_size=args.batch_size,
                      new_tokens=args.new_tokens,turns=args.turns)
        path=args.out.with_suffix('.metrics.json')
    report.update(elapsed_s=round(time.monotonic()-started,2),gpu=torch.cuda.get_device_name(0),
                  peak_allocated_gib=round(torch.cuda.max_memory_allocated()/2**30,3),
                  peak_reserved_gib=round(torch.cuda.max_memory_reserved()/2**30,3),
                  peak_inactive_split_gib=round(torch.cuda.memory_stats().get('inactive_split_bytes.all.peak',0)/2**30,3))
    path.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in report.items() if k not in {'items','history'}},ensure_ascii=False),flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode',choices=['inspect','train','evaluate'])
    parser.add_argument('--model',type=Path,required=True)
    parser.add_argument('--dataset-version',choices=['v2','v3','v4'],default='v2')
    parser.add_argument('--out',type=Path)
    parser.add_argument('--adapter',type=Path)
    parser.add_argument('--max-length',type=int,default=3072)
    parser.add_argument('--max-steps',type=int,default=-1)
    parser.add_argument('--epochs',type=int,default=2)
    parser.add_argument('--split',choices=['dev','eval'],default='eval')
    parser.add_argument('--batch-size',type=int,default=4)
    parser.add_argument('--new-tokens',type=int,default=512)
    parser.add_argument('--turns',type=int,default=6)
    parser.add_argument('--rank',type=int,default=8)
    parser.add_argument('--alpha',type=int)
    parser.add_argument('--learning-rate',type=float,default=1e-4)
    parser.add_argument('--seed',type=int,default=42)
    parser.add_argument('--train-limit',type=int,default=0)
    parser.add_argument('--eval-limit',type=int,default=0)
    parser.add_argument('--collect-usage',action='store_true',help='Record exact local token counts without batch padding')
    parser.add_argument('--resume-evaluation',action='store_true',help='Resume ordered V4 checkpoint batches under an identical saved protocol')
    parser.add_argument('--cuda-allocator',help='Per-process CUDA allocator options; V4 training defaults to early cache reclamation')
    parser.add_argument('--gpu-memory-fraction',type=float,help='Explicit per-process allocator cap; V4 training defaults to 0.9')
    args=parser.parse_args()
    if not args.model.is_dir() or (args.adapter and not args.adapter.is_dir()):
        parser.error('Local model/adapter directory missing')
    if args.max_length<=0 or args.epochs<=0 or args.batch_size<=0 or args.turns<=0 or not 0<args.new_tokens<args.max_length or (args.max_steps!=-1 and args.max_steps<=0) or args.rank<=0 or (args.alpha is not None and args.alpha<=0) or not 0<args.learning_rate<=1 or args.train_limit<0 or args.eval_limit<0 or (args.gpu_memory_fraction is not None and not 0<args.gpu_memory_fraction<=1):
        parser.error('Invalid token, epoch, step or batch budget')
    if args.resume_evaluation and (args.mode!='evaluate' or args.dataset_version!='v4' or not args.out or not args.out.with_suffix('.partial.jsonl').exists() or not args.out.with_suffix('.protocol.json').exists()):
        parser.error('Resume requires V4 evaluation, a partial checkpoint and its saved protocol')
    if args.mode!='inspect' and (not args.out or args.out.exists() or (args.out.with_suffix('.partial.jsonl').exists() and not args.resume_evaluation)):
        parser.error('Choose a fresh output path')
    if args.out:
        args.out.parent.mkdir(parents=True,exist_ok=True)
    run(args)


if __name__=='__main__':
    main()
