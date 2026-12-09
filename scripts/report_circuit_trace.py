"""Rebuild monitor details and export live results without calling a model."""
import argparse
import json
import sys
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from eg_rag.monitoring.runs import Monitor


def read_batch(folder, cases, monitor):
    rows = [json.loads(line) for line in (folder / "cases.jsonl").read_text(encoding="utf-8").splitlines()]
    if [r["case"] for r in rows] != [c["id"] for c in cases]:
        raise ValueError("本批题目尚未全部完成，或题号与参考集不同。")
    reports = []
    for case, row in zip(cases, rows):
        log = json.loads((folder / "runs" / (row["run_id"] + ".json")).read_text(encoding="utf-8"))
        if log["question"] != case["question"] or log["status"] not in {"failed", "completed"}:
            raise ValueError("题目或终态不匹配。")
        monitor.record_run({**log, "benchmark_case": case["id"]})
        data = monitor.run(log["run_id"])
        trace = data["circuit_trace"]
        steps = [s for t in trace for s in t["steps"]]
        searches = [s for s in steps if s["name"] == "search_knowledge"]
        verified = [s for s in steps if s.get("accepted") and s.get("method") == case.get("method")]
        matched = any({p["field"]: p["value"] for p in s["inputs"]} == case.get("inputs") for s in verified)
        reports.append({**case, "run_id": log["run_id"], "status": data["status"], "searches": len(searches),
                        "target_hit": any(h["path"] == case["source"] for s in searches for h in s["hits"]),
                        "matched_inputs": matched if case.get("method") else None, "rounds": trace,
                        "latency_s": round(data["latency_ms"] / 1000, 3), "usage": data["usage"], "stage_usage":data["stage_usage"],
                        "reported_calls": data["reported_calls"], "attempted_calls": sum(t["round"] > 0 for t in trace),
                        "tool_calls": data["tool_calls"], "tool_failures": data["tool_failures"],
                        "support_checks": [e for e in log['events'] if e['kind']=='claim_support'],
                        "answer": data["answer"], "error": data.get("error")})
    return reports


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batches", type=Path, nargs="+", help="本次实测生成的目录")
    parser.add_argument("--cases", type=Path, default=ROOT/"checks/cases/circuit_trace_cases.json")
    args = parser.parse_args()
    cases = json.loads(args.cases.read_text(encoding="utf-8"))
    root = (ROOT / "runtime/circuit-traces").resolve()
    for folder in args.batches:
        folder = folder.resolve()
        if folder.parent != root:
            parser.error("请选择 runtime/circuit-traces 下的本批次目录")
        rows = read_batch(folder, cases, Monitor(folder / "runtime/observability.sqlite3"))
        (folder / "report.json").write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")
        lines = [f"# {folder.name} 电路问答实测", ""]
        for row in rows:
            lines += [f"## {row['id']}　{row['question']}", "", "参考判据　" + row["reference"], "",
                      f"运行 ID　{row['run_id']}　｜　{row['latency_s']} 秒　｜　已报告 {row['usage']['total_tokens']} tokens", ""]
            for turn in row["rounds"]:
                label = f"模型第 {turn['round']} 轮" if turn["round"] else "编排预检"
                lines += [f"### {label}", ""]
                if not turn["steps"]:
                    lines += ["本轮未执行知识库检索、回读或电路核查。", ""]
                for step in turn["steps"]:
                    if step["name"] == "review_circuit_claim":
                        lines += ["工具核查", "", "```json", json.dumps(step, indent=2, ensure_ascii=False), "```", ""]
                    else:
                        lines += [f"- {step['name']}　{step['query'] or step['chunk_id'] or ''}　型号 {step['part'] or '不限'}　命中 {len(step['hits'])} 段"]
                        for hit in step["hits"]:
                            lines += [f"  - {hit['path']}　{hit['heading']}　`{hit['id']}`　{hit['excerpt'].replace(chr(10), ' ')}"]
                        if step.get("error"):
                            lines += ["  - " + step["error"]]
                        lines += [""]
            for check in row["support_checks"]:
                outcome = "通过" if check['passed'] else "发现待核实项"
                if 'retained' in check:
                    outcome = f"本阶段保留 {len(check['retained'])} 条结论"
                lines += ["### 交付前原文核验", "", check['draft'], "", outcome, ""]
                for finding in check['findings']:
                    label = finding.get('verdict') or finding.get('need')
                    detail = finding.get('reason') or finding.get('missing') or finding.get('text', '')
                    lines += [f"- {label} · {detail}"]
                if check['error']:
                    lines += [check['error']]
                lines += [""]
            lines += ["### 最终交付", "", row["answer"] or row["error"] or "无回答", ""]
        (folder / "report.md").write_text("\n".join(lines), encoding="utf-8")
        print(json.dumps({"batch": folder.name, "target_hits": sum(r["target_hit"] for r in rows),
                          "matched_calculations": sum(bool(r["matched_inputs"]) for r in rows),
                          "observed_tokens": sum(r["usage"]["total_tokens"] or 0 for r in rows),
                          "reported_calls": sum(r["reported_calls"] for r in rows),
                          "attempted_calls": sum(r["attempted_calls"] for r in rows),
                          "median_s": median(r["latency_s"] for r in rows),
                          "tool_calls": sum(r["tool_calls"] for r in rows),
                          "tool_failures": sum(r["tool_failures"] for r in rows)}))


if __name__ == "__main__":
    main()
