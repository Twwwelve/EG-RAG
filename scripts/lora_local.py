"""Local Qwen2.5 4-bit baseline generation and optional supervised adapter training."""
import argparse
import json
import time
from importlib.metadata import version
from pathlib import Path

from lora_data import ROOT, read_rows, write_rows, load_data, messages, completion

DATA = ROOT / 'runtime/lora-data'


def explicit_prompt(original):
    """Add a fixed contract and demonstrations exclusively from the training split."""
    sources, splits = load_data()
    instructions = (
        '只输出一个 JSON 对象，禁止代码围栏。完整字段为 action, part, value, unit, reason。'
        'value 必须是数字或 null，禁止对象、列表和数值字符串；unit 必须是字符串或 null。'
        '选择型号时 action=candidate；part 只在 candidate 时填型号，其余一律 null。'
        '无需计算时 value 和 unit 均为 null。'
        '先核对需求与所给资料，包括具体后缀和总速率。资料充足时作决定；'
        '决定性条件缺失用 need_info；当前工具无法交付用 unavailable；读取既有资料用 inspect。'
        'reason 用一句话给出依据。以下是训练集示例。')
    output = [{'role': 'system', 'content': instructions}]
    for identifier in ('train-003', 'train-009', 'train-017'):
        row = next(r for r in splits['train'] if r['id'] == identifier)
        output.extend([messages(row, sources)[1], completion(row)])
    return output + original[1:]


def supervised_tokens(tokenizer, conversation, max_length):
    if [m['role'] for m in conversation] != ['system', 'user', 'assistant']:
        raise ValueError('训练样本需要 system、user 和 assistant 三条消息。')
    prompt = tokenizer.apply_chat_template(conversation[:-1], tokenize=True, add_generation_prompt=True)
    full = tokenizer.apply_chat_template(conversation, tokenize=True, add_generation_prompt=False)
    if full[:len(prompt)] != prompt or len(full) <= len(prompt):
        raise ValueError('聊天模板的输入与回答前缀不匹配。')
    if len(full) > max_length:
        raise ValueError(f'样本长度 {len(full)} 超出 {max_length}，请调整预算。')
    return {'input_ids': full, 'attention_mask': [1]*len(full),
            'labels': [-100]*len(prompt) + full[len(prompt):]}


def run(args):
    started = time.monotonic()
    import torch
    from peft import LoraConfig, PeftModel, get_peft_model, prepare_model_for_kbit_training
    from transformers import (AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig, Trainer,
                              TrainingArguments, set_seed)

    if not torch.cuda.is_available():
        raise ValueError('需要可用的 CUDA 显卡与 GPU 版 PyTorch。')
    set_seed(42)
    print(torch.cuda.get_device_name(0), flush=True)
    train = args.mode == 'train'
    rows = read_rows(DATA / ('sft-train.jsonl' if train else 'blind-eval.jsonl'))
    if not rows:
        raise ValueError('样本集为空。')
    tokenizer = AutoTokenizer.from_pretrained(args.model, local_files_only=True)
    bf16 = torch.cuda.is_bf16_supported()
    dtype = torch.bfloat16 if bf16 else torch.float16
    quant = BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type='nf4',
                               bnb_4bit_use_double_quant=True, bnb_4bit_compute_dtype=dtype)
    model = AutoModelForCausalLM.from_pretrained(args.model, local_files_only=True, device_map={'': 0},
                                                 torch_dtype=dtype, quantization_config=quant)
    if train:
        examples = [supervised_tokens(tokenizer, row['messages'], args.max_length) for row in rows]
        model.config.use_cache = False
        model = prepare_model_for_kbit_training(model)
        model = get_peft_model(model, LoraConfig(task_type='CAUSAL_LM', r=8, lora_alpha=16, lora_dropout=.05,
                                                bias='none', target_modules=['q_proj','v_proj']))
        settings = TrainingArguments(output_dir=str(args.out), num_train_epochs=1, max_steps=args.max_steps,
                                     per_device_train_batch_size=1, gradient_accumulation_steps=4,
                                     learning_rate=1e-4, logging_steps=1, save_strategy='no', report_to='none',
                                     bf16=bf16, fp16=not bf16, gradient_checkpointing=True, seed=42)
        trainer = Trainer(model=model, args=settings, train_dataset=examples)
        trainer.train()
        model.save_pretrained(args.out)
        tokenizer.save_pretrained(args.out)
    else:
        if args.adapter:
            model = PeftModel.from_pretrained(model, args.adapter, local_files_only=True)
        model.eval()
        predictions = []
        for row in rows:
            if [m['role'] for m in row['messages']] != ['system', 'user']:
                raise ValueError('评测输入必须只含系统说明和用户问题。')
            conversation = explicit_prompt(row['messages']) if args.prompt_profile == 'schema-examples' else row['messages']
            prompt = tokenizer.apply_chat_template(conversation, tokenize=True, add_generation_prompt=True,
                                                   return_tensors='pt').to(model.device)
            if prompt.shape[1] + args.new_tokens > args.max_length:
                raise ValueError('盲评题与生成预算超出最大上下文。')
            with torch.inference_mode():
                output = model.generate(prompt, attention_mask=torch.ones_like(prompt), do_sample=False,
                                        max_new_tokens=args.new_tokens, pad_token_id=tokenizer.eos_token_id)
            text = tokenizer.decode(output[0, prompt.shape[1]:], skip_special_tokens=True).strip()
            try:
                answer = json.loads(text)
            except ValueError:
                answer = None
            predictions.append({'id': row['id'], 'answer': answer, 'raw': text})
            print(f"{len(predictions)}/{len(rows)} {row['id']}", flush=True)
        write_rows(args.out, predictions)
    metrics = {'mode': args.mode, 'model': str(args.model), 'adapter': str(getattr(args, 'adapter', None)),
               'rows': len(rows), 'seed': 42, 'max_length': args.max_length,
               'max_new_tokens': getattr(args, 'new_tokens', None),
               'max_steps': getattr(args, 'max_steps', None),
               'prompt_profile': getattr(args, 'prompt_profile', 'original'),
               'elapsed_s': round(time.monotonic()-started, 2),
               'peak_allocated_gib': round(torch.cuda.max_memory_allocated()/2**30, 3),
               'peak_reserved_gib': round(torch.cuda.max_memory_reserved()/2**30, 3),
               'gpu': torch.cuda.get_device_name(0),
               'packages': {name: version(name) for name in ('torch','transformers','peft','bitsandbytes','accelerate')}}
    path = args.out/'run.json' if train else args.out.with_suffix('.metrics.json')
    path.write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(metrics, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest='mode', required=True)
    train = modes.add_parser('train')
    train.add_argument('--max-steps', type=int, default=-1, help='默认一个 epoch，1 用于冒烟验证')
    evaluate = modes.add_parser('evaluate')
    evaluate.add_argument('--adapter', type=Path)
    evaluate.add_argument('--new-tokens', type=int, default=160)
    evaluate.add_argument('--prompt-profile', choices=['original', 'schema-examples'], default='original')
    for sub in (train, evaluate):
        sub.add_argument('--model', type=Path, required=True, help='本地模型快照目录')
        sub.add_argument('--out', type=Path, required=True)
        sub.add_argument('--max-length', type=int, default=512)
    args = parser.parse_args()
    if args.max_length <= 0 or (args.mode == 'train' and args.max_steps != -1 and args.max_steps <= 0):
        parser.error('max-length 必须为正整数，max-steps 必须为 -1 或正整数。')
    if args.mode == 'evaluate' and not 0 < args.new_tokens < args.max_length:
        parser.error('new-tokens 必须为正整数并小于 max-length。')
    if not args.model.is_dir() or (getattr(args, 'adapter', None) and not args.adapter.is_dir()):
        parser.error('本地模型或适配器目录不存在。')
    if args.out.exists():
        parser.error('输出已存在，请使用新的目录或预测文件名。')
    run(args)


if __name__ == '__main__':
    main()
