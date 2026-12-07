"""Run fresh natural-language cases through the checkpointed chat Agent."""
import argparse
import json
import sys
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eg_rag.agent import run_query
from eg_rag.claim_support import check_verdict, review_messages, support_request
from eg_rag.configuration import Configuration, effective_model
from eg_rag.integrations.llm import api_chat
from eg_rag.knowledge import Knowledge
from eg_rag.observability import Monitor
from eg_rag.tools import KNOWLEDGE_TOOLS, REVIEW_TOOL


def transport():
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
    parser.add_argument("provider", choices=["deepseek"])
    parser.add_argument("--cases", type=Path, default=ROOT/"checks/circuit_trace_cases.json")
    parser.add_argument("--live", action="store_true", required=True)
    args = parser.parse_args()
    remote = transport()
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
        transport_config = {**config, **remote, "api_base_env": "", "model_env": ""}
        if config.get('_claim_support'):
            transport_config['reasoning_effort'] = 'low'
        reply = api_chat(messages, transport_config,
                         tool_schemas=tools, max_tokens=4096 if config.get('_claim_support') else 2048, temperature=0)
        if any(call.get("function", {}).get("name") not in names for call in reply.get("tool_calls") or []):
            raise ValueError("模型请求了本批次范围之外的工具。")
        return reply

    cases = json.loads(args.cases.read_text(encoding="utf-8"))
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
        if 'overclaim' in case:
            # Keep controlled drafts separate from answers actually written by the Agent.
            completed = next((e for e in reversed(log['events']) if e['kind']=='completed'), {})
            hit = next((h for h in completed.get('evidence', []) if h['path']==case['source']), None)
            for label in ('overclaim', 'bounded'):
                control = {'case':case['id'], 'draft_type':label, 'status':'no_source'}
                if hit:
                    draft = case[label] + ' [' + hit['id'] + ']'
                    request = support_request(case['question'], draft, {hit['id']:hit}, [])
                    try:
                        reply = chat(review_messages(request),
                                     {'_claim_support':True,'_final_answer':True})
                        control['metrics'] = reply.get('_metrics', {})
                        if control['metrics'].get('finish_reason') == 'length' or reply.get('tool_calls'):
                            raise ValueError('Incomplete review')
                        findings = check_verdict(reply.get('content'), request)
                        control.update(status='rejected' if findings else 'accepted', findings=findings, source=hit['id'])
                    except (ValueError, OSError, KeyError, TypeError) as exc:
                        control.update(status='inconclusive', error=type(exc).__name__)
                with (folder / 'support-controls.jsonl').open('a', encoding='utf-8') as dest:
                    dest.write(json.dumps(control, ensure_ascii=False)+'\n')
                print(case['id'], label, control['status'], flush=True)


if __name__ == "__main__":
    main()
