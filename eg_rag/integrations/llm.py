"""DeepSeek and compatible Chat Completions transport."""

import json
import os
import time
import urllib.error
import urllib.request

from ..tools import tools_for_turn


def api_chat(messages, config, *, allow_tools=True, tool_schemas=None, max_tokens=None, temperature=None):
    from ..configuration import effective_model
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
    if allow_tools and config.get('supports_tools','enabled')!='disabled':
        payload.update(tools=tools_for_turn(config) if tool_schemas is None else tool_schemas, tool_choice="auto")
        if config.get('provider')=='local':payload.pop('tool_choice',None)
    if config.get("provider") == "deepseek":
        effort = config.get("reasoning_effort", "high")
        if effort not in {"low", "high", "max"}:
            raise ValueError("reasoning_effort 必须为 low、high 或 max。")
        payload["thinking"] = {"type": "enabled"}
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
    request = urllib.request.Request(
        base + "/chat/completions", data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", **({"Authorization":"Bearer "+key} if key else {})})
    started = time.monotonic()
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=300 if config.get('provider')=='local' else 90) as response:
                result = json.load(response)
            break
        except urllib.error.HTTPError as exc:
            code = exc.code
            exc.close()
            if code in {429, 500, 502, 503, 504} and attempt < 2:
                time.sleep(2 ** attempt)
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
        from ..observability import normalize_usage
        output["_metrics"] = {"model": result.get("model", model), "usage": normalize_usage(result.get("usage")),
                              "latency_ms": round((time.monotonic() - started) * 1000, 2), "retries": attempt,
                              'finish_reason':result['choices'][0].get('finish_reason')}
        return output
    except (KeyError, IndexError, TypeError):
        raise ValueError("模型 API 响应不符合 Chat Completions 格式。") from None
