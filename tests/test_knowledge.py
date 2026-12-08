import json
import tempfile
import unittest
from pathlib import Path

from eg_rag.agent import ask, run_query
from eg_rag.tools.knowledge import Knowledge
from eg_rag.tools import execute_tool


class KnowledgeTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        self.vault = root / "vault"
        self.vault.mkdir()
        self.note = self.vault / "TMP117.md"
        self.note.write_text("# TMP117\n\n## 去耦电容\n电容为 0.1 µF，核对手册。", encoding="utf-8")
        config = root / "config.json"
        config.write_text(json.dumps({"vault": "vault", "database": "data/index.sqlite3",
                                      "exclude_dirs": ["模板"]}), encoding="utf-8")
        self.knowledge = Knowledge(config)
        self.knowledge.index()

    def test_chinese_evidence_and_stable_id(self):
        hit = self.knowledge.search("TMP117 去耦电容", part="TMP117")[0]
        self.assertEqual(hit["heading"], "去耦电容")
        self.assertIn("0.1 µF", hit["text"])
        self.assertEqual(self.knowledge.read(hit["id"])["line"], 3)
        self.assertEqual(self.knowledge.index()["updated"], 0)
        self.assertEqual(self.knowledge.search("去耦电容")[0]["id"], hit["id"])

    def test_updates_deletes_and_template_exclusion(self):
        old_id = self.knowledge.search("去耦电容")[0]["id"]
        self.note.write_text("# TMP117\n## 供电\n仅用于更新测试。", encoding="utf-8")
        (self.vault / "模板").mkdir()
        (self.vault / "模板/unused.md").write_text("不能被检索的模板", encoding="utf-8")
        self.knowledge.index()
        self.assertEqual(self.knowledge.search("去耦电容"), [])
        self.assertEqual(self.knowledge.search("不能被检索"), [])
        with self.assertRaises(ValueError):
            self.knowledge.read(old_id)
        self.note.unlink()
        self.assertEqual(self.knowledge.index()["deleted"], 1)
        self.assertEqual(self.knowledge.search("TMP117"), [])

    def test_exact_part_does_not_match_suffix(self):
        (self.vault / "LM358B.md").write_text("# LM358B\n供电测试", encoding="utf-8")
        self.knowledge.index()
        self.assertEqual(self.knowledge.search("供电", part="LM358"), [])
        self.assertEqual(len(self.knowledge.search("供电", part="LM358B")), 1)

    def test_failed_update_rolls_back_previous_index(self):
        before = self.knowledge.search("去耦电容")[0]["id"]
        self.note.write_text("# TMP117\n已修改", encoding="utf-8")
        (self.vault / "zzz.md").write_bytes(b"\xff\xfe\xff")
        with self.assertRaises(UnicodeError):
            self.knowledge.index()
        self.assertEqual(self.knowledge.read(before)["id"], before)

    def test_agent_tool_loop(self):
        count = 0
        def fake_chat(messages, config):
            nonlocal count
            count += 1
            if config.get('_claim_support'):
                data = json.loads(messages[-1]['content'])
                return {'content':json.dumps({'checks':[{'block':1,'verdict':'supported','span':'0.1 µF',
                       'quotes':[{'id':data['blocks'][0]['ids'][0], 'quote':'0.1 µF'}]}]})}
            if count == 1:
                return {"role": "assistant", "content": None, "tool_calls": [{
                    "id": "call_1", "type": "function", "function": {
                        "name": "search_knowledge", "arguments": json.dumps({"query": "去耦电容"})}}]}
            result = json.loads(messages[-1]["content"])
            self.assertEqual(messages[-1]["role"], "tool")
            return {"role": "assistant", "content": f'0.1 µF [{result[0]["id"]}]'}
        answer = ask(self.knowledge, "TMP117 电容", chat=fake_chat)
        self.assertEqual(count, 3)
        self.assertIn("0.1 µF", answer["answer"])
        self.assertTrue(answer["evidence"])

    def test_invalid_tool_arguments_are_rejected(self):
        for arguments in (["wrong"], {"query": "TMP117", "limit": True},
                          {"query": "TMP117", "part": []}, {"query": "TMP117", "extra": 1}):
            with self.subTest(arguments=arguments):
                with self.assertRaises(ValueError):
                    execute_tool(self.knowledge, "search_knowledge", arguments)

    def test_model_can_recover_from_invalid_tool_arguments(self):
        calls = 0
        def fake_chat(messages, config):
            nonlocal calls
            calls += 1
            if calls == 1:
                return {"role": "assistant", "tool_calls": [{"id": "invalid1", "function": {
                    "name": "search_knowledge", "arguments": '["wrong"]'}}]}
            self.assertIn("error", json.loads(messages[-1]["content"]))
            return {"role": "assistant", "content": "请核对具体封装。"}
        self.assertIn("封装", ask(self.knowledge, "TMP117", chat=fake_chat)["answer"])

    def test_query_records_evidence_for_review(self):
        def fake_chat(messages, config):
            if messages[-1]["role"] == "user":
                return {"tool_calls": [{"id": "query", "function": {"name": "search_knowledge", "arguments": '{"query":"TMP117 电容"}'}}]}
            return {"role": "assistant", "content": "模拟回答", "reasoning_content": "private mock metadata"}
        result = run_query(self.knowledge, "TMP117 电容", chat=fake_chat)
        trace = json.loads(Path(result["trace_path"]).read_text(encoding="utf-8"))
        self.assertEqual(trace["status"], "completed")
        self.assertEqual(trace["review_status"], "unreviewed")
        self.assertTrue(trace["events"][-1]["evidence"])
        self.assertNotIn("private mock metadata", json.dumps(trace))

    def test_failed_query_keeps_failure_record(self):
        def failing_chat(messages, config):
            raise ValueError("模拟服务故障")
        with self.assertRaises(ValueError):
            run_query(self.knowledge, "TMP117 电容", chat=failing_chat)
        traces = list((self.knowledge.database.parent / "runs").glob("*.json"))
        trace = json.loads(traces[0].read_text(encoding="utf-8"))
        self.assertEqual(trace["status"], "failed")
        self.assertEqual(trace["events"][-1]["error"], "模拟服务故障")


if __name__ == "__main__":
    unittest.main()
