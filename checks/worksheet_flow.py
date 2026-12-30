"""Development fixtures. Never load the independent benchmark."""
import json
from pathlib import Path
import tempfile
import unittest

from eg_rag.agent import run_query
from eg_rag.agent.worksheet import sheet, scope, Worksheet
from eg_rag.tools.quantity_math import Quantity, compute, display
from eg_rag.tools.knowledge import Knowledge


class WorksheetFlow(unittest.TestCase):
    question = '电源输入电压12 V，负载电流40 mA。求功率和等效电阻。'

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root/'notes').mkdir()
        path = root/'fixture.json'
        path.write_text(json.dumps({'vault':'notes','database':'kb.db'}), encoding='utf8')
        self.kb = Knowledge(path)

    def test_units_and_rejections(self):
        inputs = {'x1':Quantity.parse('0.025','A'),'x2':Quantity.parse('2','kΩ')}
        self.assertEqual(display(compute('x1*x2','V',inputs)), '50 V')
        for expr in ['x1+x2', 'x1/(x1-x1)', 'x4*x2','x1**2','x1.__class__','x1*x2*1000','eval(x1)']:
            with self.subTest(expr=expr),self.assertRaises(ValueError):
                compute(expr,'V',inputs)
        with self.assertRaises(ValueError):
            compute('x1*x2','W',inputs)

    def test_checked_incremental_output(self):
        stream = Worksheet(sheet([self.question]),{},[])
        self.assertEqual(stream('1: 功率 {{x1*'),'')
        self.assertEqual(stream('x2|mW}}。\n2: 阻值'), '功率 480 mW。')
        self.assertEqual(stream(' {{x1/x2|Ω}}。\n'),'\n\n阻值 300 Ω。')

    def test_only_repair_unsolved_rows(self):
        for second in ('','2: 12 Ω','2: {{x1/x2|A}}'):
            with self.subTest(second=second):
                reqs = []
                def chat(messages, config):
                    reqs.append(json.loads(messages[-1]['content'])['asks'])
                    return {'content':'1: 耗散 {{x1*x2|W}}\n'+second if len(reqs)==1 else '2: 阻值 {{x1/x2|Ω}}'}
                result = run_query(self.kb,self.question,chat)
                self.assertEqual(result['answer'],'耗散 0.48 W\n\n阻值 300 Ω')
                self.assertEqual(list(reqs[1]),['2'])

    def test_checkpointed_change_invalidates_prior_derivations(self):
        requests = []
        def chat(messages, config):
            requests.append(json.loads(messages[-1]['content']))
            return {'content':['1: {{x1*x2|W}}\n2: {{x1/x2|Ω}}','1: {{x1*x3|W}}','1: {{x4*x3|W}}'][len(requests)-1]}
        def turn(q):
            return run_query(self.kb,q,chat,session_id='development')['answer']
        turn(self.question)
        self.assertEqual(turn('负载电流改为0.2 A，其余不变，重算功率。'),'2.4 W')
        self.assertEqual(turn('输入电压改为9 V，其余不变，重算功率。'),'1.8 W')
        snapshot = str(requests[-1])
        for old in ['40 mA','12 V','2.4 W','x1','x2']:
            self.assertNotIn(old,snapshot)

    def test_endpoint_and_scope(self):
        qs = ['负载电压范围2至8 V，电阻1 kΩ。求最坏电流。','负载电压上限改为7 V，重算。']
        self.assertEqual(set(sheet(qs)['values']),{'x1','x3','x4'})
        self.assertEqual(scope('另一个问题，改为中文可以吗？',{'input_scope':qs}),['另一个问题，改为中文可以吗？'])
        for keyword in ['查手册','生成原理图','写代码','用工具核对','推荐器件']:
            self.assertFalse(sheet([self.question+keyword]))

    def test_development_voltage_divider(self):
        cases = json.loads((Path(__file__).parent/'cases/circuit_trace_cases.json').read_text(encoding='utf8'))
        case = next(c for c in cases if c['method']=='voltage_divider')
        self.assertFalse(sheet([case['question']]))  # explicitly requested a sourced calculation
        args = case['inputs']
        variables = {k:Quantity.parse(str(v),'V' if k=='vin_v' else 'Ω') for k,v in args.items()}
        v,top,bot,load = [variables[key] for key in ('vin_v','r_top_ohm','r_bottom_ohm','load_ohm')]
        result = compute('x1/(1+x2/x3+x2/x4)','V',dict(x1=v,x2=top,x3=bot,x4=load))
        self.assertAlmostEqual(float(result['value']),2.215,places=3)

    def test_budget_exhaustion_keeps_valid_work(self):
        self.kb.config['max_model_calls'] = 1
        result = run_query(self.kb,self.question,lambda *args:{'content':'1: {{x1*x2|mW}}\n2: 20 Ω'})
        self.assertIn('480 mW',result['answer'])
        self.assertIn('尚未核实',result['answer'])
        self.assertNotIn('20 Ω',result['answer'])
