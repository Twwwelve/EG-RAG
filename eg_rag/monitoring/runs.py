"""Persist reported provider usage and operational metrics, without credentials."""

import json
import re
import sqlite3
import math
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from ..tools.registry import tool_failed


def normalize_usage(raw):
    if not isinstance(raw, dict):
        return None
    def number(value):
        return value if type(value) is int and value >= 0 else None
    prompt = number(raw.get("prompt_tokens"))
    completion = number(raw.get("completion_tokens"))
    total = number(raw.get("total_tokens"))
    if total is None and prompt is not None and completion is not None:
        total = prompt + completion
    prompt_details = raw.get("prompt_tokens_details") if isinstance(raw.get("prompt_tokens_details"), dict) else {}
    completion_details = raw.get("completion_tokens_details") if isinstance(raw.get("completion_tokens_details"), dict) else {}
    result = {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": total,
            "cache_hit_tokens": number(prompt_details.get("cached_tokens", raw.get("prompt_cache_hit_tokens"))),
            "reasoning_tokens": number(completion_details.get("reasoning_tokens"))}
    return result if any(value is not None for value in result.values()) else None


def circuit_trace(events):
    """Group observed lookups and calculation receipts by the issuing model call."""
    from ..tools.calculation_inputs import FIELDS
    turns = [{"round": 0, "steps": []}]
    reused = None
    for event in events:
        if event['kind'] == 'retrieval_reused':
            reused = event.get('name')
        if event["kind"] == "model_started":
            turns.append({"round": len(turns), "steps": [], "final_answer": bool(event.get("final_answer"))})
        if event["kind"] == "model_response":
            turns[-1]["model"] = event.get("metrics", {}).get("model")
        if event["kind"] not in {"tool_result", "retrieval_result"}:
            continue
        name = event.get("name")
        if name not in {"search_knowledge", "read_evidence", "read_url", "review_circuit_claim"}:
            continue
        args = event.get("arguments")
        args = args if isinstance(args, dict) else {}
        result = event.get("result")
        receipt = result if isinstance(result, dict) else {}
        step = {"name": name}
        if name == "review_circuit_claim":
            calc = receipt.get("calculation") or {}
            values = calc.get("inputs", args.get("inputs"))
            step.update(method=calc.get("method", args.get("calculation")), accepted=bool(calc),
                        inputs=[{"field": k, "value": v, "unit": FIELDS[k][1] if k in FIELDS else None}
                                for k, v in values.items()] if isinstance(values, dict) else [],
                        result=calc.get("result"), result_units=calc.get("result_units", {}), source_id=args.get("source_id"))
            if receipt.get("candidate"):
                step["candidate"] = receipt["candidate"]
            for key in ("requirements", "numeric_claim", "candidate_inputs"):
                if isinstance(args.get(key), dict):
                    step[key] = args[key]
        else:
            hits = result if isinstance(result, list) else [receipt] if "id" in receipt else []
            if name == 'read_url':
                hits = receipt.get('evidence') or []
                if type(receipt.get('cached')) is bool:
                    step['cached'] = receipt['cached']
            if event['kind'] == 'retrieval_result':
                step['parent_tool'] = event['parent_tool']
            elif name == reused:
                step['reused'] = True
                reused = None
            step['latency_ms'] = event.get('latency_ms')
            ranking = next((h['retrieval'] for h in hits if isinstance(h,dict) and h.get('retrieval')), {})
            step.update({k:ranking[k] for k in ('strategy','fallback','dense_candidates','lexical_candidates','reranked')
                         if k in ranking})
            if 'strategy' in args:
                step.setdefault('strategy', args['strategy'])
            step.update(query=args.get("query"), part=args.get("part"), chunk_id=args.get("chunk_id"),
                        hits=[{**{k: hit.get(k) for k in ("id", "path", "heading", "line", "page")},
                               "excerpt": str(hit.get("text", ""))[:240]} for hit in hits if isinstance(hit, dict)])
        if receipt.get("error"):
            step["error"] = receipt["error"]
        turns[-1]["steps"].append(step)
    return turns if turns[0]["steps"] else turns[1:]


class Monitor:
    def __init__(self, path):
        self.path = Path(path)

    @contextmanager
    def connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=30)
        try:
            with db:
                db.execute("CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, updated TEXT, data TEXT)")
                db.execute("CREATE TABLE IF NOT EXISTS evaluations (id TEXT PRIMARY KEY, created TEXT, data TEXT)")
                db.execute("CREATE TABLE IF NOT EXISTS run_reviews (run_id TEXT PRIMARY KEY, human TEXT, automatic TEXT)")
                db.execute("CREATE TABLE IF NOT EXISTS review_attempts (id INTEGER PRIMARY KEY, run_id TEXT, data TEXT)")
                yield db
        finally:
            db.close()

    def record_run(self, run):
        events = run.get("events", [])
        models = [e.get("metrics", {}) for e in events if e["kind"] in {"model_response", "model_error"}]
        tools = [e for e in events if e["kind"] == "tool_result"]
        direct = [e for e in tools if e.get('name') in {'search_knowledge','read_url'}]
        internal = [e for e in events if e['kind'] == 'retrieval_result']
        lookups = direct + internal
        final = next((e for e in reversed(events) if e["kind"] == "completed"), {})
        available = set()
        for item in final.get("evidence", []):
            available.add(item["id"])
            available.update(s["id"] for s in item.get("source_context", []) if "id" in s)
        citations = set(re.findall(r"\[([a-f0-9]{24})\]", final.get("answer", "")))
        session = next((e for e in events if e["kind"] == "session"), {})
        usage = [m.get("usage") for m in models if m.get("usage") is not None]
        def total(key):
            values = [u[key] for u in usage if u.get(key) is not None]
            return sum(values) if values else None
        duration = (datetime.fromisoformat(events[-1]["time"]) - datetime.fromisoformat(events[0]["time"])).total_seconds()
        data = {"run_id": run["run_id"], "question": run.get("question", ""),
                "answer": final.get("answer", ""), "evidence": final.get("evidence", []),
                "history": final.get("history", []),
                "model_spans": [{k:m.get(k) for k in ('model','latency_ms','retries','stage','usage')} for m in models],
                "tools": [{"name": e.get("name"), "latency_ms": e.get("latency_ms"),
                           "failed": tool_failed(e.get('result'))} for e in tools],
                "session_id": session.get("session_id"), "workspace_id": session.get("workspace_id", "default"),
                "status": run["status"], "started_at": events[0]["time"], "latency_ms": round(duration * 1000, 2),
                "model_calls": len(models), "reported_calls": len(usage),
                "usage": {k: total(k) for k in ("prompt_tokens", "completion_tokens", "total_tokens", "cache_hit_tokens", "reasoning_tokens")},
                "tool_calls": len(tools), "tool_failures": sum(tool_failed(e.get('result')) for e in tools),
                "retrieval_calls": len(lookups), "direct_retrieval_calls": len(direct),
                "internal_retrieval_calls": len(internal),
                "retrieval_failures": sum(tool_failed(e.get('result')) for e in lookups),
                "empty_retrievals": sum(
                    (e.get("name") == "search_knowledge" and e.get("result") == [])
                    or (e.get("name") == "read_url" and isinstance(e.get("result"), dict)
                        and e["result"].get("evidence") == [] and not e["result"].get("error"))
                    for e in lookups),
                "citations": len(citations), "valid_citations": len(citations & available)}
        data['circuit_trace'] = circuit_trace(events)
        data['retrieval_fallbacks'] = sum(bool(step.get('fallback')) and not step.get('reused')
                                          for turn in data['circuit_trace'] for step in turn['steps'])
        data['pin_networks_applied'] = any(e['kind']=='pin_networks_applied' for e in events)
        data['support_checks'] = [{k: e[k] for k in ('passed','findings','error','stage','retained','draft_replaced') if k in e} for e in events
                                  if e['kind'] == 'claim_support']
        if run.get("benchmark_case"):
            data["benchmark_case"] = run["benchmark_case"]
            data["benchmark_model"] = next((m["model"] for m in models if m.get("model")), None)
        if run["status"] == "failed":
            data["error"] = events[-1].get("error")
        data['designs'] = final.get('designs', []) or [e['result'] for e in tools
            if e.get('name') in {'build_tmp117_schematic','build_tmp117_pcb'} and isinstance(e.get('result'), dict) and e['result'].get('design_id')]
        data['circuit_reviews'] = final.get('circuit_reviews', []) or [e['result'] for e in tools
            if e.get('name') == 'review_circuit_claim' and isinstance(e.get('result'), dict) and 'document_hash' in e['result']]
        projections = [e for e in events if e['kind']=='context_prepared']
        data['context'] = {'request_chars':max((p['request_chars'] for p in projections),default=0),
                           'saved_chars':sum(p['saved_chars'] for p in projections), 'version':'eg-harness-v1'}
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO runs VALUES (?,?,?)", (run["run_id"], events[-1]["time"], json.dumps(data)))

    def save_evaluation(self, result):
        with self.connect() as db:
            db.execute("INSERT INTO evaluations VALUES (?,?,?)", (result["id"], result["created_at"], json.dumps(result)))

    def run(self, run_id):
        with self.connect() as db:
            row = db.execute('SELECT data FROM runs WHERE id=?', (run_id,)).fetchone()
            review = db.execute('SELECT human,automatic FROM run_reviews WHERE run_id=?', (run_id,)).fetchone()
            attempts = db.execute('SELECT data FROM review_attempts WHERE run_id=?', (run_id,)).fetchall()
        if not row:
            raise ValueError('运行记录不存在。')
        result = json.loads(row[0])
        result.update(human_review=json.loads(review[0]) if review and review[0] else None,
                      automatic_review=json.loads(review[1]) if review and review[1] else None)
        groups = {}
        for span in result.get('model_spans', []):
            groups.setdefault(span.get('stage') or 'unknown', []).append(span.get('usage') or {})
        if attempts:
            groups['background_review'] = [json.loads(row[0]).get('usage') or {} for row in attempts]
        result['stage_usage'] = {}
        for stage, receipts in groups.items():
            totals = {}
            for key in ('prompt_tokens', 'completion_tokens', 'total_tokens'):
                values = [receipt[key] for receipt in receipts if receipt.get(key) is not None]
                totals[key] = sum(values) if values else None
            result['stage_usage'][stage] = {**totals, 'calls':len(receipts),
                                            'reported':sum(r.get('total_tokens') is not None for r in receipts)}
        from .alerts import assess
        result['quality']=assess(result)
        return result

    def feedback(self, run_id, verdict, note=''):
        if not isinstance(verdict, str) or verdict not in {'correct', 'partial', 'incorrect', 'unreviewed'} or not isinstance(note, str) or len(note) > 2000:
            raise ValueError('请选择有效结论，备注最多 2000 字。')
        if self.run(run_id)['status'] != 'completed':
            raise ValueError('只能审核已完成的回答。')
        value = {'verdict': verdict, 'note': note, 'updated_at': datetime.now(timezone.utc).isoformat()}
        with self.connect() as db:
            db.execute('INSERT INTO run_reviews (run_id,human) VALUES (?,?) ON CONFLICT(run_id) DO UPDATE SET human=excluded.human', (run_id, json.dumps(value)))
        return self.run(run_id)

    def automatic(self, run_id, result):
        result={**result,'updated_at':datetime.now(timezone.utc).isoformat()}
        with self.connect() as db:
            if result.get('status') in {'completed','failed'}:
                db.execute('INSERT INTO review_attempts (run_id,data) VALUES (?,?)', (run_id,json.dumps(result)))
            db.execute('INSERT INTO run_reviews (run_id,automatic) VALUES (?,?) ON CONFLICT(run_id) DO UPDATE SET automatic=excluded.automatic', (run_id, json.dumps(result)))

    def dashboard(self, include_evaluations=True):
        with self.connect() as db:
            runs = [json.loads(r[0]) for r in db.execute("SELECT data FROM runs ORDER BY updated DESC")]
            evaluations = [json.loads(r[0]) for r in db.execute("SELECT data FROM evaluations ORDER BY created DESC LIMIT 10")] if include_evaluations else []
            attempts = [(r[0], json.loads(r[1])) for r in db.execute('SELECT run_id,data FROM review_attempts')]
            reviews = {r[0]: (json.loads(r[1]) if r[1] else None, json.loads(r[2]) if r[2] else None)
                       for r in db.execute('SELECT run_id,human,automatic FROM run_reviews')}
        for run in runs:
            run['human_review'], run['automatic_review'] = reviews.get(run['run_id'], (None, None))
        runs = [r for r in runs if not r.get("benchmark_case")
                and not re.fullmatch(r"harness_identity_[0-9a-f]{12}", r.get("session_id") or "")]
        production_ids = {r["run_id"] for r in runs}
        human = [r['human_review'] for r in runs if r['status'] == 'completed' and r['human_review'] and r['human_review']['verdict'] != 'unreviewed']
        automatic = [r['automatic_review'] for r in runs if r['automatic_review'] and r['automatic_review'].get('status') == 'completed']
        grounded = [r['faithfulness'] for r in automatic if r.get('faithfulness') is not None]
        review_tokens = [r['usage'].get('total_tokens') for run_id,r in attempts if run_id in production_ids and r.get('usage')]
        review_tokens = [v for v in review_tokens if v is not None]
        finished = [r for r in runs if r["status"] in {"completed", "failed", "interrupted"}]
        durations = sorted(r["latency_ms"] for r in finished)
        models = sum(r["model_calls"] for r in runs)
        reported = sum(r["reported_calls"] for r in runs)
        tools = sum(r["tool_calls"] for r in runs)
        retrievals = sum(r["retrieval_calls"] for r in runs)
        citations = sum(r["citations"] for r in runs)
        def total(key):
            values = [r["usage"][key] for r in runs if r["usage"][key] is not None]
            return sum(values) if values else None
        summary = {"runs": len(runs), "model_calls": models, "reported_calls": reported,
                   "retrieval_calls": retrievals,
                   "internal_retrieval_calls": sum(r.get("internal_retrieval_calls",0) for r in runs),
                   "usage_coverage": reported / models if models else None,
                   "usage": {k: total(k) for k in ("prompt_tokens", "completion_tokens", "total_tokens", "cache_hit_tokens", "reasoning_tokens")},
                   "success_rate": sum(r["status"] == "completed" for r in finished) / len(finished) if finished else None,
                   "tool_success_rate": 1 - sum(r["tool_failures"] for r in runs) / tools if tools else None,
                   "empty_retrieval_rate": sum(r["empty_retrievals"] for r in runs) / retrievals if retrievals else None,
                   "citation_validity": sum(r["valid_citations"] for r in runs) / citations if citations else None,
                   "p50_latency_ms": durations[(len(durations) - 1) // 2] if durations else None,
                   "p95_latency_ms": durations[max(0, math.ceil(len(durations) * .95) - 1)] if durations else None}
        completed_count = sum(r['status'] == 'completed' for r in runs)
        summary.update(human_accuracy=sum(r['verdict'] == 'correct' for r in human) / len(human) if human else None,
                       human_reviewed=len(human), human_review_coverage=len(human) / completed_count if completed_count else None,
                       automatic_reviewed=len(automatic), automatic_faithfulness=sum(grounded) / len(grounded) if grounded else None,
                       automatic_relevance=sum(r['relevance'] for r in automatic) / len(automatic) if automatic else None,
                       review_tokens=sum(review_tokens) if review_tokens else None)
        from .alerts import assess, report, POLICY
        automatic_summary,alerts,trends=report(runs)
        summary.update(automatic_summary)
        # Full answer/evidence is loaded on demand, keeping live polling small.
        compact = [{k:v for k,v in r.items() if k not in {'answer','evidence','tools','history','model_spans','designs','circuit_reviews','circuit_trace','support_checks'}} for r in runs[:100]]
        return {"summary": summary, "runs": compact, "evaluations": evaluations,
                "alerts":alerts[:100],"trends":trends,"policy":POLICY}
