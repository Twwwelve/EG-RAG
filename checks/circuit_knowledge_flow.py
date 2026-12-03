"""Offline engineering regression using real Markdown, search, calculations and checkpoints."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from eg_rag.agent import ask, run_query, conversation_history
from eg_rag.circuit_review import calculate, missing_review, review_claim
from eg_rag.harness import design_enabled
from eg_rag.knowledge import Knowledge
from eg_rag.quality import review_answer
from eg_rag.task_agent import TaskAgent
from eg_rag.tools import tools_for_turn


def tool(name, arguments):
    return {'tool_calls': [{'id': name, 'function': {'name': name, 'arguments': json.dumps(arguments)}}]}


class CircuitKnowledgeFlow(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        (root / 'notes').mkdir()
        config = root / 'fixture.json'
        config.write_text(json.dumps({'vault': 'notes', 'database': 'kb.db'}), encoding='utf-8')
        self.kb = Knowledge(config)
        self.kb.install_circuit_notes()

    def test_requirement_search_precedes_model_and_selects_by_function(self):
        for question, expected in (
            ('12 V 转 3.3 V 0.5 A 要选哪种同步降压转换器？', 'TPS62160'),
            ('3.3 V 传感器信号调理如何选择低压双运放？', 'TLV9002'),
            ('电池设备检测阈值，共享告警线要选哪种开漏比较器？', 'TLV7031'),
        ):
            with self.subTest(question=question):
                def client(messages, config):
                    self.assertNotIn('TMP117', messages[0]['content'])
                    self.assertFalse(any('tmp117' in t['function']['name'] for t in tools_for_turn(config)))
                    self.assertIn(expected, messages[-1]['content'])
                    return {'content': '已取得候选资料。'}
                self.assertIn(expected, ask(self.kb, question, chat=client)['evidence'][0]['title'])

    def test_pack_install_preserves_edits(self):
        target = self.kb.vault / '电路参考/RC一阶低通滤波.md'
        target.write_text('用户笔记', encoding='utf-8')
        self.assertEqual(self.kb.install_circuit_notes()['added'], [])
        self.assertEqual(target.read_text(encoding='utf-8'), '用户笔记')

    def test_numeric_examples_and_bounds(self):
        rc = calculate('rc_lowpass', {'r_ohm': 10000, 'c_nf': 10})
        self.assertAlmostEqual(rc['result']['cutoff_hz'], 1591.55, places=2)
        gain = calculate('noninverting_gain', {'rf_ohm': 20000, 'rg_ohm': 10000})
        self.assertEqual(gain['result']['gain_v_per_v'], 3)
        buck = calculate('buck_ccm', {'vin_v': 12, 'vout_v': 3.3, 'l_uh': 10, 'frequency_khz': 500})
        self.assertAlmostEqual(buck['result']['ripple_pp_a'], .4785)
        with self.assertRaises(ValueError):
            calculate('rc_lowpass', {'r_ohm': -1, 'c_nf': 10})

    def test_conflict_round_trip_checks_quote_computes_and_persists(self):
        question = 'I2C 上拉推荐值与时序计算冲突，4.7kΩ ±5%、100pF 能否满足 300ns？'
        def client(messages, config):
            if messages[-1]['role'] == 'user':
                return tool('search_knowledge', {'query': '上拉电阻灌电流与上升时间', 'limit': 1})
            value = json.loads(messages[-1]['content'])
            if isinstance(value, list):
                return tool('review_circuit_claim', {
                    'claim': question, 'source_id': value[0]['id'], 'quote': 'Fast-mode 采用 300 ns',
                    'source_kind': 'limit', 'assumptions': '单上拉，3.3 V，VOLmax 0.4 V，IOL 3 mA。',
                    'calculation': 'i2c_pullup', 'inputs': {'pullup_ohm': 4700, 'bus_pf': 100,
                    'tolerance_pct': 5, 'rise_limit_ns': 300, 'vpull_v': 3.3, 'vol_max_v': .4, 'iol_ma': 3}})
            result = value['calculation']['result']
            self.assertFalse(result['within_limits'])
            self.assertAlmostEqual(result['worst_rise_ns'], 418.14, places=2)
            self.assertAlmostEqual(result['max_bus_pf'], 71.7, places=1)
            return {'content': f"上述假设下最慢上升时间约 418 ns [{value['source_id']}]"}
        run_query(self.kb, question, session_id='conditional', chat=client)
        review = conversation_history(self.kb, 'conditional')['messages'][-1]['circuit_reviews'][0]
        self.assertIn('document_hash', review)
        invalid = {k: review[k] for k in ('claim', 'source_id', 'quote', 'source_kind', 'assumptions')}
        with self.assertRaisesRegex(ValueError, '不匹配'):
            review_claim(self.kb, {**invalid, 'quote': '伪造摘录'}, {invalid['source_id']: True}, [])
        with self.assertRaisesRegex(ValueError, '本会话'):
            review_claim(self.kb, {**invalid, 'design_id': 'absent'}, {invalid['source_id']: True}, [])
        self.assertTrue(missing_review(question, [invalid]))
        self.assertFalse(missing_review(question, [review]))
        self.assertTrue(missing_review('这块板的 DRC 与手册冲突', [review]))
        snapshot = {'design_id': 'fixture', 'status': 'verified', 'checks': {'passed': True}}
        recorded = review_claim(self.kb, {**invalid, 'design_id': 'fixture'}, {invalid['source_id']: True}, [snapshot])
        self.assertEqual(recorded['recorded_design'], snapshot)
        self.assertFalse(missing_review('这块板的 DRC 与手册冲突', [recorded]))

    def test_unsupported_cad_and_unchecked_conflict_never_report_completion(self):
        def client(messages, config):
            if messages[-1]['role'] == 'user':
                return tool('build_tmp117_pcb', {})
            self.assertIn('未指定', messages[-1]['content'])
            return {'content': '此目标尚无对应的 PCB 生成工具。'}
        with patch('eg_rag.conversation_graph.execute_tool') as execute:
            self.assertFalse(ask(self.kb, '生成 NE555 PCB', chat=client)['designs'])
            execute.assert_not_called()
        result = ask(self.kb, '运放手册与测量冲突', chat=lambda *args: {'content': '验证通过'})
        self.assertIn('尚未核实', result['answer'])
        prior = [{'designs': [{'design_id': 'previous', 'kind': 'tmp117_design'}]}]
        self.assertFalse(design_enabled({'question': '改成 NE555 原理图', 'turns': prior}))
        self.assertTrue(design_enabled({'question': '改成 400 kHz', 'turns': prior}))
        agent = TaskAgent(self.kb.config_directory, lambda _: self.kb)
        self.addCleanup(agent.close)
        with patch.object(agent, 'json_call', return_value={'steps': ['分析'], 'criteria': [], 'deliverable': 'tmp117_pcb'}):
            for goal, kind in [('解释 PCB 的 DRC', 'text'), ('生成 NE555 PCB', 'unsupported_cad'),
                               ('生成 TMP117 原理图', 'tmp117_schematic')]:
                plan = agent.plan({'goal': goal, 'acceptance': '', 'deliverable': 'auto', 'task_id': 'fixture'}, self.kb)
                self.assertEqual(plan['deliverable'], kind)

    def test_monitor_accepts_cloud_metadata_and_calculation_snapshot(self):
        run = {'question': '增益？', 'answer': '3', 'evidence': [{'id': 'item', 'text': '理想增益',
               'source_context': [{'url': 'https://example.org/document'}]}],
               'circuit_reviews': [{'calculation': calculate('noninverting_gain', {'rf_ohm': 2, 'rg_ohm': 1})}]}
        def judge(messages, config, **kwargs):
            evidence = json.loads(messages[-1]['content'])['evidence']
            self.assertIn('gain_v_per_v', evidence['tool:calculation:0'])
            return {'content': json.dumps({'relevance': 1, 'claims': [], 'reason': 'fixture'})}
        self.assertEqual(review_answer(run, {}, chat=judge)['status'], 'completed')
