"""Real guards for failures exposed by local deployment, using fake inference."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from eg_rag.tools.knowledge import Knowledge
from eg_rag.agent import run_query


class LocalRuntimeFlow(unittest.TestCase):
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
            self.assertEqual(count,4)  # Failed lookup, draft and two bounded citation repairs.
            next_turn=run_query(kb,'你好',session_id=result['session_id'],chat=lambda m,c:{'content':'你好'})
            self.assertEqual(next_turn['answer'],'你好')


if __name__=='__main__':unittest.main()
