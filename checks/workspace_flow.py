"""Shared knowledge, project folders and reasoning parameter checks."""

import io
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from eg_rag.agent import run_query
from eg_rag.api.service import AgentService
from eg_rag.config.settings import Configuration
from eg_rag.integrations.llm import api_chat
from eg_rag.tools.knowledge import Knowledge
from eg_rag.tools.project_files import ProjectFiles
from eg_rag.tools import execute_tool


class WorkspaceFlow(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        (self.root / 'vault').mkdir()
        (self.root / 'vault/器件.md').write_text('# TMP117\n共享器件知识', encoding='utf-8')
        self.folder = self.root / 'design'
        self.folder.mkdir()
        self.path = self.root / 'config.json'
        self.path.write_text(json.dumps({'vault': 'vault', 'database': 'runtime/index.db', 'provider': 'deepseek',
                                        'api_base': 'https://api.deepseek.com', 'api_key': 'simulated-key',
                                        'model': 'example-model', 'thinking': 'disabled'}), encoding='utf-8')
        self.service = AgentService(self.path)
        self.addCleanup(self.service.executor.shutdown, wait=True)

    def test_create_and_restore_project_selection(self):
        self.assertEqual(self.service.bootstrap()['workspace']['id'], 'default')
        project = self.service.workspaces.create('传感器设计', str(self.folder))
        self.assertEqual(Path(project['directory']), self.folder)
        reloaded = AgentService(self.path)
        try:
            data = reloaded.bootstrap()
            self.assertEqual(data['workspace']['name'], '传感器设计')
            self.assertEqual(len(data['workspaces']), 2)
            self.assertEqual(Path(data['knowledge']['vault']), self.root / 'vault')
        finally:
            reloaded.executor.shutdown()

    def test_projects_share_knowledge_and_keep_conversations_separate(self):
        project = self.service.workspaces.create('独立项目', str(self.folder))
        first = self.service.knowledge('default')
        second = self.service.knowledge(project['id'])
        first.index()
        second.index()
        run_query(first, '普通提问', session_id='same-id', chat=lambda m, c: {'content': '普通答复'})
        run_query(second, '项目提问', session_id='same-id', chat=lambda m, c: {'content': '项目答复'})
        self.assertEqual(self.service.history('same-id', 'default')['messages'][0]['content'], '普通提问')
        self.assertEqual(self.service.history('same-id', project['id'])['messages'][0]['content'], '项目提问')
        self.assertTrue(second.search('TMP117'))
        self.assertEqual(first.database, second.database)
        self.assertEqual(first.vault, second.vault)
        self.assertEqual(second.config['project_directory'], str(self.folder))

    def test_existing_folder_is_bound_without_rewriting_contents(self):
        original = self.folder / 'original.md'
        original.write_text('已有设计', encoding='utf-8')
        project = self.service.workspaces.create('已有项目', str(self.folder))
        self.assertEqual(Path(project['directory']), self.folder)
        self.assertEqual(original.read_text(encoding='utf-8'), '已有设计')
        with self.assertRaises(ValueError):
            self.service.workspaces.create('重复', str(self.folder))
        with self.assertRaises(ValueError):
            self.service.workspaces.create('无效', str(self.root / 'missing'))
        with self.assertRaises(ValueError):
            self.service.workspaces.create('未绑定', '')

    def test_inflight_query_keeps_original_project_after_switch(self):
        project = self.service.workspaces.create('设计项目', str(self.folder))
        entered = threading.Event()
        release = threading.Event()
        seen = []
        def query(knowledge, question, **kwargs):
            seen.append(knowledge.config['project_directory'])
            entered.set()
            release.wait(5)
            return {'answer': '模拟答复', 'evidence': []}
        with patch('eg_rag.api.service.run_query', side_effect=query):
            job = self.service.submit('写设计说明', session_id='pending', workspace_id=project['id'])
            self.assertTrue(entered.wait(5))
            try:
                self.service.workspaces.select('default')
                self.assertEqual(seen, [str(self.folder)])
                self.assertEqual(self.service.bootstrap('default')['active_jobs'], [])
                self.assertEqual(self.service.job(job['job_id'])['workspace_id'], project['id'])
            finally:
                release.set()

    def test_reasoning_is_always_enabled_and_strength_is_sent(self):
        settings = Configuration(self.path)
        for effort in ('low', 'high', 'max'):
            with self.subTest(effort=effort), patch.dict(os.environ, {}, clear=True):
                settings.save({'reasoning_effort': effort})
                response = io.BytesIO(json.dumps({'choices': [{'message': {'role': 'assistant', 'content': 'ok'}}]}).encode())
                with patch('eg_rag.integrations.llm.urllib.request.urlopen', return_value=response) as opened:
                    api_chat([], settings.read())
                    payload = json.loads(opened.call_args.args[0].data)
                    self.assertEqual(payload['reasoning_effort'], effort)
                    self.assertEqual(payload['thinking'], {'type': 'enabled'})
                self.assertEqual(settings.public()['reasoning_effort'], effort)
        with self.assertRaises(ValueError):
            settings.save({'reasoning_effort': 'invalid'})
        self.assertEqual(settings.read()['api_key'], 'simulated-key')

    def test_invalid_project_request_does_not_fall_back(self):
        with self.assertRaises(ValueError):
            self.service.bootstrap('missing')
        with self.assertRaises(ValueError):
            self.service.workspaces.select(None)
        self.assertFalse((self.root / 'runtime/workspaces.json').exists())

    def test_project_file_tools_and_conflict_detection(self):
        project = self.service.workspaces.create('设计项目', str(self.folder))
        knowledge = self.service.knowledge(project['id'])
        result = execute_tool(knowledge, 'write_project_file', {'path': 'notes/design.md', 'content': '电路设计说明'})
        self.assertEqual(result['status'], 'created')
        read = execute_tool(knowledge, 'read_project_file', {'path': 'notes/design.md'})
        self.assertEqual(read['content'], '电路设计说明')
        files = ProjectFiles(knowledge)
        with self.assertRaises(ValueError):
            files.write('notes/design.md', '覆盖内容')
        files.write('notes/design.md', '修订', expected_sha256=read['sha256'])
        with self.assertRaises(ValueError):
            files.write('notes/design.md', '过时修订', expected_sha256=read['sha256'])
        with self.assertRaises(ValueError):
            files.write('../outside.md', '越界')
        self.assertFalse((self.root / 'outside.md').exists())
        with self.assertRaises(ValueError):
            ProjectFiles(self.service.knowledge('default'))

    def test_graph_delivers_file_tool_result_and_keeps_scope(self):
        project = self.service.workspaces.create('设计项目', str(self.folder))
        knowledge = self.service.knowledge(project['id'])
        knowledge.index()
        calls = 0
        def chat(messages, config):
            nonlocal calls
            calls += 1
            self.assertTrue(any(str(self.folder) in message.get('content', '') for message in messages))
            if calls == 1:
                return {'tool_calls': [{'id': 'write1', 'function': {'name': 'write_project_file',
                        'arguments': json.dumps({'path': 'result.md', 'content': '生成的设计记录'})}}]}
            result = json.loads(messages[-1]['content'])
            self.assertEqual(result['status'], 'created')
            return {'content': '已写入 result.md'}
        run_query(knowledge, '请创建设计记录', session_id='file-task', chat=chat)
        self.assertEqual((self.folder / 'result.md').read_text(encoding='utf-8'), '生成的设计记录')

    def test_legacy_registry_and_history_are_preserved(self):
        legacy = self.root / 'legacy-vault'
        legacy.mkdir()
        (legacy / 'original.md').write_text('旧资料', encoding='utf-8')
        old_database = self.root / 'old/index.db'
        old_conversations = self.root / 'old/conversations.db'
        old = Knowledge(self.path, overrides={'vault': str(legacy), 'database': str(old_database),
                                             'conversation_database': str(old_conversations)})
        old.index()
        run_query(old, '历史提问', session_id='legacy-thread', chat=lambda m, c: {'content': '历史答复'})
        registry = {'version': 1, 'active_workspace': 'legacy-project', 'workspaces': [
            {'id': 'legacy-project', 'name': '旧工作区', 'vault': str(legacy),
             'database': str(old_database), 'conversation_database': str(old_conversations)}]}
        self.service.workspaces.path.parent.mkdir(exist_ok=True)
        self.service.workspaces.path.write_text(json.dumps(registry), encoding='utf-8')
        data = self.service.bootstrap()
        self.assertEqual(data['workspace']['id'], 'legacy-project')
        self.assertEqual(len(data['sessions']), 1)
        history = self.service.history('legacy-thread', 'legacy-project')
        self.assertEqual(history['messages'][1]['content'], '历史答复')
        self.assertEqual((legacy / 'original.md').read_text(encoding='utf-8'), '旧资料')
        self.assertEqual(self.service.knowledge('legacy-project').vault, self.root / 'vault')
