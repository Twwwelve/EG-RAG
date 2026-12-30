"""Offline engineering regression using real Markdown, search, calculations and checkpoints."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from eg_rag.agent import ask, run_query, conversation_history
from eg_rag.tools.circuit_review import calculate, missing_review, review_claim
from eg_rag.tools.calculation_inputs import check_call, InputMismatch
from eg_rag.agent.harness import design_enabled
from eg_rag.tools.knowledge import Knowledge
from eg_rag.monitoring.review import review_answer
from eg_rag.agent.task_agent import TaskAgent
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
                    if config.get('_claim_support'):
                        return {'content':json.dumps({'checks':[{'block':1, 'verdict':'conditional',
                                'answer':f'{expected} 可列入候选，需再核对负载。', 'quotes':[{'id':1, 'line':1}]}]})}
                    return {'content': f'已取得候选 {expected} 的资料。'}
                result = ask(self.kb, question, chat=client)
                self.assertIn(expected, result['evidence'][0]['title'])
                self.assertIn(f'{expected} 可列入候选', result['answer'])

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

    def test_result_field_repair_and_reserved_final_turn(self):
        self.kb.config['max_model_calls'] = 4
        request = {}
        flags = []

        def client(messages, config):
            flags.append(config['_final_answer'])
            if len(flags) == 1:
                return tool('search_knowledge', {'query': 'RC 低通 截止频率', 'limit': 1})
            result = json.loads(messages[-1]['content'])
            if len(flags) == 2:
                hit = result[0]
                request.update(claim='4.98 kHz', source_id=hit['id'], quote=hit['text'], source_kind='principle',
                               assumptions='理想源和高阻负载', calculation='rc_lowpass', inputs={'r_ohm':8200,'c_nf':3.9},
                               numeric_claim={'field':'fc','reference':4.98,'unit':'kHz','tolerance_pct':1})
                return tool('review_circuit_claim', request)
            if len(flags) == 3:
                self.assertIn('cutoff_hz (Hz)', result['error'])
                request['numeric_claim'].update(field='cutoff_hz', reference=4980, unit='Hz')
                return tool('review_circuit_claim', request)
            self.assertEqual(result['calculation']['result_units']['cutoff_hz'], 'Hz')
            self.assertEqual(result['comparison']['action'], 'accept')
            return {'content': '截止频率为 4.98 kHz。'}

        run = run_query(self.kb, '请核算 RC 截止频率，R=8.2 kΩ，C=3.9 nF。', chat=client)
        self.assertEqual(flags, [False, False, False, True])
        self.assertIn('4.98 kHz', run['answer'])

    def test_calculator_compares_actual_arguments_with_user_units_and_alternatives(self):
        values = dict(pullup_ohm=4700, bus_pf=100, tolerance_pct=5, rise_limit_ns=300,
                      vpull_v=3.3, vol_max_v=.4, iol_ma=3)
        def review(**updates):
            return {'calculation': calculate('i2c_pullup', {**values, **updates})}
        question = '复算4.7 kΩ上拉电阻，电容0.1 nF、公差5%，上升时间上限0.3 µs'
        self.assertFalse(missing_review(question, [review()]))
        self.assertTrue(missing_review(question, [review(pullup_ohm=3300)]))
        self.assertTrue(missing_review(question, [review(bus_pf=.1), review(rise_limit_ns=.3)]))
        compare = '分别计算4.7 kΩ和3.3 kΩ上拉电阻，100 pF'
        self.assertTrue(missing_review(compare, [review()]))
        self.assertFalse(missing_review(compare, [review(), review(pullup_ohm=3300)]))
        self.assertFalse(missing_review('上拉从4.7 kΩ改为3.3 kΩ后复算', [review(pullup_ohm=3300)]))
        self.assertTrue(missing_review('分别计算4.7和3.3 kΩ上拉电阻', [review(pullup_ohm=3300)]))
        self.assertFalse(missing_review('手册推荐5 kΩ，我要求复算4.7 kΩ上拉', [review()]))
        self.assertTrue(missing_review('比较手册推荐5 kΩ和我的4.7 kΩ上拉', [review()]))
        self.assertTrue(missing_review('复算上拉，不要用4.7 kΩ', [review()]))
        memory = {'explicit':True, 'active':[{'field':'bus_capacitance_pf','value':60}]}
        with self.assertRaisesRegex(InputMismatch, '60 pF'):
            check_call('按项目条件重新计算上拉', review()['calculation'], memory)
        check_call('按100 pF重新计算上拉', review()['calculation'], memory)
        self.assertTrue(missing_review('计算截止频率，电阻4.7 nF', [
            {'calculation':calculate('rc_lowpass', {'r_ohm':4700,'c_nf':4.7})}]))
        self.assertTrue(missing_review('复算上拉电阻=4.7，总线电容=100 pF', [review()]))
        for method, query, inputs in (
            ('rc_lowpass', '计算截止频率，电阻 2 kΩ、电容 1 µF', {'r_ohm':2000, 'c_nf':1000}),
            ('buck_ccm', '计算电感纹波，Vin=12000 mV，Vout=3.3 V，L=10 µH，频率=0.5 MHz',
             {'vin_v':12, 'vout_v':3.3, 'l_uh':10, 'frequency_khz':500}),
            ('noninverting_gain', '计算同相增益，Rf=100 kΩ，Rg=10 kΩ', {'rf_ohm':1e5,'rg_ohm':1e4}),
            ('voltage_divider', '计算分压，Vin=12V，上臂=10kΩ，下臂=4.7kΩ，负载=1MΩ',
             {'vin_v':12,'r_top_ohm':1e4,'r_bottom_ohm':4700,'load_ohm':1e6}),
        ):
            self.assertFalse(missing_review(query, [{'calculation':calculate(method, inputs)}]), query)
            wrong = {k:v/2 for k,v in inputs.items()}
            self.assertTrue(missing_review(query, [{'calculation':calculate(method, wrong)}]), query)

    def test_chat_rejects_wrong_tool_value_even_after_a_valid_lookup(self):
        question = '复算 4.7 kΩ 上拉电阻在 400 kHz、100 pF 的上升时间'
        hit = self.kb.search('Fast-mode 上拉电阻', limit=1)[0]
        for fix in (True, False):
            rejected = []
            def client(messages, config):
                message = messages[-1]
                if message['role'] == 'user':
                    return tool('read_evidence', {'chunk_id':hit['id']})
                if message['role'] == 'system':
                    return {'content':'已经通过'}
                value = json.loads(message['content'])
                if value.get('code') == 'calculation_input_mismatch':
                    rejected.append(value['error'])
                    if not fix:
                        return {'content':'已经通过'}
                if 'calculation' in value:
                    return {'content': '最坏上升时间约 418 ns。'}
                return tool('review_circuit_claim', {
                    'claim':'核对上升时间','source_id':hit['id'],'quote':hit['text'][:40],
                    'source_kind':'principle','assumptions':'±5%，采用 300 ns 上限',
                    'calculation':'i2c_pullup','inputs':dict(pullup_ohm=4700 if rejected else 3300,
                    bus_pf=100, tolerance_pct=5, rise_limit_ns=300, vpull_v=3.3, vol_max_v=.4, iol_ma=3)})
            result = ask(self.kb, question, chat=client)
            self.assertTrue(rejected)
            self.assertIn('4700 Ω', rejected[0])
            self.assertIn('418 ns' if fix else '尚未核实', result['answer'])

    def test_unsupported_cad_and_unchecked_conflict_never_report_completion(self):
        def client(messages, config):
            if messages[-1]['role'] == 'user':
                return tool('build_tmp117_pcb', {})
            self.assertIn('未指定', messages[-1]['content'])
            return {'content': '此目标尚无对应的 PCB 生成工具。'}
        with patch('eg_rag.agent.conversation_graph.execute_tool') as execute:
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
