"""Offline chunk retrieval evaluation against explicit relevance labels."""

import hashlib
import json
import math
import os
import time
from datetime import datetime, timezone
from uuid import uuid4
from contextlib import closing

from .runs import Monitor


class RetrievalEvaluation:
    def __init__(self, knowledge):
        self.knowledge = knowledge
        self.path = knowledge.config_directory / "runtime/evaluation-cases.json"
        self.monitor = Monitor(knowledge.config_directory / "runtime/observability.sqlite3")

    def cases(self):
        if self.path.exists():
            return json.loads(self.path.read_text(encoding="utf-8"))
        curated = self.knowledge.config_directory / 'benchmarks/electronics.json'
        if curated.exists():
            return json.loads(curated.read_text(encoding='utf-8'))
        # These are starter labels, not an independently reviewed benchmark.
        return [{"query": "TMP117 去耦电容", "part": "TMP117", "relevant": [
            {"path": "器件/TMP117.md", "contains": "0.1"}]},
            {"query": "I2C 上拉电阻", "relevant": [{"path": "电路模块/I2C上拉电阻.md", "contains": "上拉"}]}]

    @staticmethod
    def validate(cases):
        if not isinstance(cases, list) or not 1 <= len(cases) <= 100:
            raise ValueError("评测集需要 1 到 100 条用例。")
        for case in cases:
            if not isinstance(case, dict) or set(case) - {"query", "part", "relevant"}:
                raise ValueError("用例仅支持 query、part 和 relevant。")
            if not isinstance(case.get("query"), str) or not case["query"].strip() or len(case["query"]) > 2000:
                raise ValueError("每条用例需要有效的 query。")
            if not isinstance(case.get("part", ""), str):
                raise ValueError("part 必须是字符串。")
            relevant = case.get("relevant")
            if not isinstance(relevant, list) or not 1 <= len(relevant) <= 100:
                raise ValueError("relevant 需要列出至少一条正确片段标注。")
            for label in relevant:
                if not isinstance(label, dict) or set(label) - {"path", "contains", "heading"} or not isinstance(label.get("path"), str) or not label["path"]:
                    raise ValueError("相关片段需指定 path，可增加 contains 或 heading。")
                if any(not isinstance(value, str) for value in label.values()):
                    raise ValueError("片段标注的值必须为字符串。")
        return cases

    def save(self, cases):
        self.validate(cases)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(self.path.name + "." + uuid4().hex + ".tmp")
        temporary.write_text(json.dumps(cases, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, self.path)
        return {"cases": cases}

    def compare(self, cases, k=5):
        from ..tools.retrieval import STRATEGIES, settings
        self.validate(cases)
        self.knowledge.index()
        started = time.monotonic()
        self.knowledge.search(cases[0]['query'], limit=k, strategy='hybrid_rerank')
        warmup = round(time.monotonic() - started, 3)
        results = [self.run(cases, k, strategy=s) for s in STRATEGIES]
        if len({r['corpus_hash'] for r in results}) != 1:
            raise ValueError('对比期间知识库发生变更，请重新运行。')
        result = {**results[-1], 'id': uuid4().hex, 'created_at':datetime.now(timezone.utc).isoformat(), 'scope':'strategy_comparison',
                  'strategies': results, 'warmup_seconds':warmup, 'retrieval_config': settings(self.knowledge)}
        self.monitor.save_evaluation(result)
        return result

    def run(self, cases, k=5, strategy=None):
        self.validate(cases)
        if type(k) is not int or not 1 <= k <= 20:
            raise ValueError("k 必须为 1 到 20。")
        self.knowledge.index()
        with closing(self.knowledge.connect()) as db:
            chunks = [dict(row) for row in db.execute("SELECT id,path,heading,text FROM chunks")]
            corpus = hashlib.sha256(json.dumps([tuple(r) for r in db.execute("SELECT path,hash FROM documents ORDER BY path")]).encode()).hexdigest()
        rows = []
        for case in cases:
            gold = set()
            for label in case["relevant"]:
                matched = {c["id"] for c in chunks if c["path"] == label["path"] and
                           label.get("contains", "").casefold() in c["text"].casefold() and
                           label.get("heading", "").casefold() in c["heading"].casefold()}
                if not matched:
                    raise ValueError(f'标注未匹配当前知识库片段，请修正用例：{case["query"]}（{label["path"]}）')
                gold.update(matched)
            started = time.monotonic()
            kwargs = {'strategy': strategy} if strategy else {}
            hits = self.knowledge.search(case["query"], limit=k, part=case.get("part", ""), **kwargs)
            if any(hit.get('retrieval', {}).get('fallback') for hit in hits):
                raise ValueError('检索组件不可用，本轮发生降级，不能计入原策略的评测结果。')
            relevance = [hit["id"] in gold for hit in hits]
            found = sum(relevance)
            first = next((i + 1 for i, match in enumerate(relevance) if match), None)
            dcg = sum(int(match) / math.log2(i + 2) for i, match in enumerate(relevance))
            ideal = sum(1 / math.log2(i + 2) for i in range(min(k, len(gold))))
            rows.append({"query": case["query"], "gold_chunks": len(gold), "returned": len(hits),
                         "precision": found / k, "recall": found / len(gold), "hit_rate": int(found > 0),
                         "mrr": 1 / first if first else 0, "ndcg": dcg / ideal,
                         "latency_ms": round((time.monotonic() - started) * 1000, 2),
                         "hits": [{"id": h["id"], "path": h["path"], "heading": h["heading"],
                                   "relevant": h["id"] in gold} for h in hits]})
        result = {"id": uuid4().hex, "created_at": datetime.now(timezone.utc).isoformat(),
                  "scope": "retriever_only", "strategy": strategy or self.knowledge.config.get('retrieval_strategy','bm25'), "k": k, "cases": cases, "corpus_hash": corpus,
                  "metrics": {key: sum(row[key] for row in rows) / len(rows) for key in
                              ("precision", "recall", "hit_rate", "mrr", "ndcg", "latency_ms")}, "rows": rows}
        self.monitor.save_evaluation(result)
        return result
