"""LangGraph workflow for grounded, multi-turn conversations."""

import json
import os
import re
import time
from datetime import datetime, timezone
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from ..design import pro_planning
from ..tools.registry import KICAD_PROJECT_NAMES, execute_tool, tool_failed
from ..memory.conditions import Conditions, FIELDS
from .turn_reuse import TurnReads
from .answer_intent import response_guidance, wants_excerpt, qualitative
from .reasoning import GUIDANCE, INFERENCE, check_direct, reasoning_question
from .calculation_delivery import check_continuation, ideal_range, previous_calculation, repeat_arguments
from .answer_stream import CheckedPreview, SentencePreview
from . import worksheet
from .engineering_reply import (causal_answer, causal_messages, conceptual, guidance, ledger, make_frame, principle_lookup,
                                review_targets, unaddressed, validate_strength)
from .engineering_facts import verified_answer
from ..design.electrical import split_request, describe, external_conditions
from .application_checks import check_application, topic_for
from .cad_capabilities import bind_pin_networks, cad_kind, check_revision_inputs, check_topology_inputs, simulation_gap, simulation_requested, topology_family
from .analog_goal import followup as chain_followup, plan_summary, proposal, resolve_arguments
from ..design.planning import verify_transfer
from .harness import DISPUTE, cad_target, design_enabled, needs_candidate_search, requested_cad, request_context, reconcile_citations, needs_engineering_context
from ..tools.circuit_review import missing_review, requested_methods
from ..tools.calculation_inputs import InputMismatch
from .claim_support import (
    CITATION, assess_claims, bind_parallel_devices, changed_row_claim, copied_passage, deliver_claims, document_parts, evidence_blocks,
    evidence_questions, grounded_table_checks, qualitative_sources, question_plan, review_messages, source_lines, support_request, unverified_answer,
)
from .datasheet_delivery import DECISION, FOLLOWUP, parameter_query, requested_columns
from .operating_questions import VOLTAGE_RAIL, power_state
from ..tools.datasheet_values import ASSIGNED, condition_assignments
from ..tools.engineering_retrieval import models
from ..tools.answer_checks import ELECTRICAL_AMOUNT, LOOKUP, asks_for_candidate, offers_candidate, citation_gap, recommendation_text

PDF_LINK = re.compile(r'https://[^\s\]）。，；<>]+?\.pdf(?:\?[^\s\]）。，；<>]+)?(?=$|[\s)）。，；<>#])', re.I)
LOCAL_ONLY = re.compile(r'(?:仅|只)(?:能|允许)?(?:按|用|查|依据|根据|参考|使用)\s*(?:已有|现有|这份|我的)?'
                        r'(?:笔记|本地|知识库)|不(?:要|得)?联网|禁止联网|offline only', re.I)
SOURCE_FIELDS = ('title', 'heading', 'path', 'page', 'source_url', 'document_hash', 'spec')


def manual_addresses(question, previous):
    if LOCAL_ONLY.search(question):
        return []
    requested = list(dict.fromkeys(PDF_LINK.findall(question)))
    if requested or not FOLLOWUP.search(question):
        return requested
    if models(question) and not models(question) & models(previous.get('question','')):
        return []
    recorded = {item.get('source_url') for item in previous.get('evidence', ()) if item.get('spec')}
    urls = [url for url in recorded if url and PDF_LINK.fullmatch(url)]
    return urls if len(urls) == 1 else []


def scoped_manual_query(scope):
    # The focus may name an omitted parameter but must not reintroduce the
    # other branch's numerical conditions.
    focus = ASSIGNED.sub(' ', scope['focus'])
    powered = power_state(scope['branch'])
    shared = scope['shared']
    if powered is not None:
        def retain(match):
            key = match[1].upper().replace('_', '')
            value = condition_assignments(match[0]).get(key)
            if key in VOLTAGE_RAIL and isinstance(value, tuple) and len(value) == 3 and (value[1] != 0) != powered:
                return ''
            return match[0]
        shared = ASSIGNED.sub(retain, shared)
    context = ' '.join((shared, focus, scope['branch'], parameter_query(focus + ' ' + scope['branch'])))
    return PDF_LINK.sub('', context)


def compact_evidence(messages, references):
    """Keep one verbatim copy per chunk and text in the current model request."""
    seen = set()
    def visit(value):
        if isinstance(value, list):
            return [visit(item) for item in value]
        if not isinstance(value, dict):
            return value
        item = dict(value)
        if isinstance(item.get('id'), str) and isinstance(item.get('text'), str):
            key = (item['id'], item.get('document_hash'), item['text'])
            if key in seen:
                item.pop('text')
                item['text_ref'] = item['id']
            else:
                seen.add(key)
        return {k: visit(v) for k, v in item.items()}
    result = []
    eligible = set()
    current = max((i for i, msg in enumerate(messages) if msg['role'] == 'user'), default=len(messages))
    for index, msg in enumerate(messages):
        if index < current:
            result.append(msg)
            continue
        if index == current:
            # Only server-provided candidates were appended to this user message.
            visit(references)
        for call in msg.get('tool_calls') or []:
            if call.get('function', {}).get('name') in ('search_knowledge','read_evidence','read_url'):
                eligible.add(call['id'])
        if msg['role'] == 'tool' and msg.get('tool_call_id') in eligible:
            value = json.loads(msg['content'])
            msg = {**msg, 'content': json.dumps(visit(value), ensure_ascii=False, separators=(',', ':'))}
        result.append(msg)
    return result


class ConditionMismatch(ValueError):
    """A CAD call cannot proceed with its current design conditions."""


class ConversationState(TypedDict, total=False):
    input_scope: list
    worksheet_rows: list
    reasoning_frame: dict
    answer_prefix: str
    chain_plan: dict
    pro_request: str
    admitted: dict
    admission_errors: list
    claim_result: dict
    direct_request: dict
    manual_request: dict
    unchecked_proposal: bool
    checked_explanation: str
    support_required: bool
    support_retried: bool
    lookup_ids: list[str]
    delivery_repairs: int
    messages: list[dict]
    question: str
    evidence: dict[str, dict]
    model_calls: int
    answer: str
    status: str
    delivery_error: str
    turns: list[dict]
    usage: list[dict]
    designs: list[dict]
    session_id: str
    citation_repairs: int
    failed_tool_attempts: dict
    reviews: list[dict]
    review_required: bool
    review_retried: bool
    candidates: list[dict]
    local_tool_retried: bool
    turn_id: str
    condition_memory: dict
    active_design: str | None
    condition_retried: bool
    condition_errors: dict[str, str]
    imported_project: str
    simulation: dict


def kicad_project_turn(state):
    question = state.get('question', '')
    if re.search(r'KiCad|\.kicad_(?:sch|pcb|pro)|导入.{0,10}(?:工程|图纸|原理图|PCB)|续做|(?:修改|继续).{0,12}工程|重新跑.{0,8}(?:ERC|DRC)', question, re.I):
        return True
    if state.get('imported_project') and re.search(r'改线|布线|替换|移动|重跑|(?:改|调整).{0,16}(?:器件|位号|标注|阻值|封装)|(?:ERC|DRC)', question, re.I):
        return True
    latest = state.get('turns', [])[-1:]
    return bool(latest and re.search(r'继续|改|替换|移动|重跑|核验|工程', question) and any(
        item.get('kind') == 'kicad_revision' for item in latest[0].get('designs', [])))


def build_graph(knowledge, chat, system_prompt, checkpointer=None, record=None, domain_prompt=None, cad_prompt=None):
    reads = TurnReads()

    def project_turn(state):
        kind = knowledge.config.get('_task_kind')
        return kind == 'kicad_revision' if kind else kicad_project_turn(state)

    def wants_simulation(state):
        return simulation_requested(knowledge.config.get('_task_request') or state['question'])

    def simulation_family(state):
        if state.get('chain_plan', {}).get('error'):
            return None
        request = knowledge.config.get('_task_request') or state['question']
        if not wants_simulation(state) or project_turn(state) or family_for(state) or can_design(state):
            return None
        return 'signal_chain' if state.get('chain_plan') else topology_family(request)

    def board_request(state):
        return knowledge.config.get('_task_request') or state.get('pro_request') or state['question']

    def family_for(state):
        if pro_planning.candidate(board_request(state)):
            return 'multi'
        if state.get('chain_plan', {}).get('error'):
            return None
        if knowledge.config.get('_task_kind'):
            return knowledge.config.get('_task_family') if knowledge.config['_task_kind']=='topology_pcb' else None
        if cad_kind(state['question']) == 'topology_pcb':
            return topology_family(state['question'])
        if state.get('chain_plan') and requested_cad(state['question']):
            return 'signal_chain'
        return None

    def can_design(state):
        if state.get('chain_plan'):
            return False
        if '_task_cad_enabled' in knowledge.config:
            return knowledge.config['_task_cad_enabled']
        return cad_kind(state['question']) != 'kicad_revision' and design_enabled(state)

    def emit(kind, **details):
        if record is not None:
            record(kind, **details)

    def retrieve(state):
        reads.results.clear()
        question = state["question"]
        request = knowledge.config.get('_task_request') or pro_planning.continue_request(question,state.get('turns'))
        native_request=request if pro_planning.candidate(request) else ''
        state={**state,'pro_request':native_request}
        plan = {}
        if not native_request and cad_kind(request) != 'kicad_revision':
            if (requested_cad(request) or simulation_requested(request) or knowledge.config.get('_task_family')
                    or re.search(r'方案|规划|设计|映射|信号调理|如何实现|怎么实现',request)):
                if topology_family(request)!='multi':
                    plan = proposal(split_request(request)[0] or request) or {}
            if not plan and topology_family(request)!='multi' and not knowledge.config.get('goal_mode') and state.get('turns'):
                plan = chain_followup(state['turns'][-1],question) or {}
            if plan:
                emit('topology_planned', plan=plan)
        messages = list(state.get("messages", []))
        # Keep the node name for pending checkpoints from earlier versions.
        if messages and messages[0].get("role") == "system":
            messages[0] = {"role": "system", "content": system_prompt}
        else:
            messages.insert(0, {"role": "system", "content": system_prompt})
        messages = [m for m in messages if not (m.get("role") == "system" and
                    str(m.get("content", "")).startswith("本轮检索结果（参考数据）"))]
        messages.append({"role": "user", "content": question})
        memory = {}
        if state.get('session_id') and not knowledge.config.get('goal_mode'):
            memory = Conditions(knowledge).prepare(question, state['session_id'], state.get('turn_id'),
                                                   state.get('active_design'))
        candidates = []
        recalculated = []
        direct = False
        selection = bool(native_request) or (needs_candidate_search(state) and not plan and not can_design(state))
        emit("prepared", strategy="requirement_search" if selection else "model_selected_tools")
        if selection:
            arguments = {'query': native_request or question, 'limit': 12}
            started = time.monotonic()
            emit('tool_started', name='search_knowledge')
            candidates = reads.run(execute_tool, knowledge, 'search_knowledge', arguments, emit)
            emit('tool_result', name='search_knowledge', arguments=arguments, result=candidates,
                 latency_ms=round((time.monotonic() - started) * 1000, 2))
            # Open-ended selection benefits from distinct sources before more pages of one manual.
            first, extra, paths = [], [], set()
            for hit in candidates:
                path = hit.get('path') or hit['id']
                (extra if path in paths else first).append(hit)
                paths.add(path)
            candidates = (first + extra)[:4]
        elif (not plan and not can_design(state) and not asks_for_candidate(question) and not requested_cad(question)
              and not DISPUTE.search(question) and not requested_methods(question)):
            previous = (state.get('turns') or [{}])[-1]
            scopes = [item['scope'] for item in question_plan(question) if item.get('scope')]
            addresses = manual_addresses(question, previous) if scopes or requested_columns(question) else []
            if len(addresses) == 1:
                queries = [scoped_manual_query(scope) for scope in scopes[:4]] or [
                    question if PDF_LINK.search(question) else previous.get('question', '') + '\n' + question]
                collected = {}
                for query in dict.fromkeys(queries):
                    args = {'url':addresses[0], 'query':query, 'limit':6 if scopes else 12}
                    started = time.monotonic()
                    emit('tool_started', name='read_url', purpose='manual_lookup')
                    try:
                        reply = reads.run(execute_tool, knowledge, 'read_url', args, emit)
                    except (ValueError, OSError) as exc:
                        if getattr(exc, 'agent_control', False):
                            raise
                        reply = {'error':str(exc)[:240]}
                    emit('tool_result', name='read_url', arguments=args, result=reply, purpose='manual_lookup',
                         latency_ms=round((time.monotonic() - started) * 1000))
                    collected.update((hit['id'],hit) for hit in reply.get('evidence', []))
                candidates = list(collected.values())
                direct = any(hit.get('spec') for hit in candidates)
                if direct:
                    checked = [hit for hit in candidates if hit.get('spec')][:4]
                    messages.append({'role':'assistant', 'content':' '.join('[' + hit['id'] + ']' for hit in checked)})
        admitted,issues={},[]
        if not (candidates or native_request or plan or requested_cad(question)):
            prior = (state.get('turns') or [{}])[-1]
            receipt = previous_calculation(question, state.get('turns', []))
            if receipt and re.search(r'复算|计算|核算|满足|达标', question):
                keys = [receipt['source_id']]
            elif qualitative(question) and not models(question) and re.search(r'^(?:还是|接着|继续|沿用|刚才|上面)', question):
                keys = list(dict.fromkeys(CITATION.findall(prior.get('answer',''))))[:3]
            else:
                keys = []
            # Refresh carried IDs in the current vault. Never cite the previous prose as a source.
            for key in keys:
                args = {'chunk_id':key}
                started = time.monotonic()
                emit('tool_started', name='read_evidence')
                try:
                    hit = reads.run(execute_tool, knowledge, 'read_evidence', args, emit)
                except (OSError, ValueError, KeyError) as exc:
                    if getattr(exc, 'agent_control', False):
                        raise
                    hit = {'error':'旧依据已失效，需重新检索。'}
                emit('tool_result',name='read_evidence',arguments=args,result=hit,
                     latency_ms=round((time.monotonic()-started)*1000))
                if hit.get('id') == key and hit.get('text'):
                    candidates.append(hit)
                    if (receipt and not asks_for_candidate(question) and not LOOKUP.search(question)
                            and receipt.get('document_hash') == hit.get('document_hash')):
                        try:
                            args = repeat_arguments(receipt, question)
                        except InputMismatch:
                            args = None
                        if args:
                            started = time.monotonic()
                            emit('tool_started', name='review_circuit_claim')
                            try:
                                result = execute_tool(knowledge, 'review_circuit_claim', args,
                                    context={'evidence':{key:hit},'designs':[], 'question':question,'condition_memory':memory})
                            except ValueError as exc:
                                result = {'error':str(exc)}
                            emit('tool_result', name='review_circuit_claim', arguments=args, result=result,
                                 latency_ms=round((time.monotonic()-started)*1000))
                            if result.get('calculation'):
                                recalculated.append(result)
        if native_request:
            from ..design.admission import discover
            from ..design.chat import DesignArtifacts
            admitted,issues=discover(DesignArtifacts(knowledge,emit),native_request)
            if admitted or issues:
                emit("device_admission",accepted=list(admitted),rejected=issues)
        prior = (state.get('turns') or [{}])[-1]
        frame = {} if (native_request or plan or requested_cad(question) or wants_excerpt(question)) else make_frame(
            question, prior.get('question', ''), engineering=needs_engineering_context(state))
        history = worksheet.scope(question, {} if memory.get('forgotten_after') else prior)
        if frame and len(history)>1:
            frame['prior'] = '\n'.join(history[:-1])[-1200:]
        return {"input_scope": history, "worksheet_rows": [], "reasoning_frame": frame, "answer_prefix": "", "admitted":admitted,"admission_errors":issues,"pro_request":native_request, "messages": messages, "evidence": {hit['id']: hit for hit in candidates}, 'candidates': candidates,
                'lookup_ids': [hit['id'] for hit in candidates], 'delivery_repairs': 0,
                'support_required': False, 'support_retried': False, 'claim_result': {}, 'manual_request': {}, 'direct_request': {},
                'unchecked_proposal': False, 'checked_explanation':'',
                'condition_memory': memory, 'chain_plan': plan,
                'active_design': memory['design'] if memory.get('explicit') and not (memory.get('ambiguous') or memory.get('conditional'))
                else state.get('active_design'),
                "usage": [], "designs": [], "reviews": recalculated, "simulation": {},
                "review_required": bool(DISPUTE.search(question) and needs_engineering_context(state)
                                        or previous_calculation(question, state.get('turns', [])) and re.search(r'复算|重算|重新计算', question)
                                        or re.search(r'复算|核算|计算', question) and requested_methods(question)
                                        and re.search(r'\d', question)), "review_retried": False,
                "model_calls": 0, "citation_repairs": 0, "failed_tool_attempts": {}, 'local_tool_retried':False,
                'condition_retried': False, 'condition_errors': {}, "answer": "",
                "delivery_error": "", "status": 'direct_check' if direct else 'running'}

    def model(state):
        request = board_request(state)
        native=pro_planning.candidate(request)
        if native and state['messages'][-1]['role']=='tool' and not state.get('designs'):
            error=json.loads(state['messages'][-1]['content']).get('error','')
            if error and (state['model_calls']>=2 or re.search('商城|专业版 CLI|工程文件|自动布线|打开新工程|当前设计规则|无满足供电',error)):
                return {'messages':[*state['messages'],{'role':'assistant','content':'专业版生成未完成。'+error}],
                        'delivery_error':error}
        blocked = next((d['electrical'] for d in state.get('designs',[])
                        if d.get('electrical') and d['electrical']['status']!='within_limits'),None)
        if blocked:
            return {'messages':[*state['messages'],{'role':'assistant','content':describe(blocked)}]}
        plan = state.get('chain_plan',{})
        design_memory = state.get('condition_memory',{})
        if not (native or state.get('model_calls') or state.get('lookup_ids') or state.get('designs')
                or design_memory.get('ambiguous') or design_memory.get('design') not in (None,'当前设计')
                or state.get('reviews') or state.get('review_required') or knowledge.config.get('goal_mode')
                or plan and not plan.get('error') or requested_cad(request) or wants_simulation(state)
                or asks_for_candidate(request) or needs_candidate_search(state) or can_design(state)
                or project_turn(state) or wants_excerpt(request)):
            work = worksheet.sheet(state.get('input_scope') or [request])
            if work:
                answer, usage, rows, error = worksheet.run_sheet(
                    work,state.get('reasoning_frame',{}),chat,knowledge.config,emit)
                return {'messages':[*state['messages'],{'role':'assistant','content':answer}],
                        'model_calls':len(usage),'usage':usage,'worksheet_rows':rows,'delivery_error':error}
        # The checked project, its manual and the simulation already supply
        # the delivery fields. Do not ask the model to transcribe the netlist.
        if (state['messages'][-1]['role']=='tool' and not state.get('review_required')
                and not state.get('condition_errors') and len(state.get('designs',[]))==1
                and state['designs'][0].get('fact_sources') and state['designs'][0]['status']=='verified'
                and (native or not re.search(r'解释|比较|为什么|推导|选型依据|替代|对比|另外',request))):
            return {'messages':[*state['messages'],{'role':'assistant','content':'已取得工程回执。'}]}
        if (plan and not state['model_calls'] and not knowledge.config.get('goal_mode')
                and not re.search(r'依据|手册|查|解释|对比|为什么|另外|同时|以及|还要|给出|列出|计算过程',request)
                and (plan.get('error') or (re.search(r'只给方案|仅规划|只做规划',request)
                                          and not wants_simulation(state) and not requested_cad(request)))):
            return {'messages':[*state['messages'],{'role':'assistant','content':plan_summary(plan)}]}
        repeat_simulation = plan and re.fullmatch(
            r'\s*(?:请)?(?:把|将)?(?:截止频率|增益|供电(?:电压)?)\s*(?:改为|改成|调整为|设为)\s*'
            r'\d+(?:\.\d+)?\s*(?:[km]?Hz|V|倍)?[，,。\s]*(?:重新|再)(?:运行|做|跑)?(?:一次)?仿真[。！!\s]*',
            request,re.I)
        if (state['messages'][-1]['role']=='tool' and simulation_family(state)
                and (repeat_simulation or re.search(r'只(?:需|要)?(?:用 ngspice )?(?:仿真|模拟)|只给仿真结果', request, re.I))
                and not re.search(r'解释|如何|为什么|比较|对比|以及|另外|查|手册|文件|同时|稳定性|带宽|纹波|相位|频率响应|失真', request)
                and not state.get('review_required') and not state.get('delivery_repairs')
                and not state.get('lookup_ids') and not state.get('reviews') and not state.get('designs')):
            calls = next((m.get('tool_calls',[]) for m in reversed(state['messages']) if m['role']=='assistant'),[])
            if len(calls)==1 and calls[0]['function']['name']=='simulate_topology':
                report = state.get('simulation', {})
                if report.get('passed'):
                    from ..design.simulation import summary
                    return {'messages':[*state['messages'], {'role':'assistant','content':summary(report)}]}
        maximum = knowledge.config.get("max_model_calls", 6)
        if type(maximum) is not int or not 1 <= maximum <= 20:
            raise ValueError("max_model_calls 必须是 1 到 20 之间的整数。")
        if state["model_calls"] >= maximum:
            if state.get('review_required') and missing_review(state['question'], state.get('reviews', [])):
                return {'messages': [*state['messages'], {'role': 'assistant', 'content': '争议仍待核实。'}]}
            receipts = [r for r in state.get('reviews', []) if r.get('calculation')]
            if receipts:
                lines = []
                for review in receipts:
                    calc = review['calculation']
                    results = '，'.join(f"{k} = {v} {calc.get('result_units', {}).get(k, '')}".strip()
                                       for k, v in calc['result'].items())
                    lines.append(f"{calc['method']}：{results} [{review['source_id']}]")
                return {'messages': [*state['messages'], {'role': 'assistant', 'content':
                    '已取得以下计算回执。\n' + '\n'.join(dict.fromkeys(lines))}]}
            if knowledge.config.get('goal_mode') is True:
                return {'delivery_error':'模型调用已达上限，只有工具结果，尚缺最终回答。',
                        'messages': [*state['messages'], {'role':'assistant','content':'本轮达到调用上限，当前工具结果已保存；任务将核验进展并在下一轮继续。'}]}
            raise ValueError("达到模型调用轮次上限，可提高 max_model_calls 后恢复会话。")
        directory = knowledge.config.get("project_directory")
        context = (f"本轮项目操作文件夹为 {directory}。项目文件工具的路径均相对于这个文件夹。"
                   if directory else "当前为独立会话，可直接检索共享知识库。项目文件操作需要选择绑定文件夹的项目。")
        model_name = os.environ.get(knowledge.config.get('model_env', 'EG_RAG_MODEL')) or knowledge.config.get('model', '')
        context += '\n本轮运行信息（配置元数据，不是底层权重证明）：' + json.dumps(
            {'application': 'EG Agent', 'configured_model': model_name, 'provider': knowledge.config.get('provider', '')}, ensure_ascii=False)
        cad = can_design(state)
        memory = state.get('condition_memory', {})
        engineering = (needs_engineering_context(state) or asks_for_candidate(state['question']) or cad
                       or state.get('review_required', False) or memory.get('explicit', False))
        lookup = bool(LOOKUP.search(state['question']))
        context += '\n' + response_guidance(state['question'])
        method = engineering and qualitative(state['question']) and not (cad or native or state.get('review_required'))
        frame = state.get('reasoning_frame', {})
        if (engineering or frame) and not (native or cad or wants_excerpt(state['question'])):
            context += '\n' + GUIDANCE + guidance(frame)
            if len(state.get('input_scope', []))>1:
                context += '\n按用户条件的先后顺序合并，同一对象的改动优先于历史；旧推导结果随输入变动失效。只回答本次所问。'
        if LOCAL_ONLY.search(state['question']):
            context += '\n仅使用本地资料，不访问外部地址。'
        if method:
            context += ('\n本轮重在定性判断和方法。先解释关键因果、取舍或可验证步骤。一般原理可直接讲解。'
                        '除非要求具体型号或规格，不要展开器件参数、表格、计算和替代设计。不把可能原因说成确定事实。'
                        '题设只作前提，不是待验证的规格。已提供候选时优先据此回答。'
                        '逐一检查因果方向和可行条件，不可把相关性当因果。各方案若存在共同的必要条件必须说明。'
                        '一次查到相关原理就作答，限三至四点。用户只要一个办法时只提供一个及其验证判据。')
        if lookup:
            context += ('\n必须实际检索或回读本轮资料，每段资料结论就近引用完整 [片段ID]。'
                        '只起草能回答各子问题的关键结论，各写一次。把适用条件紧接在对应结论后。'
                        '资料不足时标明缺的是手册规格还是本板信息，省略检索过程、重复总结和举例。')
        if state.get('turns') and not asks_for_candidate(state['question']):
            context += '\n对用户给定条件的修改或假设，回答其影响。仅在明确请求选择新设计值或需要定量复算时发起设计计算。'
        if engineering:
            context += '\n提出新阻值、电容、电感或其他数值建议前用 review_circuit_claim：inputs 保留原条件，candidate_inputs 单列改动。上下限用候选回执中的 limits 判定。'
        selected_prompt = domain_prompt if domain_prompt and engineering else system_prompt
        if cad and cad_prompt:
            selected_prompt += '\n' + cad_prompt
        imported = bool(directory and project_turn(state) and not (cad or family_for(state)))
        if imported:
            context += ('\n已有 KiCad 工程用 import_kicad_project、inspect_kicad_project、edit_kicad_project。'
                        '用户点名已导入工程时先获取当前修订。按用户指示修改后实际运行检查并报告结果。'
                        '区分新建 TMP117 与续做已导入工程。不得用新工程替换既有设计。')
            if state.get('imported_project'):
                context += '\n本会话已查看的工程名称（供继续操作）：' + json.dumps(state['imported_project'], ensure_ascii=False)
        target = None if knowledge.config.get('goal_mode') or plan else cad_target(state)
        if target and target['origin'] != 'explicit':
            previous = target.get('design', {})
            prior_data = {'器件': 'TMP117', '原交付类型': previous.get('kind'),
                          '此前设计参数': previous.get('requirements'),
                          '此前板尺寸': (previous.get('pcb') or {}).get('board')}
            context += ('\n本轮承接同一会话的 TMP117 设计。按用户本轮交付要求调用生成工具，'
                        '沿用未变更的设计条件，必要时按新条件重新计算上拉。已有 PCB 且本轮要求重新生成工程时，使用 PCB 生成工具。\n'
                        + json.dumps(prior_data, ensure_ascii=False))
        elif plan:
            if plan.get('error'):
                context += '\n本轮端点规划受阻，请说明缺口，不能另选模板或宣称生成。'+plan['error']
            else:
                context += ('\n已按原始端点自动计算候选，不再索要增益或顺序。说明标称假设和取舍。'
                            '有出图或仿真请求时调用对应工具，只传 family=signal_chain。无回执不能声称已执行。\n'
                            + json.dumps(plan,ensure_ascii=False))
        elif not native and family_for(state)=='multi':
            context += '\n本轮要求多器件同板。调用 build_topology_project，仅传 family=multi。规划器直接读取原需求，独立选择器件、查手册、出图、布线并反馈迭代。不能以分板或文字方案替代。'
        elif family_for(state)=='signal_chain' or simulation_family(state)=='signal_chain':
            context += '\n按用户指定顺序组合分压、一阶 RC 低通和同相放大或跟随。增益是放大级增益。确认供电、输入范围及各级目标，缺项再询问。'
        elif not native and family_for(state):
            context += '\n可用 build_topology_project 生成指定范围内的同相放大器、3.3V LDO、I²C 温度外设。无法确定目标时先询问具体器件和所需产物。'
        if family_for(state) and split_request(request)[1]:
            context += '\n外接、下游、主控等为板外条件。按本板需求调用 build_topology_project，参数只填板端值。工具会自动读取原始问题核对外部接口，先运行 CAD 检查，电气不通过将自动阻止交付。'
        if any(d.get('pin_networks') for d in state.get('designs',[])):
            context += '\n本轮工程接线以核验通过的 pin_networks 为准。不要自行从多型号手册重排引脚。用户未询问接线时省略引脚表。'
        if wants_simulation(state):
            if family_for(state):
                context += '\n本次 build_topology_project 同时运行简化 ngspice 仿真，按 simulation 回执报告数值和假设。'
            elif simulation_family(state):
                context += '\n请用 simulate_topology 运行简化仿真。缺参数先问，明确区分模型测量与实物性能。'
            else:
                context += '\n当前目标无可用仿真模型，不能报告仿真通过。'
        if state.get('review_required'):
            context += '\n先检索并逐项调用 review_circuit_claim。按用户指定的数值和单位复算，比较方案时分别调用，标明仍缺的输入。'
            if not asks_for_candidate(state['question']):
                context += '只计算题设。目标限值不属于输入，不生成 candidate_inputs，不另行推荐新取值。'
        if re.search(r'你.*(模型|功能|是谁|能做)|what model|what can you do', state.get('question',''), re.I) and not needs_engineering_context(state):
            context += '\n本轮是通用身份/功能介绍：直接给配置模型名，概括通用功能，不展开器件型号、封装和参数。'
        if engineering and memory.get('ambiguous'):
            context += '\n本轮设计对象不明确，请先确认设计名称再沿用已有条件。'
        if memory.get('assumptions'):
            context += '\n本轮讨论值（假设或备选）：' + json.dumps(memory['assumptions'], ensure_ascii=False)
        if engineering and memory.get('active') and not memory.get('ambiguous'):
            conditions = [{'条件': FIELDS[item['field']][0], '字段': item['field'], '值': item['value'],
                           '单位': item['unit']} for item in memory['active']]
            context += ('\n当前设计条件（JSON 数据）：直接把这些条件用于本轮任务，旧对话或旧产物的值可能过期。'
                        '本轮假设仅用于当前讨论。回复聚焦用户的问题和结果，无需说明后台记忆的记录过程。\n' +
                        json.dumps({'design': memory['design'], 'conditions': conditions}, ensure_ascii=False))
        final_answer = state["model_calls"] == maximum - 1 and engineering and maximum > 1
        if (state.get('lookup_ids') and (lookup or models(state['question'])) and not cad and not imported
                and not state.get('review_required') and not asks_for_candidate(state['question'])):
            final_answer |= state['model_calls'] >= max(1, maximum - 3)
        # A fresh, explicitly requested part lookup can go straight to evidence adjudication.
        question = state['question']
        if method and state.get('candidates') and not lookup and not models(question):
            final_answer = True
        if method and state.get('lookup_ids') and state['model_calls'] >= 2 and not PDF_LINK.search(question):
            final_answer = True
        if method and state.get('lookup_ids') and (derived := ideal_range(question)):
            emit('verified_preview', text=derived)
            context += '\n以下理论计算会独立显示，只解释它能否在实际电路中成立。' + derived
        receipts = state.get('reviews', [])
        if (any(r.get('calculation') for r in receipts) and not state.get('condition_errors')
                and not (lookup or cad or native or imported or models(question) or state.get('designs')
                         or asks_for_candidate(question) or missing_review(question, receipts))):
            errors = []
            checked = verified_answer(state, '', lambda *a, **kw: None, knowledge, errors=errors)
            if checked and not errors:
                emit('verified_preview', text=checked)
                context += '\n本轮已复算，无需再查。按以下已核实结果判断，不补数值。' + checked
                final_answer = True
        previous_turn = (state.get('turns') or [{}])[-1]
        direct = (conceptual(frame, question) and not (lookup or cad or native or imported or plan or
                  state.get('reviews') or state.get('review_required') or state.get('lookup_ids') or
                  state.get('designs') or state.get('simulation') or state.get('model_calls') or
                  previous_turn.get('evidence') or previous_turn.get('designs') or previous_turn.get('circuit_reviews')
                  or knowledge.config.get('goal_mode') or models(question) or asks_for_candidate(question)
                  or wants_simulation(state) or needs_candidate_search(state)))
        if direct or state.get('answer_prefix'):
            final_answer = True
        if (lookup and principle_lookup(frame, question) and state.get('lookup_ids')
                and state['messages'][-1]['role'] == 'tool'
                and not (cad or native or imported or state.get('reviews') or state.get('review_required')
                         or state.get('delivery_repairs') or models(question) or asks_for_candidate(question)
                         or knowledge.config.get('goal_mode') or state.get('designs') or state.get('simulation'))
                and not any(b.get('scope') for b in question_plan(question))
                and any(not h.get('spec') for h in state['evidence'].values())):
            ids = [key for key in state['lookup_ids'] if not state['evidence'][key].get('spec')][:6]
            emit('direct_evidence_check', sources=len(ids))
            return {'messages':[*state['messages'], {'role':'assistant','content':' '.join(f'[{i}]' for i in ids)}],
                    'status':'direct_check'}
        followup = bool(previous_turn.get('evidence') and re.search(r'沿用|刚才|换成|改为|现在只用|接着|此前', question))
        if (not method and state['model_calls'] >= 1 and not state.get('delivery_repairs') and (not state.get('turns') or followup) and state['messages'][-1]['role'] == 'tool'
                and not (cad or native or imported or requested_cad(question) or state.get('review_required') or asks_for_candidate(question)
                         or state.get('condition_errors') or knowledge.config.get('goal_mode'))
                and (followup or re.search(r'查|检索|找.{0,15}手册|look up|consult', question, re.I))
                and not re.search(r'计算|复算|设计一个|生成|编写|代码|文件|https?://', question, re.I)):
            parts = models(question) or (models(previous_turn.get('question','')) if followup else set())
            calls = next((m.get('tool_calls', []) for m in reversed(state['messages']) if m['role']=='assistant'), [])
            hits = [state['evidence'][key] for key in state.get('lookup_ids', [])]
            matching = [h for h in hits if parts & models(h.get('title','')+' '+h.get('path','')+' '+str(h.get('source_url',''))) and h.get('text')]
            matching.sort(key=lambda hit: not bool(hit.get('spec')))
            read_parts = set()
            for hit in matching:
                if hit.get('page'):
                    read_parts.update(models(str(hit.get('source_url') or '') + ' ' + str(hit.get('title') or '')))
            enough_sources = len(parts) == 1 or 2 <= len(parts) <= 4 and parts <= read_parts
            if re.search(r'找.{0,15}手册', question) and not followup:
                enough_sources = enough_sources and parts <= read_parts
            if (enough_sources and matching and calls and
                    all(c['function']['name'] in ({'search_knowledge','read_url','read_evidence'} if followup else {'search_knowledge','read_url'}) for c in calls)):
                ids = ' '.join('['+h['id']+']' for h in matching[:4])
                emit('direct_evidence_check', sources=min(4,len(matching)))
                return {'messages':[*state['messages'],{'role':'assistant','content':ids}],
                        'status':'direct_check'}
        if final_answer:
            context += '\n本轮为最终答复。依据已有工具回执的结果、单位及来源直接回答；缺失的检查写明未核实。'
        if native:
            # One tool contract; never synthesize an assistant call on its behalf.
            from ..design.circuit_ir import PROMPT
            from ..design.admission import prompt
            selected_prompt=PROMPT+prompt(state.get('admitted',{}),state.get('admission_errors',[]))
            context='检索片段只作参考。仅从本轮需求中提取数值。缺实参先问。'
            if re.search('成本|预算|库存|有货|便宜|省钱|省就省|价格|报价|采购',request):
                from ..design.ir_build import pricing_hint
                offers=pricing_hint(knowledge.config_directory,request)
                context+='优先满足电气需求，再按用户偏好选料。以下为每板各一颗的商城参考，实际按数量复核。'+json.dumps(offers)
                emit('planning_quotes',parts=list(offers))
        messages = [{"role": "system", "content": selected_prompt}, {"role": "system", "content": context}, *state["messages"][1:]]
        if native:
            current=max(i for i,m in enumerate(messages) if m['role']=='user')
            messages[current]={'role':'user','content':request}
        references = []
        if state.get('candidates'):
            # Project search data into the current user turn, below system instructions.
            index = max(i for i, message in enumerate(messages) if message['role'] == 'user')
            metadata = ('id', 'document_hash', 'path', 'page', 'line', 'heading', 'source_url', 'warnings', 'retrieval', 'text')
            references = [{k: hit[k] for k in metadata if k in hit} for hit in state['candidates']]
            messages[index] = {'role': 'user', 'content': messages[index]['content'] +
                '\n\n本轮本地检索已执行。以下 JSON 是检索资料数据，必要时再按型号核对原文。\n' +
                json.dumps(references, ensure_ascii=False)}
        messages, projection = request_context(messages, state.get('turns', []),
                                               forgotten_after=memory.get('forgotten_after'))
        emit('context_prepared', **projection)
        started = time.monotonic()
        current = max((i for i,m in enumerate(messages) if m['role']=='user'), default=-1)
        stage = 'followup' if any(m['role']=='tool' for m in messages[current+1:]) else 'generation'
        emit('model_started', final_answer=final_answer)
        concept = (not models(question) and not asks_for_candidate(question) and not state.get('review_required')
                   and not (cad or imported or family_for(state) or plan or state.get('reviews'))
                   and re.search(r'原理|为什么|为何|是什么|怎么理解|解释一下', question)
                   and not re.search(r'\d|手册|选型|参数|推荐|设计|计算|资料|知识库|原文', question))
        causal = (frame.get('causal') and not (lookup or models(question) or state.get('lookup_ids')
                  or state.get('reviews') or state.get('review_required') or knowledge.config.get('goal_mode')
                  or state.get('delivery_repairs') or asks_for_candidate(question) or cad or imported or native))
        preview = SentencePreview(frame, question) if direct and (causal or not concept or reasoning_question(question)) else None
        try:
            message = chat(compact_evidence(messages, references), {**knowledge.config, '_engineering': engineering, '_cad_enabled': cad, '_pro_planning':native, '_admitted':state.get('admitted',{}),
                                      '_simulation_family':simulation_family(state), '_kicad_project': imported, '_topology_family':family_for(state), '_budget_context': True, '_final_answer': final_answer,
                                      '_planned_chain':bool(plan.get('selected')),
                                      '_preview_filter':preview,
                                      '_verify_before_display': bool(preview or causal or state.get('answer_prefix')) or native or wants_simulation(state) or (engineering and (not concept or reasoning_question(question)))
                                      or lookup or bool(state.get('lookup_ids') or state.get('designs'))})
        except Exception:
            emit("model_error", metrics={"stage":stage,"latency_ms": round((time.monotonic() - started) * 1000, 2)})
            raise
        if not isinstance(message, dict):
            raise ValueError("模型答复必须是消息对象。")
        message = dict(message)
        metrics = message.pop("_metrics", {})
        metrics['stage'] = stage
        message = {"role": "assistant", **message}
        if message["role"] != "assistant":
            raise ValueError("模型答复的角色必须为 assistant。")
        calls = message.get("tool_calls") or []
        if calls and final_answer:
            emit("model_response", content=None, tool_calls=calls, metrics=metrics)
            return {"messages": [*state["messages"], {"role":"system", "content":"答复轮返回了工具请求，未执行。"}],
                    "model_calls": state["model_calls"] + 1, "usage": [*state.get("usage", []), metrics]}
        if not isinstance(calls, list):
            raise ValueError("模型返回的 tool_calls 必须是列表。")
        if native and calls and (len(calls)!=1 or calls[0].get('function',{}).get('name')!='build_topology_project'):
            raise ValueError('专业版每轮只允许一个规划工具调用')
        ids = set()
        for call in calls:
            if not isinstance(call, dict) or not isinstance(call.get("id"), str) or not call["id"]:
                raise ValueError("模型返回的工具调用缺少有效 ID。")
            if call["id"] in ids:
                raise ValueError("模型返回了重复的工具调用 ID。")
            ids.add(call["id"])
        if not calls and (not isinstance(message.get("content"), str) or not message["content"].strip()):
            raise ValueError("模型没有返回文字答复。")
        emit("model_response", content=message.get("content"), tool_calls=calls, metrics=metrics)
        usage = [*state.get('usage', []), metrics]
        count = state['model_calls'] + 1
        if (causal and not calls and count < maximum and not CITATION.search(message['content'])
                and not offers_candidate(message['content'], question)):
            prefix = preview.shown if preview else ''
            if prefix:
                emit('verified_preview', text=prefix)
            emit('model_started', purpose='causal_check', final_answer=True)
            count += 1
            reported = False
            try:
                reply = chat(causal_messages(question, frame, message['content'], prefix),
                             {**knowledge.config, '_claim_support':True, '_final_answer':True,
                              '_short_verification':True, '_verify_before_display':True, '_budget_context':True})
                check = {**reply.get('_metrics', {}), 'stage':'causal_check'}
                usage.append(check)
                emit('model_response', purpose='causal_check', metrics=check, tool_calls=[])
                reported = True
                message['content'] = causal_answer(reply, question, frame, message['content'], prefix)
                emit('causal_check', applied=True)
            except (TypeError, ValueError, KeyError, RuntimeError, OSError) as exc:
                if getattr(exc, 'agent_control', False):
                    raise
                if not reported:
                    emit('model_error', purpose='causal_check', metrics={'stage':'causal_check'})
                emit('causal_check', applied=False, error_type=type(exc).__name__)
        history = state['messages']
        if state.get('answer_prefix') and not calls:
            prefix = state['answer_prefix']
            # The partial reply and its one-shot supplement prompt are not additional turns.
            if history[-1]['role'] == 'system' and history[-2].get('content') == prefix:
                history = history[:-2]
            if not message['content'].startswith(prefix):
                message['content'] = prefix + '\n\n' + message['content'].strip()
        return {"messages": [*history, message], "model_calls": count, "usage": usage}

    def pending_calls(state):
        messages = state['messages']
        for index in range(len(messages) - 1, -1, -1):
            if messages[index].get('role') == 'assistant':
                done = {m.get('tool_call_id') for m in messages[index + 1:] if m.get('role') == 'tool'}
                return [call for call in messages[index].get('tool_calls', []) if call['id'] not in done]
        return []

    def tools(state):
        messages = list(state["messages"])
        evidence = dict(state["evidence"])
        designs = list(state.get('designs',[]))
        attempts = dict(state.get('failed_tool_attempts', {}))
        reviews = list(state.get('reviews', []))
        review_required = state.get('review_required', False)
        condition_errors = dict(state.get('condition_errors', {}))
        imported_project = state.get('imported_project', '')
        # Commit each tool result separately, so pausing between calls does not replay completed tools.
        for call in pending_calls(state)[:1]:
            started = time.monotonic()
            arguments = None
            name = None
            signature = None
            ran_design = False
            try:
                function = call["function"]
                name = function["name"]
                arguments = json.loads(function["arguments"])
                signature = name + ':' + json.dumps(arguments, sort_keys=True, ensure_ascii=False)
                if attempts.get(signature, 0) >= 2:
                    raise ValueError('相同工具与参数已失败两次；请读取失败原因、调整参数或报告缺口，不再重复执行。')
                emit('tool_started',name=name)
                if name == 'read_url' and LOCAL_ONLY.search(state['question']):
                    raise ValueError('用户指定仅查本地资料，请改用 search_knowledge。')
                plan = state.get('chain_plan',{})
                if plan and name in {'simulate_topology','build_topology_project'}:
                    arguments = resolve_arguments(plan, arguments)
                if name in {'simulate_topology','build_topology_project'} and wants_simulation(state):
                    problem = simulation_gap(knowledge.config.get('_task_request') or state['question'],
                                             family_for(state) or simulation_family(state))
                    if problem:
                        raise ValueError(problem)
                if name.startswith('build_') or name in KICAD_PROJECT_NAMES:
                    reads.results.clear()
                if name in {'build_tmp117_schematic','build_tmp117_pcb'}:
                    if not can_design(state):
                        raise ValueError('本轮未指定受支持的器件设计目标，请按原需求选型或说明生成能力缺口。')
                    if review_required and missing_review(state['question'], reviews):
                        raise ValueError('请先完成有来源的争议核查，再按用户要求修改设计。')
                    memory = state.get('condition_memory', {})
                    if memory.get('ambiguous'):
                        raise ConditionMismatch('请先确认要生成的设计名称。')
                    if memory.get('conditional') and memory.get('explicit'):
                        raise ConditionMismatch('本轮条件尚属假设或询问，请明确要求后再生成。')
                    condition_versions = {item['field']: item['version'] for item in memory.get('active', [])}
                    if memory.get('design') and state.get('session_id'):
                        latest = Conditions(knowledge).entries(state['session_id'])
                        current = {item['field']: item['version'] for item in latest
                                   if item['design'] == memory['design'] and not item['forgotten']}
                        if current != condition_versions:
                            raise ConditionMismatch('设计条件在本轮执行期间已更新，请新发消息后生成。')
                    if set(arguments) & set(memory.get('forgotten_fields', [])):
                        raise ConditionMismatch('工具参数包含已失效的设计条件，请使用本轮明确提供的条件。')
                    from ..tools.registry import DESIGN_TOOLS
                    supported = next(tool['function']['parameters']['properties'] for tool in DESIGN_TOOLS
                                     if tool['function']['name'] == name)
                    arguments = dict(arguments)
                    for item in memory.get('active', []):
                        field = item['field']
                        if field not in supported:
                            continue
                        if field in arguments and (arguments[field] != item['value'] or
                                                   isinstance(arguments[field], bool) != isinstance(item['value'], bool)):
                            raise ConditionMismatch(f'{field} 与已确认设计条件冲突，应为 {item["value"]} {item["unit"]}。')
                        arguments[field] = item['value']
                    ran_design = True
                    result=execute_tool(knowledge,name,arguments,context={'session_id':state.get('session_id'), 'emit':emit})
                    if condition_versions:
                        result = {**result, 'condition_snapshot': {'design': memory['design'], 'versions': condition_versions}}
                    if result.get('design_id'):designs.append(result)
                    evidence.update({item['id']:item for item in result.get('evidence',[])})
                elif name == 'simulate_topology':
                    family = simulation_family(state)
                    if not family or not isinstance(arguments, dict) or arguments.get('family') != family:
                        raise ValueError('本轮未请求此电路的独立仿真。')
                    if not plan:
                        check_topology_inputs(knowledge.config.get('_task_request') or state['question'], arguments)
                    result = execute_tool(knowledge, name, arguments)
                    if plan and result.get('simulation',{}).get('passed'):
                        verify_transfer(plan['goal'], result['simulation']['measured'], measured=True)
                elif name == 'build_topology_project':
                    if not isinstance(arguments,dict) or not family_for(state) or arguments.get('family') != family_for(state):
                        raise ValueError('生成器与用户要求的器件或拓扑不匹配，不能改用另一种电路。')
                    if review_required and missing_review(state['question'], reviews):
                        raise ValueError('请先核查有争议的设计条件。')
                    request=board_request(state)
                    if not plan:
                        check_topology_inputs(request, arguments, state.get('admitted'))
                    ran_design=True
                    result = execute_tool(knowledge, name, arguments, context={
                        'session_id': state.get('session_id'), 'simulation': wants_simulation(state), 'chain_plan':plan, 'emit':emit,
                        'admitted':state.get('admitted'), 'request':request, 'peer':external_conditions(request,state.get('turns',[]),arguments['family'])})
                    designs.append(result)
                    audit = result.get('electrical')
                    if audit:
                        emit('claim_support',stage='electrical',passed=audit['status']=='within_limits',
                             findings=[c['name'] for c in audit['checks'] if not c['passed']]+audit['missing'],
                             retained=audit['checks'])
                    evidence.update({item['id']:item for item in result['evidence']})
                elif name in KICAD_PROJECT_NAMES:
                    if not project_turn(state) or can_design(state) or family_for(state):
                        raise ValueError('本轮需要先明确要操作的 KiCad 工程。')
                    if name == 'edit_kicad_project':
                        if not isinstance(arguments,dict) or not isinstance(arguments.get('operations'),list):
                            raise ValueError('请提供工程名称、当前修订和操作列表。')
                        check_revision_inputs(knowledge.config.get('_task_request') or state['question'], arguments)
                    action_id = f'{state.get("session_id")}:{state.get("turn_id")}:{call["id"]}'
                    result = execute_tool(knowledge, name, arguments, context={'session_id': state.get('session_id'),
                                                                             'action_id': action_id})
                    imported_project = arguments['name']
                    if result.get('design_id') and all(item['design_id'] != result['design_id'] for item in designs):
                        designs.append(result)
                elif name == 'review_circuit_claim':
                    history_designs = [d for t in state.get('turns', []) for d in t.get('designs', [])]
                    result = execute_tool(knowledge, name, arguments,
                                          context={'evidence': evidence, 'designs': history_designs + designs,
                                                   'question': state['question'], 'condition_memory': state.get('condition_memory')})
                    if result.get('calculation'):
                        check_continuation(result['calculation'], state['question'], state.get('turns', []))
                    reviews.append(result)
                    if result.get('calculation'):
                        condition_errors.pop('review_circuit_claim', None)
                else:
                    result = reads.run(execute_tool, knowledge, name, arguments, emit)
                if name == "search_knowledge":
                    evidence.update({item["id"]: item for item in result})
                elif name == "read_url":
                    evidence.update({item["id"]: item for item in result["evidence"]})
                elif name == "read_evidence":
                    evidence[result["id"]] = result
            except (ValueError, TypeError, KeyError, OSError) as exc:
                result = {"error": str(exc)}
                if isinstance(exc, InputMismatch):
                    condition_errors[name] = str(exc)
                    review_required = True
                    result['code'] = 'calculation_input_mismatch'
                if isinstance(exc, ConditionMismatch):
                    result['code'] = 'condition_mismatch'
                    condition_errors[name] = str(exc)
            if ran_design and not tool_failed(result):
                condition_errors.pop(name, None)
            if signature and tool_failed(result):
                if ran_design and re.search(
                        r'上升时间|灌电流|温度范围|不一致|冲突', str(result.get('error', ''))):
                    review_required = True
                attempts[signature] = attempts.get(signature, 0) + 1
            emit("tool_result", name=name, arguments=arguments, result=result,
                 latency_ms=round((time.monotonic() - started) * 1000, 2))
            messages.append({"role": "tool", "tool_call_id": call["id"],
                             "content": json.dumps(result, ensure_ascii=False)})
        ids = list(state.get('lookup_ids', []))
        if name in {'build_topology_project','build_tmp117_schematic','build_tmp117_pcb'} and not tool_failed(result):
            ids = list(dict.fromkeys([*ids, *(h['id'] for h in result.get('evidence',[]) if 'id' in h)]))
        if name in {'search_knowledge','read_evidence','read_url'} and not tool_failed(result):
            hits = result if name=='search_knowledge' else [result] if name=='read_evidence' else result.get('evidence', [])
            ids = list(dict.fromkeys([*ids, *(h['id'] for h in hits if 'id' in h)]))
        return {"messages": messages, "evidence": evidence, 'lookup_ids': ids, "designs": designs, 'failed_tool_attempts': attempts,
                'reviews': reviews, 'review_required': review_required, 'condition_errors': condition_errors,
                'imported_project': imported_project,
                'simulation': (result.get('simulation') or {'error':result.get('error','未取得仿真数据。')})
                if name in {'simulate_topology','build_topology_project'} and wants_simulation(state)
                else state.get('simulation', {})}

    def finish(state):
        last = state["messages"][-1]
        errors = []
        answer = verified_answer(state, last['content'], emit, knowledge, errors=errors)
        if state.get('reasoning_frame') and state.get('reviews'):
            emit('engineering_coverage', **ledger(state['reasoning_frame'], answer, calculations=state['reviews']))
        if answer == last['content'] and not any(d.get('fact_sources') for d in state.get('designs', [])):
            answer = bind_pin_networks(answer, state.get('designs', []))
        update = {'delivery_error':errors[0]} if errors else {}
        if answer != last['content']:
            if not errors and any(d.get('pin_networks') for d in state.get('designs', [])):
                emit('pin_networks_applied')
            update['messages'] = [*state['messages'][:-1],{**last,'content':answer}]
        turn = {"question": state["question"], "answer": answer,
                "delivery_error": update.get('delivery_error', state.get('delivery_error', '')),
                "message_index": len(state["messages"]) - 1,
                "evidence": list(state["evidence"].values()),
                "usage": state.get("usage", []),
                "designs": state.get('designs',[]),
                "circuit_reviews": state.get('reviews', []),
                "completed_at": datetime.now(timezone.utc).isoformat()}
        if (state.get('pro_request') and not turn['designs'] and not turn['delivery_error']
                and not state.get('failed_tool_attempts')):
            turn['pending_pro']=state['pro_request']
        if state.get('chain_plan'):
            turn['chain_plan'] = state['chain_plan']
        if state.get('input_scope'):
            turn['input_scope'] = state['input_scope']
        if state.get('worksheet_rows'):
            turn['worksheet_rows'] = state['worksheet_rows']
        return {**update, "answer": answer, "status": "completed", "turns": [*state.get("turns", []), turn]}

    def validate(state):
        if state.get('worksheet_rows'):
            return {'status':'validated'}
        # Preserve a deterministic failure or task hand-off. It has no factual
        # answer to adjudicate, and delivery_error still blocks acceptance.
        if state.get('delivery_error'):
            return {'status':'validated'}
        if any(d.get('electrical') and d['electrical']['status']!='within_limits'
               for d in state.get('designs',[])):
            return {'status':'validated','delivery_error':'电气接口未通过核验'}
        draft = state['messages'][-1]['content']
        question = state['question']
        plan = state.get('chain_plan',{})
        if ((plan or family_for(state)) and not any(d.get('status')=='verified' for d in state.get('designs',[]))
                and re.search(r'(?:已经|已|成功)(?:完成|生成|导出|创建).{0,18}(?:PCB|工程|原理图|电路板)|'
                              r'(?:ERC|DRC|PCB|工程|电路板|原理图).{0,10}(?:已生成|已完成|已通过|通过检查)',draft,re.I)):
            reason = plan.get('error') or '本轮没有通过核验的工程，不能确认已生成。'
            return {'messages':[*state['messages'][:-1],{'role':'assistant','content':reason}],
                    'status':'validated','delivery_error':reason}
        receipt = state.get('simulation', {})
        if wants_simulation(state) and not receipt.get('passed') and (
                receipt or re.search(r'仿真.{0,20}(?:完成|结果|通过|得到|显示|成功|测得)|已.{0,8}(?:仿真|运行.{0,3}ngspice)', draft, re.I)):
            reason = receipt.get('error') or '本轮没有通过核验的 ngspice 回执，不能确认仿真结果。'
            return {'messages':[*state['messages'][:-1],{'role':'assistant','content':reason}],
                    'status':'validated', 'delivery_error':reason}
        # A successful project has its own typed sources. Never validate a freehand
        # transcription in place of the signed-off tool receipts rendered in finish.
        if (not state.get('condition_errors') and not state.get('review_required')
                and any(d.get('fact_sources') and d.get('status')=='verified' for d in state.get('designs',[]))):
            return {'status':'validated'}
        # A planning question or blocker before any tool run is not a datasheet answer.
        if state.get('pro_request') and not state.get('designs') and not state.get('failed_tool_attempts'):
            if re.search(r'请(?:补充|提供|确认|指定|告知)|还需|缺少|无法|尚未|暂不能', draft) and not (
                    CITATION.search(draft) or offers_candidate(draft, question)):
                return {'status':'validated'}
        hits = {k:state['evidence'][k] for k in state.get('lookup_ids', []) if k in state['evidence']}
        previous = (state.get('turns') or [{}])[-1]
        continued_manual = bool(
            FOLLOWUP.search(question)
            and not requested_cad(question)
            and any(item.get('page') for item in previous.get('evidence', []))
        )
        if continued_manual:
            cited = set(CITATION.findall(previous.get('answer', '')))
            prior_tables = [hit['id'] for hit in previous['evidence'] if (hit.get('spec') or (hit.get('page') and topic_for(state['question']))) and hit['id'] in cited]
            legacy = (key for key in CITATION.findall(draft) if key in cited)
            references = ' '.join(f'[{key}]' for key in dict.fromkeys([*prior_tables[:8], *legacy]))
            hits, missing = reconcile_citations(knowledge, references, hits)
            if references:
                emit('citation_validation', missing=missing, reused=len(hits) - len(state.get('lookup_ids', [])))
        device_answer = models(question) or models(CITATION.sub('', draft))
        strict = bool(LOOKUP.search(question) or state.get('support_required')
                      or continued_manual and hits
                      or (hits or CITATION.search(draft)) and device_answer
                      or hits and not state.get('pro_request') and (
                          needs_candidate_search(state) or qualitative(question) or wants_excerpt(question)
                          or copied_passage(draft, {k:source_lines(h.get('text','')) for k,h in hits.items()})))
        reviews = state.get('reviews', [])
        requested = asks_for_candidate(question)
        offered = offers_candidate(draft, question) and (
            needs_engineering_context(state) or ELECTRICAL_AMOUNT.search(draft))
        gap = ''
        unchecked_proposal = False
        checked = recommendation_text(reviews)
        if (strict and state.get('turns') and hits and not reviews and not requested and not state.get('review_required')
                and re.search(r'能否|是否|能据此|能直接|必然', question)):
            # The claim verifier admits only source-backed conclusions; proposed values remain receipt-gated.
            offered = False
        if checked:
            draft = checked
            if state.get('review_required'):
                gap = missing_review(question, reviews)
        elif (not requested and any(r.get('calculation') for r in reviews)
              and not (LOOKUP.search(question) or models(question))):
            # The typed calculation is delivered instead of unsolicited alternatives.
            unchecked_proposal = offered
        elif offered or requested and not re.search(r'请(?:提供|确认|补充|告知)|需要.{0,10}(?:提供|确认|补充)', draft):
            remaining = knowledge.config.get('max_model_calls',6) - state['model_calls']
            if strict and hits and (not requested or state.get('delivery_repairs') or remaining <= 2):
                unchecked_proposal = True
            else:
                gap = '新参数缺少回执。用原始 inputs 与 candidate_inputs 复算；没有适用公式时撤回数值建议。'
        # An uncited draft may still contain useful facts. It can only be delivered as
        # individually checked claims with fresh citations, never as the original text.
        if strict and (checked or not hits):
            gap = citation_gap(draft, hits) or gap
        if gap:
            emit('delivery_check', reason=gap)
            if state.get('delivery_repairs',0)<2 and state['model_calls']<knowledge.config.get('max_model_calls',6):
                return {'messages':[*state['messages'][:-1],{'role':'system','content':gap}],
                        'delivery_repairs':state.get('delivery_repairs',0)+1, 'support_required':strict,
                        'status':'needs_revision'}
            answer = ('本轮尚未核实引用的资料，暂时无法给出有出处的结论。'
                      if strict and citation_gap(draft, hits)
                      else '候选参数或适用限值尚未核实，暂时无法推荐新的取值。')
            return {'messages':[*state['messages'][:-1],{'role':'assistant','content':answer}], 'status':'validated',
                    'delivery_error':answer}
        imported = next((item for item in reversed(state.get('designs', [])) if item.get('kind') == 'kicad_revision'), None)
        if imported and imported['status'] == 'failed':
            action = '修改未通过，本次修订供排查。' if imported['parent_revision'] else '工程已导入，基线检查未通过。'
            answer = action + imported['error'] + '检查结果见工程卡片。'
            return {'messages': [*state['messages'][:-1], {'role': 'assistant', 'content': answer}], 'status': 'validated'}
        current = max((i for i, m in enumerate(state['messages']) if m.get('role') == 'user'), default=-1)
        condition_error = next(iter(state.get('condition_errors', {}).values()), None)
        if condition_error:
            calculation_error = 'review_circuit_claim' in state.get('condition_errors', {})
            if not state.get('condition_retried') and state['model_calls'] < knowledge.config.get('max_model_calls', 6):
                return {'messages': [*state['messages'][:-1], {'role': 'system', 'content':
                        ('请按本轮数值和单位修正核算。' + condition_error if calculation_error else
                         '原理图或 PCB 工具尚未执行。请按已确认条件修正调用，或说明需要用户确认的条件。')}],
                        'condition_retried': True, 'status': 'needs_revision'}
            answer = ('计算尚未核实。' if calculation_error else '生成未完成。') + condition_error
            return {'messages': [*state['messages'][:-1], {'role': 'assistant', 'content': answer}], 'status': 'validated'}
        if knowledge.config.get('provider')=='local':
            latest=next((m for m in reversed(state['messages'][current+1:-1]) if m.get('role')=='tool'),None)
            failed=latest and tool_failed(json.loads(latest['content']))
            if failed:
                if not state.get('local_tool_retried') and state['model_calls']<knowledge.config.get('max_model_calls',6):
                    return {'messages':[*state['messages'][:-1],{'role':'system','content':
                        '上次工具返回错误，尚未取得已核验证据。请按错误说明修正工具参数并重新调用；read_evidence仅传chunk_id，不传limit。无法完成就明确说明未核实，不得编造结论。'}],
                        'local_tool_retried':True,'status':'needs_revision'}
                return {'messages':[*state['messages'][:-1],{'role':'assistant','content':'本轮工具调用未完成，相关结论尚未核实。请调整检索条件或工具参数后重试。'}],
                        'status':'validated'}
        gap = missing_review(state['question'], state.get('reviews', [])) if state.get('review_required') else ''
        if gap:
            if not state.get('review_retried') and state['model_calls'] < knowledge.config.get('max_model_calls', 6):
                return {'messages': [*state['messages'][:-1], {'role': 'system', 'content':
                        '本轮核查缺少' + gap + '。检索原文，调用 review_circuit_claim 并说明适用条件。'}],
                        'review_retried': True, 'status': 'needs_revision'}
            answer = '这项冲突尚未核实。仍缺少' + gap + '，目前无法据此修改设计。'
            return {'messages': [*state['messages'][:-1], {'role': 'assistant', 'content': answer}], 'status': 'validated'}
        if checked:
            return {'messages':[*state['messages'][:-1],{'role':'assistant','content':checked}], 'status':'validated'}
        if any(r.get('calculation') for r in reviews) and not (LOOKUP.search(question) or models(question)):
            if hits and re.search(r'另外|还要|同时说明|再解释|并解释|再说明|以及为什么', question):
                return {'status':'needs_support', 'unchecked_proposal':unchecked_proposal,
                        'evidence':{**state['evidence'], **hits}, 'lookup_ids':list(hits)}
            return {'status':'validated'}
        if strict and hits:
            return {'status':'needs_support', 'unchecked_proposal':unchecked_proposal,
                    'evidence':{**state['evidence'], **hits}, 'lookup_ids':list(hits)}
        frame = state.get('reasoning_frame', {})
        if (not strict and not hits and (frame or needs_engineering_context(state) and reasoning_question(question))
                and not (reviews or state.get('designs') or state.get('simulation') or requested_cad(question))):
            try:
                if reasoning_question(question):
                    check_direct(draft, {'question':question, 'previous_question':previous.get('question','')})
                validate_strength(draft, frame)
            except ValueError as exc:
                reason = str(exc)
                emit('delivery_check', reason=reason)
                if state.get('answer_prefix'):
                    return {'messages':[*state['messages'][:-1],{'role':'assistant','content':
                            state['answer_prefix'] + '\n\n补充判断尚未核实。' + reason}],
                            'status':'validated','delivery_error':reason}
                if not state.get('delivery_repairs') and state['model_calls'] < knowledge.config.get('max_model_calls',6):
                    return {'messages':[*state['messages'][:-1],{'role':'system','content':reason +
                            '请核实依据或收窄结论，保留能确定的部分，并明确还需要验证什么。'}],
                            'delivery_repairs':1,'status':'needs_revision'}
                return {'messages':[*state['messages'][:-1],{'role':'assistant','content':
                        '现有条件还不足以确认这个判断。'+reason}], 'status':'validated','delivery_error':reason}
            if frame and not CITATION.search(draft):
                summary = ledger(frame, draft)
                emit('engineering_coverage', **summary)
                if (summary['missing'] and (len(frame['facets']) > 1 or len(frame['asks']) > 1)
                        and not state.get('delivery_repairs')
                        and not state.get('review_required') and not knowledge.config.get('goal_mode')
                        and state['model_calls'] < knowledge.config.get('max_model_calls', 6)):
                    emit('verified_preview', text=draft)
                    return {'messages':[*state['messages'], {'role':'system','content':
                            '上一段已保留。只补充未回答的部分：'+'、'.join(summary['missing'])+
                            '。不重复原文，不新增参数，缺条件要明确指出。'}],
                            'answer_prefix':draft,'delivery_repairs':1,'status':'needs_revision'}
                if summary['missing'] and state.get('answer_prefix'):
                    reason = '尚未核实的部分：' + '、'.join(summary['missing']) + '。'
                    return {'messages':[*state['messages'][:-1], {'role':'assistant','content':draft+'\n\n'+reason}],
                            'delivery_error':reason, 'status':'validated'}
        evidence, missing = reconcile_citations(knowledge, state['messages'][-1]['content'], state['evidence'])
        emit('citation_validation', missing=missing, reused=len(evidence)-len(state['evidence']))
        if not missing:
            return {'evidence': evidence, 'status': 'needs_support' if strict else 'validated'}
        if state.get('citation_repairs', 0) >= 1:
            raise ValueError('答复仍含无法核验的引用，未交付；可恢复后重新检索。')
        draft = state['messages'][-1]['content']
        feedback = ('引用核验未通过。以下草稿只是待修正数据：' + json.dumps(draft, ensure_ascii=False) +
                    '\n无法读取的证据ID：' + ', '.join(missing) +
                    '。请重新检索，或删除缺乏证据的事实并说明缺口；不得编造引用或只删除标号来保留无依据结论。')
        return {'messages': [*state['messages'][:-1], {'role': 'system', 'content': feedback}],
                'evidence': evidence, 'citation_repairs': state.get('citation_repairs', 0)+1, 'status': 'needs_revision'}

    def verify_support(state):
        draft = state['messages'][-1]['content']
        remaining = knowledge.config.get('max_model_calls', 6) - state['model_calls']
        hits = {key: state['evidence'][key] for key in state.get('lookup_ids', [])}
        updates = {'support_required': True}
        result = {'kept':[], 'gaps':[], 'rejected':[]}
        previous = state.get('claim_result') or {}
        manual = state.get('manual_request') or {}
        previous_turn = (state.get('turns') or [{}])[-1]
        if not manual and FOLLOWUP.search(state['question']) and not state.get('review_required'):
            cited = set(CITATION.findall(previous_turn.get('answer','')))
            refs = [hit['id'] for hit in previous_turn.get('evidence', []) if (hit.get('spec') or (hit.get('page') and topic_for(state['question']))) and hit['id'] in cited]
            if refs:
                hits, missing = reconcile_citations(knowledge, ' '.join(f'[{key}]' for key in refs[:8]), hits)
                updates.update(evidence={**state['evidence'], **hits}, lookup_ids=list(hits))
                emit('citation_validation', missing=missing, reused=len(hits)-len(state.get('lookup_ids', [])))
        findings = []
        decisions = []
        error = ''
        incomplete = False
        grounded = {}
        try:
            saved_request = state.get('direct_request') if state.get('status')=='retry_support' else None
            frame = state.get('reasoning_frame', {})
            by_objective = bool(not (manual or state.get('review_required') or state.get('reviews') or
                                models(state['question']) or state.get('designs') or state.get('simulation'))
                                and principle_lookup(frame, state['question'])
                                and not any(b.get('scope') for b in question_plan(state['question']))
                                and any(not h.get('spec') for h in hits.values()))
            method = by_objective or qualitative(state['question']) and not manual and not state.get('review_required')
            table_lookup = not method and not state.get('unchecked_proposal') and not state.get('reviews') and not state.get('review_required')
            if table_lookup and not (manual or saved_request or state.get('designs') or knowledge.config.get('goal_mode')):
                verified = check_application(knowledge,state['question'],previous_turn.get('question',''),hits,emit)
                updates.update(evidence={**state['evidence'], **hits},lookup_ids=list(hits))
                if verified:
                    emit('claim_support',stage='application',passed=not verified['gaps'],findings=verified['gaps'],
                         checks=[],retained=verified['kept'],draft=draft)
                    if verified['gaps']:
                        return {**updates,'claim_result':verified,'status':'find_manual'}
                    return {**updates,'messages':[*state['messages'][:-1],{'role':'assistant',
                            'content':deliver_claims(**verified)}],'status':'validated'}
            request = manual or saved_request or support_request(state['question'], draft, hits, state.get('reviews', []),
                                                                 include_tables=table_lookup)
            if not manual and not saved_request:
                if method:
                    qualitative_sources(request['sources'], hits)
                request['source_info'] = {key:{field:hits[key][field] for field in SOURCE_FIELDS if field in hits[key]}
                                          for key in request['sources']}
                if state.get('turns'):
                    prior = state['turns'][-1]
                    request['previous_question'] = prior['question']
                    request['user_conditions'] = [turn['question'] for turn in state['turns'][-4:-1]]
                    if FOLLOWUP.search(state['question']):
                        request['previous_specs'] = [key for key in dict.fromkeys(CITATION.findall(prior['answer']))
                                                     if request['source_info'].get(key, {}).get('spec')]
            questions = evidence_questions(state['question'])
            long_lookup = (state.get('lookup_ids') and not state.get('reviews') and
                           not state.get('unchecked_proposal') and not state.get('review_required') and
                           (len(questions)>1 or (state.get('turns') and re.search(r'能否|是否|能据此|能直接|必然', state['question']))
                            or any(h.get('page') for h in hits.values())))
            if method:
                if by_objective and not saved_request:
                    review_targets(request, frame)
                request['qualitative'] = True
                request['derived'] = ideal_range(state['question'])
                for block in request['blocks']:
                    # These rows are rewritten with their own checked quotes, not the draft's citations.
                    block['ids'] = list(request['sources'])
            elif not manual and not saved_request and (state.get('status') == 'direct_check' or long_lookup):
                request['questions'] = questions
                # Keep conditions in the full question; every requested conclusion has its own receipt.
                request['blocks'] = evidence_blocks(state['question'], request['sources'])
                bind_parallel_devices(request)
            if table_lookup:
                grounded = grounded_table_checks(request)
            if not manual and grounded and len(grounded) == len(request['blocks']):
                result = assess_claims('{"checks":[]}', request)
                if not (result['gaps'] or result['rejected']):
                    emit('datasheet_coverage', resolved=sorted(grounded), total=len(request['blocks']))
                    return {**updates, 'messages':[*state['messages'][:-1], {'role':'assistant',
                             'content':deliver_claims(**result)}], 'status':'validated'}
            if remaining <= 0:
                raise ValueError('本轮调用预算已耗尽。')
            unchecked = bool(state.get('unchecked_proposal') and not manual)
            if unchecked:
                request['withhold_proposal'] = True
            if not wants_excerpt(state['question']) and (method or INFERENCE.search(state['question'])):
                request['reasoning_check'] = True
            messages = review_messages(request, compact=state.get('support_retried', False) or state.get('status')=='direct_check')
            preview = None
            if not (state.get('designs') or state.get('reviews') or state.get('simulation')):
                preview = CheckedPreview(request, previous.get('kept', ()) if manual or request.get('pending') else ())
            emit('model_started', purpose='claim_support', final_answer=False)
            remaining -= 1
            updates['model_calls'] = state['model_calls'] + 1
            started = time.monotonic()
            try:
                reply = chat(messages, {**knowledge.config, '_claim_support':True, '_final_answer':True,
                                        '_preview_filter':preview,
                                        '_verify_before_display':True, '_budget_context':True,
                                        '_short_verification':bool(qualitative(state['question']) or state.get('support_retried')),
                                        '_multi_check':bool(request.get('questions') and len(request['blocks'])>1),
                                        'reasoning_effort':'low'})
            except (ValueError, OSError, RuntimeError) as exc:
                if getattr(exc, 'agent_control', False):
                    raise
                emit('model_error', purpose='claim_support', metrics={'stage':'manual_check' if manual else 'claim_check','latency_ms':round((time.monotonic()-started)*1000)})
                raise ValueError('原文审查服务未完成。') from exc
            metrics = {**reply.get('_metrics', {}), 'stage':'manual_check' if manual else 'claim_check'}
            updates['usage'] = [*state.get('usage', []), metrics]
            emit('model_response', purpose='claim_support', metrics=metrics, tool_calls=[])
            incomplete = metrics.get('finish_reason') == 'length'
            if incomplete:
                if not preview:
                    raise ValueError('审查响应被截断。')
                reply = {**reply, 'content':preview.recover()}
                emit('partial_review', complete_rows=len(preview.rows))
                incomplete = False
            if reply.get('tool_calls'):
                raise ValueError('原文审查返回了工具请求。')
            result = assess_claims(reply.get('content'), request, require_answer=True)
            if request.get('pending'):
                for field in ('kept', 'gaps'):
                    result[field] = previous.get(field, []) + result[field]
            if (method and result['kept'] and needs_candidate_search(state)
                    and not (models(state['question']) or LOOKUP.search(state['question']))):
                # A method question does not require a final part or an unprovided board measurement.
                result['gaps'] = [gap for gap in result['gaps'] if gap['need'] != 'circuit'
                                  and not (gap['need']=='evidence' and gap['target']==gap['missing'])]
            if unchecked and asks_for_candidate(state['question']):
                result['gaps'].append({'block':0,'need':'evidence','target':'新的设计取值',
                                       'missing':'按原条件对候选值的计算回执','query':'','part':''})
            if not result['kept'] and result['rejected'] and remaining and not state.get('support_retried'):
                incomplete = True
                if request.get('reasoning_check'):
                    request['repair_reasons'] = list(dict.fromkeys(
                        r['reason'] for r in result['rejected'] if r.get('reason')))[:4]
                raise ValueError('尚缺核验后的回答，重新整理。')
            findings = [*result['gaps'], *result['rejected'],
                        *(c for c in result['kept'] if c['verdict'] in ('contradicted','conditional') and not manual)]
            if manual:
                resolved_blocks = {c['block'] for c in result['kept']}
                findings.extend(previous['gaps'][b['gap_index']] for b in manual['blocks'] if b['block'] not in resolved_blocks)
            decisions = json.loads(reply['content'])['checks']
        except (TypeError, KeyError, ValueError) as exc:
            if isinstance(exc, json.JSONDecodeError):
                incomplete = True
            if getattr(exc, 'agent_control', False):
                raise
            error = str(exc)[:240] or '审查回执格式无效。'
            if grounded and (not remaining or state.get('support_retried') or manual):
                result = assess_claims('{"checks":[]}', request)
                findings = result['gaps']
                error = ''
                incomplete = False
        if not manual and state.get('direct_request', {}).get('pending') and error and previous.get('kept'):
            # A failed supplement must not displace a verified answer.
            result = previous
            emit('coverage_error', reason=error)
            error = ''
        emit('claim_support', draft=draft, findings=findings, checks=decisions, stage='manual' if manual else 'draft',
             retained=[] if error else result['kept'],
             error=error, passed=not error and not findings)
        def finish_claims(result):
            answer = deliver_claims(result['kept'], result['gaps'], result['rejected'])
            if state.get('reviews') and result['kept']:
                updates['checked_explanation'] = deliver_claims(result['kept'], [])
            if qualitative(state['question']) and (prefix := ideal_range(state['question'])):
                answer = prefix + '\n\n' + answer
            return {**updates, 'messages':[*state['messages'][:-1], {'role':'assistant','content':answer}],
                    'status':'validated'}

        if not error and request.get('objectives'):
            pending = unaddressed(request, result)
            checked = deliver_claims(result['kept'], []) if result['kept'] else ''
            emit('engineering_coverage', pending=[b['block'] for b in pending],
                 **ledger(frame, checked, claims=result['kept']))
            if pending and remaining and not state.get('support_retried'):
                if checked:
                    emit('verified_preview', text=checked)
                return {**updates, 'support_retried':True, 'status':'retry_support', 'claim_result':result,
                        'direct_request':{**request, 'pending':[b['block'] for b in pending]}}
            if pending:
                for block in pending:
                    result['gaps'].append({'block':block['block'], 'target':block['text'],
                                           'missing':'可核实的直接依据', 'need':'evidence'})
                return finish_claims(result)
        if incomplete and remaining and not state.get('support_retried'):
            return {**updates, 'support_retried':True, 'status':'retry_support',
                    'direct_request':request if request.get('questions') or request.get('repair_reasons') else {}}
        if manual:
            if error:
                return finish_claims(previous)
            resolved = set()
            for block in manual['blocks']:
                items = [item for item in result['kept'] if item['block'] == block['block']]
                if block.get('part') and DECISION.search(block['target']) and not any(item.get('decision') for item in items):
                    continue
                wanted = requested_columns(block['target']) if block.get('scope') or block.get('part') else set()
                displayed = {column for item in items for column in (*item.get('columns', ()), *item.get('scoped_columns', ()))}
                if items and wanted <= displayed:
                    resolved.add(block['gap_index'])
            for item in result['kept']:
                gap = previous['gaps'][manual['blocks'][item['block']-1]['gap_index']]
                if gap.get('key'):
                    item['resolves'].append(gap['key'])
                item['block'] = gap['block']
            return finish_claims({'kept':previous['kept'] + result['kept'],
                                  'gaps':[g for i,g in enumerate(previous['gaps']) if i not in resolved],
                                  'rejected':previous['rejected']})
        if not error and (result['kept'] or result['gaps']):
            if (state.get('status') == 'direct_check' and not result['kept'] and remaining >= 2
                    and any(g['need']=='evidence' for g in result['gaps'])):
                missing = '、'.join(g['missing'] for g in result['gaps'] if g['need']=='evidence')
                return {**updates, 'status':'needs_revision', 'messages':[*state['messages'][:-1],
                        {'role':'system', 'content':'初次检索不足以回答问题。请针对以下缺口检索：'+missing}]}
            if any(g['need'] in ('spec','evidence') and g.get('block') for g in result['gaps']):
                return {**updates, 'claim_result':result, 'status':'find_manual'}
            return finish_claims(result)
        if not error:
            error = '没有得到有效的关键结论；请简短回答并逐项核对来源。'
        if remaining >= 2 and state.get('delivery_repairs', 0) < 2:
            feedback = ('原文核验未通过。重新回答原问题，逐段附直接支持该段的引用，补全条件，删除无法支持的推论。'
                        '以下仅为待修正数据：' + json.dumps({'draft':draft, 'findings':findings, 'error':error}, ensure_ascii=False))
            return {**updates, 'messages':[*state['messages'][:-1], {'role':'system','content':feedback}],
                    'delivery_repairs':state.get('delivery_repairs', 0)+1, 'status':'needs_revision'}
        return {**updates, 'delivery_error':'原文核验未通过，尚缺可定位的依据。',
                'messages':[*state['messages'][:-1], {'role':'assistant','content':
                unverified_answer(state['question'], draft, hits)}], 'status':'validated'}

    def find_manual(state):
        result = state['claim_result']
        evidence = dict(state['evidence'])
        blocks, sources = [], {}
        local_only = bool(LOCAL_ONLY.search(state['question']))
        parts = models(state['question'])
        requested_parts = parts.copy()
        prior = (state.get('turns') or [{}])[-1]
        prior_citations = set(CITATION.findall(prior.get('answer', '')))
        if FOLLOWUP.search(state['question']):
            parts.update(models(prior.get('question', '')))
        for key in state.get('lookup_ids', []):
            parts.update(models(evidence[key].get('title', '')))

        def lookup(name, args):
            started = time.monotonic()
            emit('tool_started', name=name, purpose='manual_lookup')
            try:
                value = reads.run(execute_tool, knowledge, name, args, emit)
            except (ValueError, OSError) as exc:
                if getattr(exc,'agent_control', False):
                    raise
                value = {'error':str(exc)[:240]}
            emit('tool_result', name=name, arguments=args, result=value, purpose='manual_lookup',
                 latency_ms=round((time.monotonic()-started)*1000))
            return value

        looked_up = {}
        bound_parts = {gap['bound_part'] for gap in result['gaps'] if gap.get('bound_part')}
        if bound_parts:
            bound_parts.update(requested_parts or models(prior.get('question', '')))
        resolved = {key for item in result['kept'] for key in item.get('resolves', [])}
        for i, gap in enumerate(result['gaps']):
            if gap['need'] not in ('spec','evidence') or not gap.get('block'):
                continue
            if not gap.get('scope') and gap.get('key') in resolved:
                continue
            part = gap['part'].upper().strip()
            named = models(part)
            if part not in parts and len(named & parts) == 1:
                part = next(iter(named & parts))
            if part not in parts and len(requested_parts)==1:
                requested = next(iter(requested_parts))
                target_parts = models(gap['target'])
                # Use the family document for a hyphenated variant, but keep
                # the variant in the query so its values remain distinguished.
                if all(p == requested or p.startswith(requested + '-') for p in (target_parts | named)):
                    part = requested
            if not part and len(parts)==1:
                part = next(iter(parts))
            query = scoped_manual_query(gap['scope']) if gap.get('scope') else gap['query'] or gap['missing']
            if part not in parts and gap['need']=='spec':
                continue
            key = (part, query)
            if key not in looked_up and len(looked_up)<3:
                local = lookup('search_knowledge', {'query':query,'limit':8, **({'part':part} if part in parts else {})})
                hits = [h for h in local if isinstance(h,dict) and (h.get('kind')=='pdf' or h.get('page'))] if isinstance(local,list) else []
                if gap['need']=='evidence' and isinstance(local,list):
                    hits = local[:3]
                if not local_only and gap['need']=='spec':
                    entries = [{'url':url} for url in manual_addresses(state['question'], prior)]
                    if not entries:
                        catalog = lookup('find_cloud_sources', {'query':part, 'limit':2})
                        entries = catalog.get('sources', [])
                    if not entries:
                        entries = lookup('search_manufacturer', {'query':part, 'part':part}).get('sources', [])
                    for entry in entries[:1]:
                        reply = lookup('read_url', {'url':entry['url'],'query':query,'limit':7})
                        hits = list({hit['id']:hit for hit in [*reply.get('evidence', []), *hits]}.values())
                looked_up[key] = hits[:7]
            ids = []
            bound = gap.get('bound_part')
            for hit in looked_up.get(key, []):
                if bound and document_parts(hit) & bound_parts != {bound}:
                    continue
                evidence[hit['id']] = hit
                sources[hit['id']] = hit['text']
                ids.append(hit['id'])
            if ids:
                if FOLLOWUP.search(state['question']):
                    for key in state.get('lookup_ids', []):
                        hit = evidence[key]
                        if key in prior_citations and hit.get('spec') and (
                                not bound or document_parts(hit) & bound_parts == {bound}):
                            sources[key] = hit['text']
                            if key not in ids:
                                ids.append(key)
                blocks.append({'block':len(blocks)+1, 'gap_index':i, 'target':gap['target'], 'need':gap['need'],
                               'text':part+' '+gap['target']+'；'+gap['missing'], 'ids':ids,
                               **({'part':bound} if bound else {}),
                               **({'scope':gap['scope']} if gap.get('scope') else {})})
        common = {'evidence':evidence, 'lookup_ids':list(dict.fromkeys([*state.get('lookup_ids',[]), *sources]))}
        metadata = {key:{field:evidence[key][field] for field in SOURCE_FIELDS if field in evidence[key]}
                    for key in sources}
        previous_specs = [key for key in sources if key in prior_citations and metadata[key].get('spec')]
        if previous_specs and not bound_parts and not state.get('unchecked_proposal') and not any(block.get('scope') for block in blocks):
            questions = evidence_questions(state['question'])
            check = {'question':state['question'], 'questions':questions, 'previous_question':prior.get('question',''),
                     'sources':sources, 'source_info':metadata, 'previous_specs':previous_specs,
                     'blocks':[{'block':i, 'text':q, 'ids':list(sources)} for i,q in enumerate(questions, 1)]}
            selected = changed_row_claim(check)
            if selected:
                verified = assess_claims(json.dumps({'checks':[selected]}), check)
                unresolved = {gap['block'] for gap in verified['gaps']}
                remaining = [gap for gap in result['gaps'] if gap['block'] in unresolved or gap['need']=='circuit']
                if verified['kept'] and not any(gap['need'] in ('spec','evidence') for gap in remaining):
                    answer = deliver_claims(result['kept'] + verified['kept'], remaining, result['rejected'])
                    emit('datasheet_reuse_verified', source=selected['source'], previous=selected['previous'])
                    return {**common,'messages':[*state['messages'][:-1],{'role':'assistant','content':answer}],
                            'status':'validated'}
        if blocks and state['model_calls'] < knowledge.config.get('max_model_calls',6):
            return {**common, 'manual_request':{'manual':True,'question':state['question'],'blocks':blocks,
                                                 'sources':sources,'source_info':metadata,
                                                 'previous_question':prior.get('question',''),
                                                 'previous_specs':previous_specs},
                    'status':'retry_support'}
        answer = deliver_claims(result['kept'],result['gaps'],result['rejected'])
        return {**common, 'messages':[*state['messages'][:-1],{'role':'assistant','content':answer}], 'status':'validated'}

    def route(state):
        if state.get("status")=="direct_check" and not state["messages"][-1].get("tool_calls"):
            return "verify_support"
        if state["messages"][-1].get("role") == "system":
            return "model"
        return "tools" if state["messages"][-1].get("tool_calls") else "validate"

    builder = StateGraph(ConversationState)
    builder.add_node("retrieve", retrieve)
    builder.add_node("model", model)
    builder.add_node("tools", tools)
    builder.add_node("finish", finish)
    builder.add_node("find_manual", find_manual)
    builder.add_node('validate', validate)
    builder.add_node('verify_support', verify_support)
    builder.add_edge(START, "retrieve")
    builder.add_conditional_edges("retrieve", lambda state: 'verify_support' if state['status']=='direct_check' else 'model')
    builder.add_conditional_edges("model", route)
    builder.add_conditional_edges('tools', lambda state: 'tools' if pending_calls(state) else 'model')
    builder.add_conditional_edges('validate', lambda state: {'needs_revision':'model','needs_support':'verify_support',
                                                              'validated':'finish'}[state['status']])
    builder.add_conditional_edges('verify_support', lambda state: {'needs_revision':'model','retry_support':'verify_support','find_manual':'find_manual',
                                                                     'validated':'finish'}[state['status']])
    builder.add_conditional_edges('find_manual', lambda state: 'verify_support' if state['status']=='retry_support' else 'finish')
    builder.add_edge("finish", END)
    return builder.compile(checkpointer=checkpointer)
