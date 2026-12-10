import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from eg_rag.agent import ask, api_chat
from eg_rag.integrations.llm import api_chat as transport


ROOT = Path(__file__).resolve().parents[1]


def response(message):
    return io.BytesIO(json.dumps({"choices": [{"message": message}]}).encode())


class DeepSeekTests(unittest.TestCase):
    def setUp(self):
        self.config = json.loads((ROOT / "config.example.json").read_text(encoding="utf-8"))

    @patch.dict(os.environ, {"DEEPSEEK_API_KEY":"fixture"}, clear=True)
    def test_truncated_verifier_retry_reserves_output_for_json(self):
        with patch("eg_rag.integrations.llm.urllib.request.urlopen") as opened:
            opened.return_value = response({"role":"assistant","content":"{}"})
            transport([], {**self.config, "_claim_support":True, "_short_verification":True})
            payload = json.loads(opened.call_args.args[0].data)
            self.assertEqual(payload['thinking'], {'type':'disabled'})
            self.assertEqual(payload['response_format'], {'type':'json_object'})
            self.assertNotIn('tools',payload)

    @patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-key"}, clear=True)
    def test_reserved_answer_turn_sends_no_tool_schema(self):
        with patch("eg_rag.integrations.llm.urllib.request.urlopen") as opened:
            opened.return_value = response({"role":"assistant", "content":"4.98 kHz"})
            transport([], {**self.config, "_final_answer":True}, tool_schemas=[{"type":"function"}])
            payload = json.loads(opened.call_args.args[0].data)
            self.assertNotIn("tools", payload)
            self.assertNotIn("tool_choice", payload)

    @patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-key"}, clear=True)
    def test_default_deepseek_request(self):
        with patch("eg_rag.integrations.llm.urllib.request.urlopen") as opened:
            opened.return_value = response({"role": "assistant", "content": "test reply"})
            self.assertEqual(api_chat([], self.config)["content"], "test reply")
            request = opened.call_args.args[0]
            body = json.loads(request.data)
            self.assertEqual(request.full_url, "https://api.deepseek.com/chat/completions")
            self.assertEqual(request.get_header("Authorization"), "Bearer test-key")
            self.assertEqual(body["model"], self.config["model"])
            self.assertEqual(body["thinking"], {"type": "enabled"})
            self.assertEqual({t['function']['name'] for t in body['tools']},
                             {'search_knowledge', 'read_evidence', 'read_url'})
            self.assertIs(api_chat, transport)

    @patch.dict(os.environ, {}, clear=True)
    def test_missing_key_fails_before_request(self):
        with patch("eg_rag.integrations.llm.urllib.request.urlopen") as opened:
            with self.assertRaisesRegex(ValueError, "DEEPSEEK_API_KEY"):
                api_chat([], self.config)
            opened.assert_not_called()

    @patch.dict(os.environ, {"LEGACY_BASE": "https://example.test/v1/", "LEGACY_KEY": "test",
                            "LEGACY_MODEL": "custom"}, clear=True)
    def test_old_config_and_env_overrides(self):
        config = {"api_base_env": "LEGACY_BASE", "api_key_env": "LEGACY_KEY", "model_env": "LEGACY_MODEL"}
        with patch("eg_rag.integrations.llm.urllib.request.urlopen") as opened:
            opened.return_value = response({"role": "assistant", "content": "ok"})
            api_chat([], config)
            request = opened.call_args.args[0]
            self.assertEqual(request.full_url, "https://example.test/v1/chat/completions")
            self.assertNotIn("thinking", json.loads(request.data))

    @patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-key"}, clear=True)
    def test_tool_turn_preserves_provider_metadata(self):
        self.config["thinking"] = "enabled"
        hit = {"id": "a"*24, "text": "0.1 µF", "path": "TMP117.md"}
        knowledge = SimpleNamespace(config=self.config, search=lambda *args, **kwargs: [hit])
        first = {"role": "assistant", "content": None, "reasoning_content": "mock metadata",
                 "tool_calls": [{"id": "call1", "type": "function", "function": {
                     "name": "search_knowledge", "arguments": '{"query":"TMP117"}'}}]}
        with patch("eg_rag.integrations.llm.urllib.request.urlopen") as opened:
            verdict = {"checks":[{"block":1, "verdict":"supported", "span":"0.1 µF", "quotes":[{"id":hit["id"], "line":1}]}]}
            opened.side_effect = [response(first), response({"role": "assistant", "content": f'0.1 µF [{hit["id"]}]'}),
                                  response({"role":"assistant", "content":json.dumps(verdict)})]
            result = ask(knowledge, "TMP117 电容？")
            second_request = json.loads(opened.call_args_list[1].args[0].data)
            self.assertEqual(second_request["messages"][-2]["reasoning_content"], "mock metadata")
            self.assertEqual(second_request["messages"][-1]["tool_call_id"], "call1")
            self.assertIn(hit['id'], result["answer"])

    @patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-key"}, clear=True)
    def test_auth_error_is_readable(self):
        error = urllib.error.HTTPError("https://api.deepseek.com", 401, "failure", {}, None)
        with patch("eg_rag.integrations.llm.urllib.request.urlopen", side_effect=error):
            with self.assertRaisesRegex(ValueError, "HTTP 401") as caught:
                api_chat([], self.config)
            self.assertNotIn("test-key", str(caught.exception))

    @patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-key"}, clear=True)
    def test_temporary_error_retries(self):
        error = urllib.error.HTTPError("https://api.deepseek.com", 503, "temporary", {}, None)
        with patch("eg_rag.integrations.llm.time.sleep") as sleep:
            with patch("eg_rag.integrations.llm.urllib.request.urlopen") as opened:
                opened.side_effect = [error, response({"role": "assistant", "content": "ok"})]
                self.assertEqual(api_chat([], self.config)["content"], "ok")
                self.assertEqual(opened.call_count, 2)
                sleep.assert_called_once_with(1)

    @patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-key"}, clear=True)
    def test_temporary_error_stops_after_three_attempts(self):
        errors = [urllib.error.HTTPError("https://api.deepseek.com", 429, "busy", {}, None) for _ in range(3)]
        with patch("eg_rag.integrations.llm.time.sleep") as sleep:
            with patch("eg_rag.integrations.llm.urllib.request.urlopen", side_effect=errors) as opened:
                with self.assertRaisesRegex(ValueError, "HTTP 429"):
                    api_chat([], self.config)
                self.assertEqual(opened.call_count, 3)
                self.assertEqual(sleep.call_count, 2)

    def test_cli_from_external_working_directory(self):
        env = dict(os.environ, PYTHONPATH=str(ROOT))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'notes').mkdir()
            (root / 'notes/TMP117.md').write_text('# TMP117\n去耦电容 0.1 µF', encoding='utf-8')
            path = root / 'fixture.json'
            path.write_text(json.dumps({'vault': 'notes', 'database': 'index.db'}), encoding='utf-8')
            result = subprocess.run([sys.executable, "-m", "eg_rag", "--config", str(path), "search", "去耦电容", "--part", "TMP117", "--limit", "1"],
                                    cwd=directory, env=env, capture_output=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("0.1 µF", json.loads(result.stdout)[0]["text"])


if __name__ == "__main__":
    unittest.main()
