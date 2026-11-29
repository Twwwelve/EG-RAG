"""Atomic settings updates and secret-free views for the local interface."""

import json
import os
import threading
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4


class Configuration:
    def __init__(self, path):
        self.path = Path(path).resolve()
        self.lock = threading.Lock()

    def read(self):
        return json.loads(self.path.read_text(encoding="utf-8-sig"))

    def public(self):
        config = self.read()
        base_env = config.get("api_base_env", "EG_RAG_API_BASE")
        key_env = config.get("api_key_env", "EG_RAG_API_KEY")
        model_env = config.get("model_env", "EG_RAG_MODEL")
        return {"api_base": config.get("api_base", ""), "model": config.get("model", ""),
                "thinking": "enabled",
                "reasoning_effort": config.get("reasoning_effort", "high"),
                "has_api_key": bool(os.environ.get(key_env) or config.get("api_key")),
                "key_source": "environment" if os.environ.get(key_env) else "config",
                "effective_base": os.environ.get(base_env) or config.get("api_base", ""),
                "effective_model": os.environ.get(model_env) or config.get("model", ""),
                "vault": config["vault"]}

    def save(self, values):
        if set(values) - {"api_base", "model", "api_key", "thinking", "reasoning_effort"}:
            raise ValueError("设置中包含不支持的字段。")
        if any(not isinstance(value, str) for value in values.values()):
            raise ValueError("设置字段必须为字符串。")
        with self.lock:
            config = self.read()
            base = values.get("api_base", config.get("api_base", "")).strip().rstrip("/")
            url = urlsplit(base)
            if url.scheme not in {"https", "http"} or not url.hostname or url.username or url.password or url.query or url.fragment:
                raise ValueError("请填写有效的 API 基础地址。")
            if url.scheme == "http" and url.hostname not in {"localhost", "127.0.0.1", "::1"}:
                raise ValueError("远程模型服务需要使用 HTTPS 地址。")
            model = values.get("model", config.get("model", "")).strip()
            effort = values.get("reasoning_effort", config.get("reasoning_effort", "high"))
            if not model:
                raise ValueError("请填写模型名称。")
            if effort not in {"low", "high", "max"}:
                raise ValueError("推理强度必须为 low、high 或 max。")
            config.update(api_base=base, model=model, thinking="enabled", reasoning_effort=effort)
            if values.get("api_key", "").strip():
                config["api_key"] = values["api_key"].strip()
            temporary = self.path.with_name(self.path.name + "." + uuid4().hex + ".tmp")
            try:
                temporary.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                os.replace(temporary, self.path)
            finally:
                temporary.unlink(missing_ok=True)
        return self.public()
