"""Routing, provider usage, persistence and labelled retrieval regression checks."""

import io
import json
import math
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from eg_rag.agent import run_query, conversation_history
from eg_rag.monitoring.retrieval import RetrievalEvaluation
from eg_rag.integrations.llm import api_chat
from eg_rag.tools.knowledge import Knowledge
from eg_rag.monitoring.runs import Monitor, circuit_trace, normalize_usage


class ObservabilityFlow(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        (self.root / 'vault').mkdir()
        (self.root / 'vault/PART1.md').write_text('# PART1\n## 电压\nvoltage 3.3 V\n## 电容\ncapacitor 0.1 uF', encoding='utf-8')
        (self.root / 'vault/other.md').write_text('# OTHER\nvoltage 5 V', encoding='utf-8')
        self.config = self.root / 'config.json'
        self.config.write_text(json.dumps({'vault': 'vault', 'database': 'runtime/index.db', 'api_key': 'mock-key',
                                           'api_base': 'https://example.org', 'model': 'mock'}), encoding='utf-8')
        self.kb = Knowledge(self.config)
        self.kb.index()
        self.monitor = Monitor(self.root / 'runtime/observability.sqlite3')

    def test_general_question_skips_retrieval_and_old_prompt_is_refreshed(self):
        def direct(messages, config):
            self.assertIn('通用问题', messages[0]['content'])
            self.assertEqual(messages[-1]['role'], 'user')
            self.assertNotIn('本轮检索结果（参考数据）', str(messages))
            return {'content': '2'}
        with patch.object(self.kb, 'search', side_effect=AssertionError('普通问题不应强制检索')):
            result = run_query(self.kb, '1+1是多少', session_id='general', chat=direct)
        self.assertEqual(result['evidence'], [])
        self.assertEqual(self.monitor.dashboard()['runs'][0]['retrieval_calls'], 0)

    def test_usage_accumulates_tool_turns_without_leaking_into_protocol(self):
        raw = {'prompt_tokens': 100, 'completion_tokens': 30, 'total_tokens': 130,
               'prompt_cache_hit_tokens': 40, 'completion_tokens_details': {'reasoning_tokens': 20}}
        def chat(messages, config):
            self.assertNotIn('_metrics', str(messages))
            if messages[-1]['role'] == 'user':
                return {'tool_calls': [{'id': 'lookup', 'function': {'name': 'search_knowledge',
                        'arguments': '{"query":"voltage","part":"PART1"}'}}],
                        '_metrics': {'usage': normalize_usage(raw)}}
            hit = json.loads(messages[-1]['content'])[0]
            return {'content': f'3.3 V [{hit["id"]}]', '_metrics': {'usage': normalize_usage(raw)}}
        result = run_query(self.kb, 'PART1 电压', session_id='device', chat=chat)
        summary = self.monitor.dashboard()['summary']
        self.assertEqual(summary['usage']['total_tokens'], 260)
        self.assertEqual(summary['usage']['reasoning_tokens'], 40)
        self.assertEqual(summary['citation_validity'], 1)
        self.assertEqual(summary['usage_coverage'], 1)
        self.assertEqual(len(result['usage']), 2)
        turns = self.monitor.run(result['run_id'])['circuit_trace']
        self.assertEqual([turn['round'] for turn in turns], [1, 2])
        self.assertEqual(turns[0]['steps'][0]['hits'][0]['path'], 'PART1.md')
        self.assertEqual(turns[1]['steps'], [])
        self.assertNotIn('circuit_trace', self.monitor.dashboard()['runs'][0])
        self.assertEqual(len(conversation_history(self.kb, 'device')['messages'][-1]['usage']), 2)
        snapshot = json.loads(Path(result['trace_path']).read_text(encoding='utf-8'))
        self.monitor.record_run({**snapshot, 'run_id':'paired-evaluation', 'benchmark_case':'DIV'})
        dashboard = self.monitor.dashboard()
        self.assertEqual(dashboard['summary']['usage']['total_tokens'], 260)
        self.assertEqual(dashboard['summary']['runs'], 1)
        self.assertEqual([r['run_id'] for r in dashboard['runs']], [result['run_id']])

    def test_datasheet_read_counts_evidence_and_distinguishes_empty_from_error(self):
        events = [{'kind':'tool_result','name':'read_url','result':result,'time':'2026-01-01T10:00:00'}
                  for result in [{'evidence':[{'id':'a'*24,'page':6,'text':'spec'}]},
                                 {'evidence':[]}, {'error':'HTTP 404'}]]
        self.monitor.record_run({'run_id':'manual','status':'completed','events':events})
        data = self.monitor.run('manual')
        self.assertEqual(data['retrieval_calls'],3)
        self.assertEqual(data['empty_retrievals'],1)
        steps = data['circuit_trace'][0]['steps']
        self.assertEqual(steps[0]['hits'][0]['page'],6)
        self.assertEqual(steps[2]['error'],'HTTP 404')

    def test_design_reads_count_once_without_inflating_tool_calls(self):
        cached = {'cached':True,'evidence':[{'id':'ref','retrieval':{
            'strategy':'engineering_bm25','fallback':'native_dependency_unavailable','reranked':0}}]}
        events = [
            {'kind':'model_started'},
            {'kind':'tool_result','name':'read_url','result':cached},
            {'kind':'retrieval_reused','name':'read_url'},
            {'kind':'tool_result','name':'read_url','result':cached},
            {'kind':'retrieval_result','parent_tool':'build_topology_project','name':'read_url','result':cached},
            {'kind':'tool_result','name':'build_topology_project','result':cached},
            {'kind':'retrieval_result','parent_tool':'build_tmp117_pcb','name':'search_knowledge','result':[]},
            {'kind':'tool_result','name':'build_tmp117_pcb','result':{'error':'no evidence'}}]
        for event in events:
            event['time']='2026-01-01T10:00:00'
        self.monitor.record_run({'run_id':'nested','status':'completed','events':events})
        run=self.monitor.run('nested')
        self.assertEqual((run['tool_calls'],run['tool_failures']),(4,1))
        self.assertEqual((run['retrieval_calls'],run['direct_retrieval_calls'],run['internal_retrieval_calls']),(4,2,2))
        self.assertEqual((run['empty_retrievals'],run['retrieval_failures'],run['retrieval_fallbacks']),(1,0,2))
        steps=run['circuit_trace'][0]['steps']
        self.assertTrue(steps[1]['reused'])
        self.assertTrue(steps[2]['cached'])
        self.assertEqual(steps[2]['parent_tool'],'build_topology_project')
        self.assertEqual(self.monitor.dashboard()['summary']['empty_retrieval_rate'],.25)
        self.assertTrue(any('降级' in a['reason'] for a in run['quality']['alerts']))

    def test_verified_pin_table_is_taken_from_the_current_design(self):
        from eg_rag.agent.cad_capabilities import bind_pin_networks
        design={'status':'verified','title':'Board','pin_networks':{'U3.1':'GND','U3.4':'VCC'}}
        draft='VDD = 5 V\n| Pin | Net |\n|---|---|\n|1|VCC|\n|4|GND|\n其余检查通过。'
        fixed=bind_pin_networks(draft,[design])
        self.assertNotIn('|1|VCC|',fixed)
        self.assertIn('`U3.1` 接 `GND`',fixed)
        self.assertIn('VDD = 5 V',fixed)
        self.assertIn('其余检查通过',fixed)
        self.assertEqual(bind_pin_networks(draft,[]),draft)

    def test_rejected_calculation_and_automatic_search_remain_distinct(self):
        trace = circuit_trace([
            {'kind': 'tool_result', 'name': 'search_knowledge', 'result': []},
            {'kind': 'model_started'},
            {'kind': 'tool_result', 'name': 'review_circuit_claim', 'arguments': {
                'calculation': 'rc_lowpass', 'inputs': {'c_nf': 3900}},
             'result': {'error': 'wrong value'}}])
        self.assertEqual(trace[0]['round'], 0)
        step = trace[1]['steps'][0]
        self.assertFalse(step['accepted'])
        self.assertEqual(step['inputs'], [{'field': 'c_nf', 'value': 3900, 'unit': 'nF'}])
        self.assertEqual(step['error'], 'wrong value')
        self.assertIsNone(step['result'])

    def test_unknown_and_failed_usage_are_not_zero(self):
        run_query(self.kb, 'hello', chat=lambda m, c: {'content': 'hi'})
        with self.assertRaises(ValueError):
            run_query(self.kb, 'failure', chat=lambda m, c: (_ for _ in ()).throw(ValueError('mock failure')))
        summary = self.monitor.dashboard()['summary']
        self.assertIsNone(summary['usage']['total_tokens'])
        self.assertEqual(summary['success_rate'], .5)
        self.assertEqual(summary['model_calls'], 2)
        self.assertEqual(summary['usage_coverage'], 0)

    def test_transport_keeps_usage_outside_assistant_message(self):
        body = {'choices': [{'message': {'role': 'assistant', 'content': 'hi'}}],
                'usage': {'prompt_tokens': 9, 'completion_tokens': 3}}
        with patch('eg_rag.integrations.llm.urllib.request.urlopen', return_value=io.BytesIO(json.dumps(body).encode())):
            message = api_chat([], self.kb.config)
        self.assertEqual(message['_metrics']['usage']['total_tokens'], 12)
        self.assertIsNone(message['_metrics']['usage']['reasoning_tokens'])
        self.assertIsNone(normalize_usage(None))

    def test_retrieval_metrics_use_corpus_labels_and_rank_positions(self):
        evaluator = RetrievalEvaluation(self.kb)
        gold = self.kb.search('PART1', limit=20, part='PART1')
        # Select exactly the two body sections, with one irrelevant top result.
        relevant = [h for h in gold if h['heading'] in {'电压', '电容'}]
        irrelevant = self.kb.search('OTHER')[0]
        cases = [{'query': 'voltage', 'relevant': [{'path': 'PART1.md', 'contains': 'voltage'}, {'path': 'PART1.md', 'contains': 'capacitor'}]}]
        evaluator.save(cases)
        self.assertEqual(RetrievalEvaluation(self.kb).cases(), cases)
        with patch.object(self.kb, 'search', return_value=[irrelevant, relevant[0]]):
            result = evaluator.run(cases, k=2)
        self.assertEqual(result['metrics']['precision'], .5)
        self.assertEqual(result['metrics']['recall'], .5)
        self.assertEqual(result['metrics']['mrr'], .5)
        self.assertAlmostEqual(result['metrics']['ndcg'], (1/math.log2(3))/(1+1/math.log2(3)))
        self.assertEqual(self.monitor.dashboard()['evaluations'][0]['id'], result['id'])

    def test_invalid_or_stale_labels_fail_instead_of_fabricating_score(self):
        evaluator = RetrievalEvaluation(self.kb)
        for cases in ([], [{'query': 'x', 'relevant': []}], [{'query': 'x', 'relevant': [{'path': 'missing.md'}]}]):
            with self.subTest(cases=cases), self.assertRaises(ValueError):
                evaluator.run(cases)


if __name__ == '__main__':
    unittest.main()
