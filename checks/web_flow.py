"""Local web routes, settings and citation persistence regression checks."""

import json
import io
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

from eg_rag.agent import conversation_history, run_query
from eg_rag.api.web import AgentHTTPServer, AgentHandler
from eg_rag.config.settings import Configuration
from eg_rag.tools.knowledge import Knowledge
from eg_rag.memory.conversations import Conversations


class WebFlow(unittest.TestCase):
    def test_selection_stream_releases_checked_conclusions_before_review_finishes(self):
        waiting, release = threading.Event(), threading.Event()
        (self.root / 'vault/运放.md').write_text(
            '# 低压运放选型\n慢速传感器信号放大应先核对输入共模和输出摆幅，输出摆幅与负载有关。\n'
            '慢速信号也要关注失调及其温漂。', encoding='utf8')
        self.knowledge.index()
        question = '3.3 V 电源下要放大慢速传感器信号，该怎样选择运放？'
        first = '先按信号范围筛选输入共模和输出摆幅，输出端要按实际负载核对。'
        second = '慢速测量还要比较失调和温漂。'
        payloads = []

        class Review(io.BytesIO):
            headers = {'Content-Type':'text/event-stream'}

            def __iter__(self):
                def packet(text, finish=None):
                    delta = {'content':text, 'reasoning_content':'private'}
                    return ('data: '+json.dumps({'choices':[{'delta':delta, 'finish_reason':finish}]})+'\n').encode()
                def check(answer, line):
                    return json.dumps({'block':1, 'verdict':'conditional', 'answer':answer,
                                       'quotes':[{'id':1, 'line':line}]}, ensure_ascii=False)
                prefix = '{"checks":['+check(first, 1)
                for piece in (prefix[:8], prefix[8:-3], prefix[-3:]):
                    yield packet(piece)
                    yield b'\n'
                waiting.set()
                release.wait(8)
                yield packet(','+check(second, 2)+']}', 'stop')
                yield b'\n'
                yield b'data: [DONE]\n'
                yield b'\n'

        def fake(request, **kwargs):
            payloads.append(json.loads(request.data))
            if len(payloads) == 1:
                draft = '在 3.3 V 电源下，选择运放要先看输入共模和输出摆幅。未核验草稿。'
                return io.BytesIO(json.dumps({'choices':[{'message':{'role':'assistant','content':draft}}]}).encode())
            return Review()

        with AgentHTTPServer(('127.0.0.1', 0), self.config_path) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            base = f'http://127.0.0.1:{server.server_port}'
            try:
                with patch('eg_rag.integrations.llm.urllib.request.urlopen', side_effect=fake), \
                     patch.object(server.service.reviewer, 'submit'):
                    req = urllib.request.Request(base+'/api/messages',
                        data=json.dumps({'question':question, 'session_id':'selection'}).encode(),
                        headers={'Content-Type':'application/json'})
                    with opener.open(req, timeout=5) as response:
                        job_id = json.load(response)['job_id']
                    self.assertTrue(waiting.wait(6))
                    self.assertTrue(payloads[-1]['stream'])
                    self.assertEqual(payloads[-1]['response_format']['type'], 'json_object')
                    self.assertIn('筛选顺序', payloads[-1]['messages'][0]['content'])
                    with opener.open(base+'/api/jobs/'+job_id+'/stream', timeout=6) as stream:
                        event = json.loads(stream.readline().decode().removeprefix('data: '))
                        self.assertEqual(event['status'], 'running')
                        self.assertRegex(event['preview'], '^'+first+r' \[[a-f0-9]{24}\]$')
                        release.set()
                        events = [json.loads(line.decode().removeprefix('data: '))
                                  for line in stream if line.startswith(b'data: ')]
                        self.assertEqual(events[-1]['status'], 'completed')
                    with opener.open(base+'/api/sessions/selection', timeout=5) as response:
                        answer = json.load(response)['messages'][-1]['content']
                    self.assertTrue(answer.startswith(event['preview']))
                    self.assertIn(second, answer)
                    self.assertNotRegex(answer, '未核验草稿|资料原文|private|慢速传感器信号放大应|checks|quotes')
                    self.assertEqual(len(payloads), 2)
            finally:
                release.set()
                server.shutdown()
                thread.join(timeout=3)

    def test_running_job_exposes_text_delta_before_history_is_finalized(self):
        waiting, release = threading.Event(), threading.Event()

        class Stream(io.BytesIO):
            headers = {'Content-Type': 'text/event-stream'}

            def __iter__(self):
                yield b'data: {"choices":[{"delta":{"reasoning_content":"internal","content":"first"}}]}\n'
                yield b'\n'
                waiting.set()
                release.wait(5)
                yield b'data: {"choices":[{"delta":{"content":" second"},"finish_reason":"stop"}]}\n'
                yield b'\n'
                yield b'data: [DONE]\n\n'
                yield b'\n'

        with AgentHTTPServer(('127.0.0.1', 0), self.config_path) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

            def request(path, body=None):
                req = urllib.request.Request(f'http://127.0.0.1:{server.server_port}' + path,
                    data=json.dumps(body).encode() if body else None, headers={'Content-Type': 'application/json'})
                with opener.open(req, timeout=5) as response:
                    return json.load(response)

            try:
                with patch('eg_rag.integrations.llm.urllib.request.urlopen', return_value=Stream()), \
                     patch.object(server.service.reviewer, 'submit'):
                    job = request('/api/messages', {'question': 'stream fixture', 'session_id': 'stream'})
                    self.assertTrue(waiting.wait(4))
                    address = '/api/jobs/' + job['job_id']
                    progress = request(address)
                    self.assertEqual(progress['status'], 'running')
                    self.assertEqual(progress['preview'], 'first')
                    stream_url = f'http://127.0.0.1:{server.server_port}' + address + '/stream'
                    with opener.open(stream_url, timeout=5) as stream:
                        self.assertIn('text/event-stream', stream.headers['Content-Type'])
                        first_event = json.loads(stream.readline().decode().removeprefix('data: '))
                        self.assertEqual(first_event['preview'], 'first')
                        release.set()
                        events = [json.loads(line.decode().removeprefix('data: '))
                                  for line in stream if line.startswith(b'data: ')]
                        self.assertEqual(events[-1]['status'], 'completed')
                    for _ in range(100):
                        if request(address)['status'] != 'running':
                            break
                        time.sleep(.02)
                    history = request('/api/sessions/stream')
                    self.assertEqual([item['content'] for item in history['messages']], ['stream fixture', 'first second'])
            finally:
                release.set()
                server.shutdown()
                thread.join(timeout=3)

    def test_rejected_post_consumes_bounded_body_before_response(self):
        import io
        handler=object.__new__(AgentHandler)
        handler.headers={'Content-Length':'2','Content-Type':'application/json'}
        handler.rfile=io.BytesIO(b'{}')
        timeouts=[]
        from types import SimpleNamespace
        handler.connection=SimpleNamespace(settimeout=timeouts.append)
        def rejected():
            self.assertEqual(handler.rfile.tell(),2)
            self.assertEqual(timeouts,[10])
            raise ValueError('request origin mismatch')
        handler.trusted=rejected
        replies=[]
        handler.send=lambda body,**kw:replies.append(kw['status'])
        handler.do_POST()
        self.assertEqual(replies,[400])

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        (self.root / "vault").mkdir()
        (self.root / "vault/TMP117.md").write_text("# TMP117\n## 去耦\n接入 0.1 µF 电容。", encoding="utf-8")
        self.config_path = self.root / "config.json"
        self.config_path.write_text(json.dumps({"vault": "vault", "database": "index.db", "provider": "deepseek",
                                                "api_base": "https://api.deepseek.com", "api_key": "simulated-secret",
                                                "model": "example-model"}), encoding="utf-8")
        self.knowledge = Knowledge(self.config_path)
        self.knowledge.index()

    def test_configuration_masks_and_preserves_secret(self):
        config = Configuration(self.config_path)
        public = config.public()
        self.assertNotIn("simulated-secret", json.dumps(public))
        config.save({"api_base": "https://api.deepseek.com/", "model": "another", "api_key": "", "thinking": "enabled"})
        self.assertEqual(config.read()["api_key"], "simulated-secret")
        self.assertEqual(config.read()["vault"], "vault")
        self.assertEqual(config.public()["model"], "another")

    def test_turn_evidence_and_session_title_survive_reload(self):
        first = self.knowledge.search("去耦")[0]
        def grounded(messages, config):
            if messages[-1]["role"] == "user":
                return {"tool_calls": [{"id": "lookup", "function": {"name": "search_knowledge", "arguments": '{"query":"TMP117 去耦"}'}}]}
            return {"content": f'第一轮 [{first["id"]}]'}
        run_query(self.knowledge, "TMP117 去耦", session_id="board", chat=grounded)
        run_query(self.knowledge, "继续讨论", session_id="board", chat=lambda m, c: {"content": "第二轮"})
        history = conversation_history(Knowledge(self.config_path), "board")
        self.assertEqual(history["messages"][1]["evidence"][0]["id"], first["id"])
        self.assertEqual(Conversations(self.knowledge).list()[0]["title"], "TMP117 去耦")

    def test_reading_history_does_not_reorder_sessions(self):
        run_query(self.knowledge, "初始问题", session_id="first", chat=lambda m, c: {"content": "答复"})
        run_query(self.knowledge, "最新问题", session_id="second", chat=lambda m, c: {"content": "答复"})
        conversation_history(self.knowledge, "first")
        self.assertEqual(Conversations(self.knowledge).list()[0]["session_id"], "second")

    def test_http_routes_job_history_document_and_boundary(self):
        with AgentHTTPServer(("127.0.0.1", 0), self.config_path) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            base = f"http://127.0.0.1:{server.server_port}"
            def request(path, body=None, origin=None):
                headers = {"Content-Type": "application/json"}
                if origin:
                    headers["Origin"] = origin
                query = urllib.request.Request(base + path, data=None if body is None else json.dumps(body).encode(), headers=headers)
                with opener.open(query, timeout=10) as response:
                    return response.read()
            try:
                self.assertIn(b"EG-RAG", request("/"))
                self.assertNotIn(b'workspace-select', request('/'))
                self.assertIn(b'monitor-button', request('/'))
                self.assertIn(b'/api/monitor', request('/monitor.js'))
                self.assertEqual(json.loads(request('/api/monitor'))['summary']['runs'], 0)
                monitored=json.loads(request('/api/monitor'))
                self.assertEqual(monitored['summary']['runs'],0)
                run_query(server.service.knowledge('default'),'fixture cleanup',session_id='delete-via-http',chat=lambda m,c:{'content':'fixture reply'})
                managed=json.loads(request('/api/sessions/manage',{'action':'delete','session_id':'delete-via-http','confirmed':True}))
                self.assertEqual(managed['changed'],['delete-via-http'])
                with self.assertRaises(urllib.error.HTTPError):
                    request('/api/sessions/manage',{'action':'cleanup'})
                cases = [{'query': 'TMP117', 'relevant': [{'path': 'TMP117.md', 'contains': '0.1'}]}]
                self.assertEqual(json.loads(request('/api/evaluation/cases', {'cases': cases}))['cases'], cases)
                self.assertEqual(json.loads(request('/api/evaluation/cases'))['cases'], cases)
                evaluation = json.loads(request('/api/evaluation/run', {'cases': cases, 'k': 5}))
                self.assertEqual(evaluation['metrics']['recall'], 1)
                bootstrap = json.loads(request("/api/bootstrap"))
                self.assertNotIn("simulated-secret", json.dumps(bootstrap))
                with patch("eg_rag.agent.conversation.api_chat", return_value={"role": "assistant", "content": "模拟答复"}):
                    # run_query's default callback is bound at definition time, so patch its transport dependency.
                    with patch("eg_rag.integrations.llm.urllib.request.urlopen") as opened:
                        import io
                        opened.return_value = io.BytesIO(json.dumps({"choices": [{"message": {"role": "assistant", "content": "模拟答复"}}]}).encode())
                        result = json.loads(request("/api/messages", {"question": "TMP117 去耦", "session_id": "web-board"}))
                        for _ in range(100):
                            job = json.loads(request("/api/jobs/" + result["job_id"]))
                            if job["status"] in {"completed", "failed"}:
                                break
                            time.sleep(0.03)
                        self.assertEqual(job["status"], "completed", job)
                history = json.loads(request("/api/sessions/web-board"))
                self.assertNotIn('design_conditions', bootstrap)
                for body in (None, {'action': 'forget', 'session_id': 'web-board'}):
                    with self.assertRaises(urllib.error.HTTPError) as error:
                        request('/api/design-conditions?session_id=web-board', body)
                    self.assertEqual(error.exception.code, 404)
                run_id = job['result']['run_id']
                recorded = json.loads(request('/api/monitor/runs/' + run_id))
                self.assertEqual(recorded['answer'], '模拟答复')
                feedback = json.loads(request('/api/monitor/feedback', {'run_id':run_id,'verdict':'partial','note':'缺少引用'}))
                self.assertEqual(feedback['human_review']['verdict'], 'partial')
                live = json.loads(request('/api/monitor'))
                self.assertEqual(live['summary']['human_accuracy'], 0)
                self.assertEqual(live['evaluations'], [])
                self.assertEqual(len(history["messages"]), 2)
                self.assertIn("evidence", history["messages"][1])
                document = json.loads(request("/api/document?path=TMP117.md"))
                self.assertIn("0.1", document["content"])
                with self.assertRaises(urllib.error.HTTPError):
                    request("/api/document?path=../config.json")
                with self.assertRaises(urllib.error.HTTPError):
                    request("/api/settings", {}, origin="https://untrusted.example")
            finally:
                server.shutdown()
                thread.join(timeout=3)
