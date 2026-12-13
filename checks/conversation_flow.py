"""Regression checks for persisted conversations; run with unittest discovery."""

import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from eg_rag.agent import conversation_history, resume_query, run_query
from eg_rag.tools.knowledge import Knowledge
from eg_rag.memory.conversations import Conversations
from eg_rag.integrations.llm import api_chat


ROOT = Path(__file__).resolve().parents[1]


class ConversationFlow(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        (self.root / "vault").mkdir()
        (self.root / "vault/TMP117.md").write_text("# TMP117\n## 去耦\n使用 0.1 µF 电容。", encoding="utf-8")
        self.config_path = self.root / "config.json"
        self.config = {"vault": "vault", "database": "knowledge.sqlite3", "provider": "deepseek",
                       "api_base": "https://api.deepseek.com", "model": "example-model", "api_key": "",
                       "api_key_env": "DEEPSEEK_API_KEY", "api_base_env": "DEEPSEEK_API_BASE"}
        self.config_path.write_text(json.dumps(self.config), encoding="utf-8")
        self.kb = Knowledge(self.config_path)
        self.kb.index()

    def test_new_connection_keeps_previous_turn(self):
        run_query(self.kb, "我的供电为 3.3 V", session_id="board", chat=lambda m, c: {"content": "已记下供电。"})
        def follow_up(messages, config):
            self.assertIn("我的供电为 3.3 V", [m.get("content") for m in messages if m["role"] == "user"])
            return {"content": "供电为 3.3 V。"}
        output = run_query(Knowledge(self.config_path), "供电是多少？", session_id="board", chat=follow_up)
        self.assertEqual(output["session_id"], "board")
        history = conversation_history(self.kb, "board")
        self.assertEqual(history["status"], "completed")
        self.assertEqual(len(history["messages"]), 4)

    def test_sessions_are_isolated(self):
        run_query(self.kb, "项目A", session_id="board-a", chat=lambda m, c: {"content": "A"})
        def separate(messages, config):
            self.assertNotIn("项目A", str(messages))
            return {"content": "B"}
        run_query(self.kb, "项目B", session_id="board-b", chat=separate)
        self.assertEqual(len(Conversations(self.kb).list()), 2)

    def test_resume_preserves_tool_results_and_does_not_duplicate_question(self):
        calls = 0
        def interrupted(messages, config):
            nonlocal calls
            calls += 1
            if calls == 1:
                return {"tool_calls": [{"id": "lookup", "function": {
                    "name": "search_knowledge", "arguments": '{"query":"去耦"}'}}]}
            raise ValueError("模拟 API 中断")
        with self.assertRaisesRegex(ValueError, "中断"):
            run_query(self.kb, "TMP117 去耦", session_id="resume-board", chat=interrupted)
        self.assertEqual(conversation_history(self.kb, "resume-board")["next_steps"], ["model"])
        with self.assertRaisesRegex(ValueError, "未完成"):
            run_query(self.kb, "不能覆盖旧任务", session_id="resume-board", chat=interrupted)
        def recovered(messages, config):
            if config.get('_claim_support'):
                source = json.loads(messages[-1]['content'])['blocks'][0]['ids'][0]
                return {'content':json.dumps({'checks':[{'block':1, 'verdict':'supported', 'span':'笔记列出 0.1 µF。',
                       'quotes':[{'id':source, 'quote':'0.1 µF'}]}]})}
            self.assertEqual(messages[-1]["role"], "tool")
            self.assertIn("0.1", messages[-1]["content"])
            source = json.loads(messages[-1]['content'])[0]['id']
            return {"content": f"笔记列出 0.1 µF。[{source}]"}
        with patch.object(self.kb, "search", side_effect=AssertionError("已完成节点不应重跑")):
            resume_query(self.kb, "resume-board", chat=recovered)
        users = [m for m in conversation_history(self.kb, "resume-board")["messages"] if m["role"] == "user"]
        self.assertEqual(len(users), 1)
        with self.assertRaisesRegex(ValueError, "没有待恢复"):
            resume_query(self.kb, "resume-board", chat=recovered)

    def test_session_lock_and_invalid_id(self):
        store = Conversations(self.kb)
        with store.open("locked", create=True):
            with self.assertRaisesRegex(ValueError, "另一个进程"):
                with store.open("locked"):
                    pass
        with self.assertRaises(ValueError):
            run_query(self.kb, "问题", session_id="../outside", chat=lambda m, c: {"content": "never"})

    def test_config_file_key_and_environment_override(self):
        self.config["api_key"] = "file-key"
        for environment, expected in [({}, "file-key"), ({"DEEPSEEK_API_KEY": "env-key"}, "env-key")]:
            with self.subTest(environment=bool(environment)), patch.dict(os.environ, environment, clear=True):
                body = io.BytesIO(json.dumps({"choices": [{"message": {"role": "assistant", "content": "ok"}}]}).encode())
                with patch("eg_rag.integrations.llm.urllib.request.urlopen", return_value=body) as opened:
                    api_chat([], self.config)
                    self.assertEqual(opened.call_args.args[0].get_header("Authorization"), "Bearer " + expected)

    def test_thinking_metadata_survives_checkpoint_but_is_hidden_from_history(self):
        run_query(self.kb, "问题", session_id="metadata", chat=lambda m, c: {
            "content": "可见答复", "reasoning_content": "mock protocol field"})
        def next_turn(messages, config):
            self.assertEqual([m for m in messages if m["role"] == "assistant"][0]["reasoning_content"], "mock protocol field")
            return {"content": "继续答复"}
        run_query(self.kb, "继续", session_id="metadata", chat=next_turn)
        self.assertNotIn("mock protocol field", json.dumps(conversation_history(self.kb, "metadata")))

    def test_cli_persists_across_processes_and_chat_reuses_session(self):
        requests = []
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append(data)
                users = [m["content"] for m in data["messages"] if m["role"] == "user"]
                content = "模拟收到" if len(users) == 1 else "模拟记得供电为 3.3 V"
                body = json.dumps({"choices": [{"message": {"role": "assistant", "content": content}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                env = dict(os.environ, PYTHONPATH=str(ROOT), DEEPSEEK_API_KEY="simulated",
                           DEEPSEEK_API_BASE=f"http://127.0.0.1:{server.server_port}",
                           NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
                def command(*args, input=None):
                    result = subprocess.run([sys.executable, "-m", "eg_rag", "--config", str(self.config_path), *args],
                                            cwd=self.root, env=env, input=input, encoding="utf-8", capture_output=True, timeout=30)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    return result.stdout
                command("ask", "我的供电为 3.3 V", "--session", "process-board")
                second = json.loads(command("ask", "供电是多少？", "--session", "process-board"))
                self.assertIn("3.3 V", second["answer"])
                self.assertEqual(len(json.loads(command("history", "--session", "process-board"))["messages"]), 4)
                console = command("chat", "--session", "process-board", input="继续说明\n/history\n/exit\n")
                self.assertIn("3.3 V", console)
                self.assertEqual(len(requests), 3)
                self.assertEqual([m["content"] for m in requests[-1]["messages"] if m["role"] == "user"][-1], "继续说明")
                self.assertEqual(len(json.loads(command("history", "--session", "process-board"))["messages"]), 6)
            finally:
                server.shutdown()
                thread.join(timeout=3)
