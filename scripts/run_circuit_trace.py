"""Run fresh natural-language cases through the checkpointed chat Agent."""
import argparse
import json
import sys
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eg_rag.agent import run_query
from eg_rag.agent.claim_support import check_verdict, review_messages, support_request
from eg_rag.config.settings import Configuration, effective_model
from eg_rag.integrations.llm import api_chat
from eg_rag.tools.knowledge import Knowledge
from eg_rag.monitoring.runs import Monitor
from eg_rag.tools import KNOWLEDGE_TOOLS, REVIEW_TOOL, SOURCE_CATALOG, MANUFACTURER_SEARCH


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
    parser.add_argument("--cases", type=Path, default=ROOT/"checks/cases/circuit_trace_cases.json")
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--natural-only", action="store_true", help="只运行用户问题，跳过预设草稿对照。")
    parser.add_argument("--manual-tools", action="store_true", help="允许生成阶段查厂商手册")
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
    if args.manual_tools:
        tools += [SOURCE_CATALOG, MANUFACTURER_SEARCH, next(t for t in KNOWLEDGE_TOOLS if t["function"]["name"] == "read_url")]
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
    sessions = {}
    monitor = Monitor(folder / "runtime/observability.sqlite3")
    print(folder, flush=True)
    for case in cases:
        previous = set((folder / "runs").glob("*.json"))
        try:
            session = sessions.setdefault(case["group"], uuid4().hex) if "group" in case else None
            run_query(knowledge, case["question"], chat=chat, session_id=session)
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
        if 'mixed' in case and not args.natural_only:
            initial = next((e for e in reversed(log['events']) if e['kind']=='completed'), {})
            hit = next((h for h in initial.get('evidence',[]) if h['path']==case['source']), None)
            if not hit:
                hit = next((h for h in knowledge.search(case['question'],limit=12) if h['path']==case['source']), None)
            outcome = {'case':case['id'],'status':'no_source'}
            if hit:
                # Supply the deliberately mixed draft; all semantic decisions and further reads run normally.
                def mixed_chat(messages, config):
                    if config.get('_claim_support'):
                        return chat(messages, config)
                    if messages[-1]['role']=='user':
                        return {'tool_calls':[{'id':'read','function':{'name':'read_evidence',
                                'arguments':json.dumps({'chunk_id':hit['id']})}}]}
                    return {'content':case['mixed']+' ['+hit['id']+']'}
                mixed = run_query(knowledge, case['question'], chat=mixed_chat)
                trace = json.loads(Path(mixed['trace_path']).read_text(encoding='utf8'))
                monitor.record_run({**trace, 'benchmark_case':case['id']+'-mixed'})
                checks = [e for e in trace['events'] if e['kind']=='claim_support']
                gaps = [g for e in checks for g in e['findings'] if g.get('need')]
                accepted = '\n'.join(c['text'] for e in checks for c in e.get('retained',[])
                                     if c['text'] in mixed['answer'])
                outcome.update(status='completed',run_id=mixed['run_id'],answer=mixed['answer'],
                               retained=all(w in accepted for w in case['retain']),
                               removed=all(w not in mixed['answer'] for w in case['exclude']),
                               classified=any(g['need']==case['need'] for g in gaps),
                               manual_tools=[e['name'] for e in trace['events'] if e['kind']=='tool_result' and e.get('purpose')=='manual_lookup'])
            with (folder/'mixed.jsonl').open('a',encoding='utf8') as dest:
                dest.write(json.dumps(outcome,ensure_ascii=False)+'\n')
            print(case['id'], {k:v for k,v in outcome.items() if k!='answer'}, flush=True)
        if 'overclaim' in case and not args.natural_only:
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
