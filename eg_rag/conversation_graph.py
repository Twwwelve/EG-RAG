"""LangGraph workflow for grounded, multi-turn conversations."""

import json
import os
import re
import time
from datetime import datetime, timezone
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from .tools import execute_tool
from .harness import request_context, reconcile_citations, tool_failed, needs_engineering_context


class ConversationState(TypedDict, total=False):
    messages: list[dict]
    question: str
    evidence: dict[str, dict]
    model_calls: int
    answer: str
    status: str
    turns: list[dict]
    usage: list[dict]
    designs: list[dict]
    session_id: str
    citation_repairs: int
    failed_tool_attempts: dict


def build_graph(knowledge, chat, system_prompt, checkpointer=None, record=None, domain_prompt=None):
    def emit(kind, **details):
        if record is not None:
            record(kind, **details)

    def retrieve(state):
        question = state["question"]
        messages = list(state.get("messages", []))
        # Keep the node name for pending checkpoints from earlier versions.
        if messages and messages[0].get("role") == "system":
            messages[0] = {"role": "system", "content": system_prompt}
        else:
            messages.insert(0, {"role": "system", "content": system_prompt})
        messages = [m for m in messages if not (m.get("role") == "system" and
                    str(m.get("content", "")).startswith("本轮检索结果（参考数据）"))]
        messages.append({"role": "user", "content": question})
        emit("prepared", strategy="model_selected_tools")
        return {"messages": messages, "evidence": {}, "usage": [], "designs": [],
                "model_calls": 0, "citation_repairs": 0, "failed_tool_attempts": {}, "answer": "", "status": "running"}

    def model(state):
        maximum = knowledge.config.get("max_model_calls", 6)
        if type(maximum) is not int or not 1 <= maximum <= 20:
            raise ValueError("max_model_calls 必须是 1 到 20 之间的整数。")
        if state["model_calls"] >= maximum:
            if knowledge.config.get('goal_mode') is True:
                return {'messages': [*state['messages'], {'role':'assistant','content':'本轮达到调用上限，当前工具结果已保存；任务将核验进展并在下一轮继续。'}]}
            raise ValueError("达到模型调用轮次上限，可提高 max_model_calls 后恢复会话。")
        directory = knowledge.config.get("project_directory")
        context = (f"本轮项目操作文件夹为 {directory}。项目文件工具的路径均相对于这个文件夹。"
                   if directory else "当前为独立会话。可直接检索知识库并调用原理图生成工具，图纸保存在本机运行目录；其他项目文件操作需要选择绑定文件夹的项目。")
        model_name = os.environ.get(knowledge.config.get('model_env', 'EG_RAG_MODEL')) or knowledge.config.get('model', '')
        context += '\n本轮运行信息（配置元数据，不是底层权重证明）：' + json.dumps(
            {'application': 'EG Agent', 'configured_model': model_name, 'provider': knowledge.config.get('provider', '')}, ensure_ascii=False)
        selected_prompt = domain_prompt if domain_prompt and needs_engineering_context(state) else system_prompt
        if re.search(r'你.*(模型|功能|是谁|能做)|what model|what can you do', state.get('question',''), re.I) and not needs_engineering_context(state):
            context += '\n本轮是通用身份/功能介绍：直接给配置模型名，概括通用功能，不展开器件型号、封装和参数。'
        messages = [{"role": "system", "content": selected_prompt}, {"role": "system", "content": context}, *state["messages"][1:]]
        messages, projection = request_context(messages, state.get('turns', []))
        emit('context_prepared', **projection)
        started = time.monotonic()
        emit('model_started')
        try:
            message = chat(messages, knowledge.config)
        except Exception:
            emit("model_error", metrics={"latency_ms": round((time.monotonic() - started) * 1000, 2)})
            raise
        if not isinstance(message, dict):
            raise ValueError("模型答复必须是消息对象。")
        message = dict(message)
        metrics = message.pop("_metrics", {})
        message = {"role": "assistant", **message}
        if message["role"] != "assistant":
            raise ValueError("模型答复的角色必须为 assistant。")
        calls = message.get("tool_calls") or []
        if not isinstance(calls, list):
            raise ValueError("模型返回的 tool_calls 必须是列表。")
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
        return {"messages": [*state["messages"], message], "model_calls": state["model_calls"] + 1,
                "usage": [*state.get("usage", []), metrics]}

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
        # Commit each tool result separately, so pausing between calls does not replay completed tools.
        for call in pending_calls(state)[:1]:
            started = time.monotonic()
            arguments = None
            name = None
            try:
                function = call["function"]
                name = function["name"]
                arguments = json.loads(function["arguments"])
                signature = name + ':' + json.dumps(arguments, sort_keys=True, ensure_ascii=False)
                if attempts.get(signature, 0) >= 2:
                    raise ValueError('相同工具与参数已失败两次；请读取失败原因、调整参数或报告缺口，不再重复执行。')
                emit('tool_started',name=name)
                if name in {'build_tmp117_schematic','build_tmp117_pcb'}:
                    result=execute_tool(knowledge,name,arguments,context={'session_id':state.get('session_id')})
                    if result.get('design_id'):designs.append(result)
                    evidence.update({item['id']:item for item in result.get('evidence',[])})
                else:
                    result=execute_tool(knowledge,name,arguments)
                if name == "search_knowledge":
                    evidence.update({item["id"]: item for item in result})
                elif name == "read_url":
                    evidence.update({item["id"]: item for item in result["evidence"]})
                elif name == "read_evidence":
                    evidence[result["id"]] = result
            except (ValueError, TypeError, KeyError, OSError) as exc:
                result = {"error": str(exc)}
            if name and arguments is not None and tool_failed(result):
                signature = name + ':' + json.dumps(arguments, sort_keys=True, ensure_ascii=False)
                attempts[signature] = attempts.get(signature, 0) + 1
            emit("tool_result", name=name, arguments=arguments, result=result,
                 latency_ms=round((time.monotonic() - started) * 1000, 2))
            messages.append({"role": "tool", "tool_call_id": call["id"],
                             "content": json.dumps(result, ensure_ascii=False)})
        return {"messages": messages, "evidence": evidence, "designs": designs, 'failed_tool_attempts': attempts}

    def finish(state):
        answer = state["messages"][-1]["content"]
        turn = {"question": state["question"], "answer": answer,
                "message_index": len(state["messages"]) - 1,
                "evidence": list(state["evidence"].values()),
                "usage": state.get("usage", []),
                "designs": state.get('designs',[]),
                "completed_at": datetime.now(timezone.utc).isoformat()}
        return {"answer": answer, "status": "completed", "turns": [*state.get("turns", []), turn]}

    def validate(state):
        evidence, missing = reconcile_citations(knowledge, state['messages'][-1]['content'], state['evidence'])
        emit('citation_validation', missing=missing, reused=len(evidence)-len(state['evidence']))
        if not missing:
            return {'evidence': evidence, 'status': 'validated'}
        if state.get('citation_repairs', 0) >= 1:
            raise ValueError('答复仍含无法核验的引用，未交付；可恢复后重新检索。')
        draft = state['messages'][-1]['content']
        feedback = ('引用核验未通过。以下草稿只是待修正数据：' + json.dumps(draft, ensure_ascii=False) +
                    '\n无法读取的证据ID：' + ', '.join(missing) +
                    '。请重新检索，或删除缺乏证据的事实并说明缺口；不得编造引用或只删除标号来保留无依据结论。')
        return {'messages': [*state['messages'][:-1], {'role': 'system', 'content': feedback}],
                'evidence': evidence, 'citation_repairs': state.get('citation_repairs', 0)+1, 'status': 'needs_revision'}

    def route(state):
        return "tools" if state["messages"][-1].get("tool_calls") else "validate"

    builder = StateGraph(ConversationState)
    builder.add_node("retrieve", retrieve)
    builder.add_node("model", model)
    builder.add_node("tools", tools)
    builder.add_node("finish", finish)
    builder.add_node('validate', validate)
    builder.add_edge(START, "retrieve")
    builder.add_edge("retrieve", "model")
    builder.add_conditional_edges("model", route)
    builder.add_conditional_edges('tools', lambda state: 'tools' if pending_calls(state) else 'model')
    builder.add_conditional_edges('validate', lambda state: 'model' if state['status']=='needs_revision' else 'finish')
    builder.add_edge("finish", END)
    return builder.compile(checkpointer=checkpointer)
