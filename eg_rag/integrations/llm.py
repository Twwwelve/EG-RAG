"""DeepSeek and compatible Chat Completions transport."""

import http.client
import json
import os
import time
import urllib.error
import urllib.request

from ..tools.registry import tools_for_turn


def _events(response):
    lines = []
    for raw in response:
        line = raw.decode('utf-8').rstrip('\r\n')
        if line.startswith('data:'):
            lines.append(line[5:].lstrip(' '))
        elif not line and lines:
            yield '\n'.join(lines)
            lines.clear()
    if lines:
        yield '\n'.join(lines)


def _read_stream(response, on_delta):
    message = {'role': 'assistant', 'content': None}
    calls = {}
    usage = finish = returned_model = None
    try:
        for event in _events(response):
            if event == '[DONE]':
                break
            chunk = json.loads(event)
            if not isinstance(chunk, dict) or chunk.get('error'):
                raise ValueError
            usage = chunk.get('usage') or usage
            returned_model = chunk.get('model') or returned_model
            for choice in chunk.get('choices') or []:
                if choice.get('index', 0) != 0:
                    continue
                finish = choice.get('finish_reason') or finish
                delta = choice.get('delta') or {}
                for field in ('content', 'reasoning_content'):
                    fragment = delta.get(field)
                    if isinstance(fragment, str):
                        message[field] = (message.get(field) or '') + fragment
                fragments = delta.get('tool_calls') or []
                for fragment in fragments:
                    index = fragment['index']
                    if type(index) is not int or not 0 <= index < 64:
                        raise ValueError
                    call = calls.setdefault(index, {'id': '', 'type': 'function', 'function': {'name': '', 'arguments': ''}})
                    call['id'] += fragment.get('id') or ''
                    fields = fragment.get('function') or {}
                    for key in ('name', 'arguments'):
                        call['function'][key] += fields.get(key) or ''
                if fragments or delta.get('clear_preview') is True:
                    on_delta(None)
                elif not calls and isinstance(delta.get('content'), str) and delta['content']:
                    on_delta(delta['content'])
    except (AttributeError, KeyError, TypeError, UnicodeError, ValueError, http.client.IncompleteRead) as exc:
        raise RuntimeError('模型流式回复中断或格式异常，未提交这次回复。') from exc
    if not finish:
        raise RuntimeError('模型连接提前结束，未提交这次回复。')
    if calls:
        if finish == 'length' or any(not call['id'] or not call['function']['name'] for call in calls.values()):
            raise RuntimeError('模型的工具调用流未完整生成，请恢复会话后重试。')
        message['tool_calls'] = [calls[i] for i in sorted(calls)]
    return {'choices': [{'message': message, 'finish_reason': finish}], 'usage': usage, 'model': returned_model}


def api_chat(messages, config, *, allow_tools=True, tool_schemas=None, max_tokens=None, temperature=None, on_delta=None):
    if config.get('_claim_support'):
        allow_tools = False
        ceiling = 6144 if config.get('_multi_check') else 4096
        max_tokens = min(max_tokens or ceiling, ceiling)
    if config.get('_verify_before_display'):
        # Drafts and internal tool messages are private. During a review the
        # graph supplies a per-call filter that releases only checked answers.
        project = config.get('_preview_filter')
        publish = on_delta
        if (config.get('_claim_support') or config.get('_final_answer')) and callable(project) and publish is not None:
            def on_delta(fragment):
                if fragment is None:
                    publish(None)
                elif delta := project(fragment):
                    publish(delta)
        else:
            on_delta = None
    from ..config.settings import effective_model
    config=effective_model(config)
    base_env = config.get("api_base_env", "EG_RAG_API_BASE")
    key_env = config.get("api_key_env", "EG_RAG_API_KEY")
    model_env = config.get("model_env", "EG_RAG_MODEL")
    base = (os.environ.get(base_env) or config.get("api_base", "")).rstrip("/")
    key = (os.environ.get(key_env) or config.get("api_key", "")).strip()
    model = os.environ.get(model_env) or config.get("model", "")
    missing = [name for name, value in ((base_env, base), (model_env, model)) if not value]
    if not key and config.get('provider')!='local':missing.append(key_env)
    if missing:
        raise ValueError("请在配置文件填写 API 地址、模型和 api_key，或设置环境变量 " + "、".join(missing) + "。")
    allowed={'role','content','tool_calls','tool_call_id','name'}
    if config.get('provider')=='deepseek':allowed.add('reasoning_content')
    payload = {"model": model, "messages": [{k:v for k,v in m.items() if k in allowed} for m in messages]}
    if max_tokens is not None:
        payload['max_tokens'] = max_tokens
    if temperature is not None:
        payload['temperature'] = temperature
    if config.get('_json_output') and not allow_tools:
        payload['response_format'] = {'type': 'json_object'}
        payload['max_tokens'] = 10000
    if config.get('_claim_support') and config.get('provider') == 'deepseek':
        payload['response_format'] = {'type':'json_object'}
    if allow_tools and not config.get('_final_answer') and config.get('supports_tools','enabled')!='disabled':
        payload.update(tools=tools_for_turn(config) if tool_schemas is None else tool_schemas, tool_choice="auto")
        if config.get('provider')=='local':payload.pop('tool_choice',None)
    if config.get("provider") == "deepseek":
        effort = config.get("reasoning_effort", "high")
        if effort not in {"low", "high", "max"}:
            raise ValueError("reasoning_effort 必须为 low、high 或 max。")
        payload["thinking"] = {"type": "enabled"}
        if config.get("_claim_support") and config.get("_short_verification"):
            payload["thinking"] = {"type":"disabled"}
        else:
            payload["reasoning_effort"] = effort
    window = config.get('context_window_tokens')
    if config.get('_budget_context') and window is not None and config.get('provider') != 'local':
        reserve = config.get('context_output_tokens', 2048)
        if type(window) is not int or type(reserve) is not int or not 0 < reserve < window:
            raise ValueError('上下文窗口与输出预留需要正整数，且输出预留需小于窗口。')
        payload.setdefault('max_tokens', reserve)
        reserve = payload['max_tokens']
        # UTF-8 length plus framing is deliberately conservative for unknown tokenizers.
        def fits():
            material = {'messages': payload['messages'], 'tools': payload.get('tools', [])}
            return len(json.dumps(material, ensure_ascii=False).encode('utf-8')) + 128 + reserve <= window
        if not fits():
            current = max((i for i, message in enumerate(payload['messages']) if message['role'] == 'user'), default=2)
            if current > 2:
                payload['messages'] = payload['messages'][:2] + payload['messages'][current:]
            if not fits():
                raise ValueError('当前请求超出配置的上下文预算，请缩短本轮输入或减少检索片段。')
    streaming = on_delta is not None
    if streaming:
        payload['stream'] = True
        if config.get('provider') == 'deepseek':
            payload['stream_options'] = {'include_usage': True}
    started = time.monotonic()
    attempt = 0
    while True:
        request = urllib.request.Request(
            base + "/chat/completions", data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", **({"Authorization":"Bearer "+key} if key else {})})
        try:
            with urllib.request.urlopen(request, timeout=300 if config.get('provider')=='local' else 90) as response:
                content_type = getattr(response, 'headers', {}).get('Content-Type', '')
                result = _read_stream(response, on_delta) if streaming and 'text/event-stream' in content_type.lower() else json.load(response)
            break
        except urllib.error.HTTPError as exc:
            code = exc.code
            exc.close()
            if streaming and code in {400, 415, 422, 501}:
                streaming = False
                payload.pop('stream', None)
                payload.pop('stream_options', None)
                continue
            if code in {429, 500, 502, 503, 504} and attempt < 2:
                time.sleep(2 ** attempt)
                attempt += 1
                continue
            hints = {401: "请检查 API Key", 402: "请检查账户余额", 429: "请求受限，请稍后重试"}
            hint = hints.get(code, "请检查接口地址、模型名及工具调用支持")
            raise ValueError(f"模型 API 返回 HTTP {code}，{hint}。") from None
        except (urllib.error.URLError, TimeoutError):
            raise ValueError(f"无法连接模型 API，请检查网络及 {base_env} 或 config.json 的 api_base。") from None
        except (ValueError, UnicodeError):
            raise ValueError("模型 API 返回了无效的 JSON 响应。") from None
    try:
        message = result["choices"][0]["message"]
        if not isinstance(message, dict) or message.get("role") != "assistant":
            raise TypeError
        # DeepSeek thinking-mode tool turns require this field in subsequent requests.
        output = {name: value for name, value in message.items()
                  if name in {"role", "content", "tool_calls", "reasoning_content"}}
        from ..monitoring.runs import normalize_usage
        output["_metrics"] = {"model": result.get("model") or model, "usage": normalize_usage(result.get("usage")),
                              "latency_ms": round((time.monotonic() - started) * 1000, 2), "retries": attempt,
                              'finish_reason':result['choices'][0].get('finish_reason')}
        return output
    except (KeyError, IndexError, TypeError):
        raise ValueError("模型 API 响应不符合 Chat Completions 格式。") from None
