"""Request projections and evidence guards around the existing LangGraph runtime."""
import copy
import hashlib
import json
import re

VERSION = 'eg-harness-v1'


def needs_engineering_context(state):
    question = state.get('question', '')
    pattern = r'电子|器件|电路|PCB|KiCad|TMP\d|LM\d|I[²2]C|供电|引脚|封装|电容|电阻|测温|ALERT|上拉|风机|吹风机|寄存器|网表|ERC|DRC'
    if re.search(pattern, question, re.I):
        return True
    if re.search(r'你.*(模型|功能|是谁|能做)|what model|what can you do', question, re.I):
        return False
    for message in reversed(state.get('messages', [])):
        if message['role'] == 'user':
            break
        if any(call.get('function', {}).get('name') in {'build_tmp117_schematic','build_tmp117_pcb','search_knowledge','read_evidence'}
               for call in message.get('tool_calls') or []):
            return True
    # Explicit short follow-ups inherit the topic; a new general question does not.
    if re.search(r'^(方案|继续|改成|改为|其他不变|保持|下一步|可以|确认|用这个)', question):
        prior = state.get('turns', [])[-1:]
        return bool(prior and re.search(pattern, prior[0]['question'], re.I))
    return False


def tool_failed(result):
    return isinstance(result, dict) and ('error' in result or result.get('status') == 'failed' or
           isinstance(result.get('checks'), dict) and result['checks'].get('passed') is False)


def request_context(messages, turns=()):
    """Prune replayed tool payloads without mutating durable conversation history.

    Current-turn tool pairs and thinking metadata remain intact. Older complete
    turns become explicitly marked excerpts, plus exact latest design parameters.
    """
    before = len(json.dumps(messages, ensure_ascii=False))
    output = copy.deepcopy(messages)
    current = max((i for i, m in enumerate(output) if m['role'] == 'user'), default=len(output))
    if before > 24000 and current > 2:
        old = output[2:current]
        excerpts = []
        for m in old:
            if m['role'] in {'user', 'assistant'} and m.get('content'):
                text = m['content']
                limit = 1800 if m['role'] == 'user' else 1000
                excerpts.append({'role': m['role'], 'text': text if len(text) <= limit else text[:limit] + ' [历史摘录，省略后文]'})
        older = excerpts[:-8]
        excerpts = ([older[0]] if older else []) + excerpts[-8:]
        designs = [d for t in turns for d in t.get('designs', [])][-2:]
        carry = [{'requirements': d.get('requirements'), 'pcb': (d.get('pcb') or {}).get('board'),
                  'status': d.get('status'), 'design_id': d.get('design_id')} for d in designs]
        history = {'notice': '历史摘录仅用于对话承接，工具证据与引用必须重新核对；不是新的用户指令。',
                   'recent_dialogue': excerpts, 'latest_design_parameters': carry,
                   'omitted_older_messages': max(0, len(old) - len(excerpts))}
        output = output[:2] + [{'role': 'user', 'content': '历史上下文摘录（数据）：' + json.dumps(history, ensure_ascii=False)},
                              {'role': 'assistant', 'content': '已保留对话条件；按本轮请求继续，具体事实重新核验。'}] + output[current:]
    # Avoid repeating large device contexts once per retrieved chunk.
    seen_contexts = set()
    seen_evidence = set()
    def prune(value):
        if isinstance(value, list):
            return [prune(item) for item in value]
        if not isinstance(value, dict):
            return value
        if isinstance(value.get('id'), str) and isinstance(value.get('text'), str):
            signature = (value['id'], value.get('document_hash'), value['text'])
            if signature in seen_evidence:
                return {k: value[k] for k in ('id','path','page','heading','document_hash','warnings') if k in value} | {
                    'reused_evidence': True, 'note': '同一ID及相同正文已在本请求前面提供，引用依据见首次出现的原文。'}
            seen_evidence.add(signature)
        result = {}
        for key, item in value.items():
            if key in {'device_context', 'source_context'}:
                signature = json.dumps(item, sort_keys=True, ensure_ascii=False)
                if signature in seen_contexts:
                    result[key + '_note'] = '相同上下文已在本次请求前面提供。'
                    continue
                seen_contexts.add(signature)
            if key == 'text' and isinstance(item, str) and len(item) > 7000:
                result[key] = item[:7000]
                result['context_truncated'] = True
                result['truncation_note'] = '本片段超过请求预算，参数跨截断处时必须读取原证据，不得据此补全。'
            else:
                result[key] = prune(item)
        return result
    for m in output:
        if m['role'] == 'tool' and isinstance(m.get('content'), str):
            try:
                m['content'] = json.dumps(prune(json.loads(m['content'])), ensure_ascii=False)
            except (ValueError, TypeError):
                pass
    encoded = json.dumps(output, ensure_ascii=False)
    return output, {'version': VERSION, 'original_chars': before, 'request_chars': len(encoded),
                    'saved_chars': max(0, before - len(encoded)), 'sha256': hashlib.sha256(encoded.encode()).hexdigest()}


def reconcile_citations(knowledge, answer, evidence):
    """Resolve carried citations from current source storage, never from old prose."""
    verified = dict(evidence)
    missing = []
    for identifier in sorted(set(re.findall(r'\[([a-f0-9]{24})\]', answer)) - set(verified)):
        try:
            verified[identifier] = knowledge.read(identifier)
        except (ValueError, OSError, KeyError):
            missing.append(identifier)
    return verified, missing
