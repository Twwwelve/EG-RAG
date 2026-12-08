"""Request projections and evidence guards around the existing LangGraph runtime."""
import copy
import hashlib
import json
import re
from .engineering_retrieval import models
from .memory.conditions import design_names

VERSION = 'eg-harness-v1'

CAD_OBJECT = r'原理图|电路图|电路板|PCB|schematic|布线|板图|KiCad\s*(?:工程|项目)'
CAD_ACTION = r'生成|画|绘制|导出|制作|布局|布线|重跑|重新核验|设计|更新|重做|build|generate|draw|route|export|design'
NO_CAD = re.compile(
    r'(?:不要|不需要|不用|无需|先不)\s*(?:再|实际)?\s*(?:生成|出图|绘制|画|设计|导出|做板)|'
    r'(?:仅|只(?:需|要)?)\s*(?:解释|分析|说明|给.*?方案)|'
    r'(?:解释|介绍|如何|怎样|为什么|怎么).{0,12}(?:生成|绘制|设计)', re.I)
NEW_TARGET = re.compile(r'其他器件|别的器件|换型号|另一种|另外一种|换个|换(?:一种|一个)(?:器件|型号|芯片)|另一(?:块板|款芯片)|新(?:建一个|的)\s*(?:不同|其他)', re.I)
CAD_REFERENCE = re.compile(r'之前|上一版|上次|上面|上述|这版|这块|这个方案|该方案|沿用|基于|继续|重新|重跑|再生成|重做')
DESIGN_CHANGE = re.compile(r'改成|改为|调整|修改|改一下', re.I)
CAD_PARAMETER = re.compile(r'供电|电压|地址|上拉|温度|阈值|尺寸|速率|alert|therm|0x|\d\s*(?:v|k?hz|mm|pf|度|℃)', re.I)
DISPUTE = re.compile(r'冲突|矛盾|不一致|不相符|相悖|相反|工具拒绝|手册.{0,24}(?:但是|但|却)|(?:datasheet|manual).{0,60}(?:conflict|contradict|disagree)', re.I)


def requested_cad(question):
    """Recognize an artifact request independently of the planner's proposal."""
    if NO_CAD.search(question):
        return False
    return bool(re.search(CAD_OBJECT, question, re.I) and re.search(CAD_ACTION, question, re.I))


def tmp117_only(question):
    parts = models(question)
    return bool(parts) and parts <= {'TMP117', 'TMP117AIDRVR'} and not re.search(
        r'(?:不要|不用|排除|替代|替换掉|参照|参考|类似|without)\s*TMP117|'
        r'TMP117\s*(?:只是示例|仅作参考|替换为|换成|换为|为例)', question, re.I)


def needs_candidate_search(state):
    question = state['question']
    return bool(not models(question) and needs_engineering_context(state)
                and re.search(r'选型|选哪|选什么|怎么选|如何选|怎样选|推荐.{0,8}(?:器件|芯片|运放)|选择.{0,12}(?:器件|模块|运放|转换器|比较器)', question))


def cad_target(state):
    """Resolve TMP117 only from the user's request or a bounded same-thread reference."""
    question = state['question']
    if NO_CAD.search(question) or NEW_TARGET.search(question):
        return None
    part_names = models(question)
    if requested_cad(question) and tmp117_only(question):
        return {'origin': 'explicit'}
    if part_names and not tmp117_only(question):
        return None
    changes_parameter = bool(DESIGN_CHANGE.search(question) and CAD_PARAMETER.search(question))
    artifact_requested = requested_cad(question) or bool(
        CAD_REFERENCE.search(question) and re.search(r'出(?:图|一版|工程)|重跑|重做', question))
    if not (artifact_requested or changes_parameter):
        return None
    names = design_names(question)
    if len(names) > 1:
        return None
    for turn in reversed(state.get('turns', [])[-8:]):
        earlier = turn.get('question', '')
        if NEW_TARGET.search(earlier) or (models(earlier) and not tmp117_only(earlier)):
            break
        earlier_names = design_names(earlier)
        if names and earlier_names and names.isdisjoint(earlier_names):
            break
        for design in reversed(turn.get('designs', [])):
            if design.get('kind') in {'tmp117_design', 'tmp117_pcb'} and design.get('design_id'):
                remembered_name = (design.get('condition_snapshot') or {}).get('design')
                if names and remembered_name not in names and names.isdisjoint(earlier_names):
                    continue
                return {'origin': 'previous_artifact', 'design': design}
        if artifact_requested and tmp117_only(earlier) and (not names or names == earlier_names):
            return {'origin': 'previous_request'}
        if not (needs_engineering_context({'question': earlier}) or CAD_REFERENCE.search(earlier)):
            break
    return None


def design_enabled(state):
    return cad_target(state) is not None


def needs_engineering_context(state):
    question = state.get('question', '')
    pattern = r'电子|器件|电路|PCB|KiCad|I[²2]C|供电|引脚|封装|电容|电阻|测温|ALERT|上拉|风机|寄存器|网表|ERC|DRC|降压|升压|运放|分压|滤波|带宽|比较器|迟滞|采样|稳压|放大器|阈值|BUCK|MOSFET|op.?amp|voltage divider|low.pass|comparator|ADC|LDO'
    if models(question) or re.search(pattern + r'|数据手册|手册.{0,16}(推荐|典型)|上升时间|\d\s*V\s*(转|降至|升至)\s*\d', question, re.I):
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
        return bool(prior and (models(prior[0]['question']) or re.search(pattern, prior[0]['question'], re.I)))
    return False


def tool_failed(result):
    return isinstance(result, dict) and ('error' in result or result.get('status') == 'failed' or
           isinstance(result.get('checks'), dict) and result['checks'].get('passed') is False)


def request_context(messages, turns=(), *, forgotten_after=None):
    """Prune replayed tool payloads without mutating durable conversation history.

    Current-turn tool pairs and thinking metadata remain intact. Older complete
    turns become explicitly marked excerpts, plus exact latest design parameters.
    """
    before = len(json.dumps(messages, ensure_ascii=False))
    output = copy.deepcopy(messages)
    current = max((i for i, m in enumerate(output) if m['role'] == 'user'), default=len(output))
    if forgotten_after and current > 2:
        latest_affected = max((turn['message_index'] + 1 for turn in turns
                               if turn.get('completed_at', '') <= forgotten_after), default=2)
        if not turns:
            latest_affected = current
        start = min(current, max(2, latest_affected))
        # The graph's extra runtime system message is absent from stored message indexes.
        if start > 2:
            start = min(current, start + 1)
        output = output[:2] + output[start:]
        turns = [turn for turn in turns if turn.get('completed_at', '') > forgotten_after]
        current = max((i for i, m in enumerate(output) if m['role'] == 'user'), default=len(output))
    # Repair instructions belong to their original turn, not later questions.
    if current>2:
        output=output[:2]+[m for m in output[2:current] if m.get('role')!='system']+output[current:]
        current=max((i for i,m in enumerate(output) if m['role']=='user'),default=len(output))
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
    for i, m in enumerate(output):
        if i == current:
            seen_contexts.clear()
            seen_evidence.clear()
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
