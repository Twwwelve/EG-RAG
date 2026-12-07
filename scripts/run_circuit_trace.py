"""Run fresh natural-language cases through the checkpointed chat Agent."""
import argparse
import json
import sys
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eg_rag.agent import run_query
from eg_rag.configuration import Configuration, effective_model
from eg_rag.integrations.llm import api_chat
from eg_rag.knowledge import Knowledge
from eg_rag.observability import Monitor
from eg_rag.tools import KNOWLEDGE_TOOLS, REVIEW_TOOL


def transport(provider):
    if provider == "local":
        return {"api_base": "http://127.0.0.1:8767/v1", "model": "qwen2.5-1.5b-instruct",
                "provider": "local", "api_key_env": ""}
    settings = Configuration(ROOT / "config.json").read()
    profiles = settings.get("model_profiles") or {"default": settings}
    for key, profile in profiles.items():
        if profile.get("api_base", "").rstrip("/") in {"https://api.deepseek.com", "https://api.deepseek.com/v1"}:
            chosen = effective_model({**settings, "model_profiles": profiles, "active_model_profile": key})
            return {field: chosen[field] for field in ("api_base", "model", "api_key_env", "api_key", "reasoning_effort")
                    if field in chosen} | {"provider": "deepseek"}
    raise ValueError("没有找到指向官方 DeepSeek API 的配置。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("provider", choices=["local", "deepseek"])
    parser.add_argument("--live", action="store_true", required=True)
    args = parser.parse_args()
    remote = transport(args.provider)
    folder = ROOT / "runtime/circuit-traces" / (args.provider + "-" + uuid4().hex[:10])
    folder.mkdir(parents=True)
    fixture = folder / "settings.json"
    fixture.write_text(json.dumps({"provider": remote["provider"], "model": remote["model"], "model_env": "",
                                   "vault": str(ROOT / "knowledge-pack"), "database": "index.sqlite3",
                                   "retrieval_strategy": "bm25", "max_model_calls": 6}), encoding="utf-8")
    knowledge = Knowledge(fixture)
    knowledge.index()
    tools = [tool for tool in KNOWLEDGE_TOOLS if tool["function"]["name"] in {"search_knowledge", "read_evidence"}] + [REVIEW_TOOL]
    names = {tool["function"]["name"] for tool in tools}

    def chat(messages, config):
        reply = api_chat(messages, {**config, **remote, "api_base_env": "", "model_env": ""},
                         tool_schemas=tools, max_tokens=2048, temperature=0)
        if any(call.get("function", {}).get("name") not in names for call in reply.get("tool_calls") or []):
            raise ValueError("模型请求了本批次范围之外的工具。")
        return reply

    cases = json.loads((ROOT / "checks/circuit_trace_cases.json").read_text(encoding="utf-8"))
    monitor = Monitor(ROOT / "runtime/observability.sqlite3")
    print(folder, flush=True)
    for case in cases:
        previous = set((folder / "runs").glob("*.json"))
        try:
            run_query(knowledge, case["question"], chat=chat)
        except (ValueError, RuntimeError, OSError):
            # Failed calls also have a finalized RunLog and belong in the denominator.
            pass
        path, = set((folder / "runs").glob("*.json")) - previous
        log = json.loads(path.read_text(encoding="utf-8"))
        monitor.record_run({**log, "benchmark_case": case["id"]})
        row = {"case": case["id"], "run_id": log["run_id"], "status": log["status"]}
        with (folder / "cases.jsonl").open("a", encoding="utf-8") as dest:
            dest.write(json.dumps(row) + "\n")
        print(row, flush=True)


if __name__ == "__main__":
    main()
