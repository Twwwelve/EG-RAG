"""Exercise the real CLI and HTTP adapter against a local simulated provider."""

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class CliEndToEndTests(unittest.TestCase):
    def test_cli_search_read_answer_and_trace(self):
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append(payload)
                if len(requests) == 1:
                    message = {"role": "assistant", "content": None, "tool_calls": [{
                        "id": "search1", "type": "function", "function": {
                            "name": "search_knowledge",
                            "arguments": json.dumps({"query": "去耦电容", "part": "TMP117", "limit": 1})}}]}
                elif len(requests) == 2:
                    evidence = json.loads(payload["messages"][-1]["content"])[0]
                    message = {"role": "assistant", "content": None, "tool_calls": [{
                        "id": "read1", "type": "function", "function": {
                            "name": "read_evidence", "arguments": json.dumps({"chunk_id": evidence["id"]})}}]}
                elif len(requests) == 3:
                    evidence = json.loads(payload["messages"][-1]["content"])
                    message = {"role": "assistant", "content": f'模拟答复：资料列出的去耦电容为 0.1 µF [{evidence["id"]}]'}
                else:
                    review = json.loads(payload["messages"][-1]["content"])
                    identifier = review["blocks"][0]["ids"][0]
                    message = {"role":"assistant", "content":json.dumps({"checks":[{"block":1, "verdict":"supported", "span":"资料列出的去耦电容为 0.1 µF",
                               "quotes":[{"id":identifier, "quote":"去耦电容 0.1 µF"}]}]})}
                body = json.dumps({"choices": [{"message": message}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with tempfile.TemporaryDirectory() as directory:
                    config = json.loads((ROOT / "config.example.json").read_text(encoding="utf-8"))
                    # This CLI contract check must not download models based on local preferences.
                    config["retrieval_strategy"] = "bm25"
                    config["vault"] = "notes"
                    notes = Path(directory) / "notes"
                    notes.mkdir()
                    (notes / "TMP117.md").write_text("# TMP117\n去耦电容 0.1 µF", encoding="utf-8")
                    config["database"] = str(Path(directory) / "index.sqlite3")
                    config_path = Path(directory) / "config.json"
                    config_path.write_text(json.dumps(config), encoding="utf-8")
                    env = dict(os.environ, PYTHONPATH=str(ROOT), DEEPSEEK_API_KEY="simulated-key",
                               DEEPSEEK_API_BASE=f"http://127.0.0.1:{server.server_port}",
                               NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
                    result = subprocess.run([sys.executable, "-m", "eg_rag", "--config", str(config_path),
                                             "ask", "TMP117 去耦电容如何连接？"],
                                            cwd=directory, env=env, capture_output=True, encoding="utf-8", timeout=20)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    output = json.loads(result.stdout)
                    self.assertIn("0.1 µF", output["answer"])
                    self.assertEqual(len(requests), 4)
                    self.assertNotIn('tools', requests[-1])
                    trace = json.loads(Path(output["trace_path"]).read_text(encoding="utf-8"))
                    self.assertEqual(trace["status"], "completed")
                    self.assertEqual(len([event for event in trace["events"] if event["kind"] == "tool_result"]), 2)
            finally:
                server.shutdown()
                thread.join(timeout=3)
