"""Real guards for failures exposed by local deployment, using fake inference."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace
from unittest.mock import Mock
from eg_rag.quality import OnlineReviewer,local_specialist
from scripts.register_local_qwen import retire_adapter
from eg_rag.knowledge import Knowledge
from eg_rag.agent import run_query


class LocalRuntimeFlow(unittest.TestCase):
    def test_specialist_does_not_judge_itself_or_disable_deepseek(self):
        config={'provider':'local','model':'qwen2.5-1.5b-instruct'}
        self.assertTrue(local_specialist(config))
        self.assertFalse(local_specialist({'provider':'deepseek','model':'deepseek-flash'}))
        reviewer=object.__new__(OnlineReviewer)
        reviewer.monitor=SimpleNamespace(run=lambda i:{'status':'completed','answer':'fixture'},automatic=Mock())
        self.assertEqual(reviewer.submit('fixture',config)['status'],'not_sampled')
        self.assertIn('独立LLM',reviewer.monitor.automatic.call_args[0][1]['reason'])
        with self.assertRaises(ValueError):reviewer.submit('fixture',config,manual=True)

    def fixture(self,folder):
        (folder/'notes').mkdir()
        (folder/'notes/note.md').write_text('# I2C\n上升时间 tr=0.8473*R*C。',encoding='utf-8')
        (folder/'notes/noise.md').write_text('# Noise\n0 0 0 0 0 0 0 0 0 0 340 340',encoding='utf-8')
        path=folder/'fixture.json'
        path.write_text(json.dumps({'vault':'notes','database':'index.db','provider':'local'}))
        kb=Knowledge(path);kb.index();return kb

    def test_decimal_phrase_does_not_match_common_zero(self):
        with TemporaryDirectory() as tmp:
            kb=self.fixture(Path(tmp))
            hits=kb.search('0.8473',strategy='hybrid',limit=1)
            self.assertEqual(hits[0]['path'],'note.md')

    def test_failed_read_must_retry_or_remain_unverified(self):
        with TemporaryDirectory() as tmp:
            kb=self.fixture(Path(tmp));identifier=kb.search('0.8473')[0]['id']
            count=0
            def chat(messages,config):
                nonlocal count
                count+=1
                if count==1:return {'tool_calls':[{'id':'bad','function':{'name':'read_evidence','arguments':json.dumps({'chunk_id':identifier,'limit':1})}}]}
                return {'content':'未经核实的伪造结论'}
            result=run_query(kb,'请读取 I2C 资料',chat=chat)
            self.assertIn('尚未核实',result['answer'])
            self.assertNotIn('伪造结论',result['answer'])
            self.assertEqual(count,3)
            next_turn=run_query(kb,'你好',session_id=result['session_id'],chat=lambda m,c:{'content':'你好'})
            self.assertEqual(next_turn['answer'],'你好')


class LocalProfileMigration(unittest.TestCase):
    def test_retire_only_matching_local_service(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'fixture.json'
            remote = {'model': 'other', 'provider': 'deepseek', 'api_key': 'fixture'}
            old = {'model': 'eg-qwen-lora-v4', 'provider': 'local'}
            for active, current in [('default', remote), ('old', old)]:
                with self.subTest(active=active):
                    path.write_text(json.dumps({**current, 'active_model_profile': active,
                        'model_profiles': {'default': remote, 'old': old}, 'model_type_profiles': {'local': 'old'}}),
                        encoding='utf-8')
                    self.assertEqual(retire_adapter(path, 8767)['removed_profiles'], 1)
                    raw = json.loads(path.read_text(encoding='utf-8'))
                    base = raw['model_type_profiles']['local']
                    self.assertEqual(raw['model_profiles']['default'], remote)
                    self.assertEqual(raw['model_profiles'][base]['model'], 'qwen2.5-1.5b-instruct')
                    self.assertEqual(raw['active_model_profile'], 'default' if active == 'default' else base)
                    self.assertNotIn('old', raw['model_profiles'])
                    self.assertEqual(retire_adapter(path, 8767)['removed_profiles'], 0)


if __name__=='__main__':unittest.main()
