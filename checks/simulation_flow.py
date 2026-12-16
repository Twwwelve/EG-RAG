"""Exercise the real isolated solver, LangGraph tool routing, and turn-local read reuse."""
import json
import math
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from eg_rag.agent import ask
from eg_rag.agent.cad_capabilities import simulation_requested
from eg_rag.agent.task_agent import TaskAgent
from eg_rag.agent.turn_reuse import TurnReads, review_payload
from eg_rag.design.simulation import simulate
from eg_rag.integrations.ngspice_worker import LIBRARY, fixture
from eg_rag.tools.registry import tools_for_turn

AMP = dict(family='amplifier', supply_v=5, gain=3, input_min_v=.2, input_max_v=1)
CAP = dict(family='ldo', supply_v=5, output_v=3.3, load_ma=50)
BUS = dict(family='i2c_temperature', supply_v=3.3, bus_pf=100, speed_khz=400)


def call(name, args, identifier='test'):
    return {'tool_calls':[{'id':identifier,'type':'function','function':{
        'name':name, 'arguments':json.dumps(args)}}]}


class Simulation(unittest.TestCase):
    @unittest.skipUnless(LIBRARY.exists(), 'Requires KiCad ngspice.dll')
    def test_transient_and_static_measurements(self):
        for req, metric, target in [(AMP,'gain',3), (CAP,'drop_mv',50/2.2),
                                    (BUS,'rise_ns',math.log(7/3)*3300*1.05*.1)]:
            report = simulate(req)
            self.assertTrue(report['passed'])
            self.assertTrue(math.isclose(report['measured'][metric],target,rel_tol=.0001))
            self.assertGreater(report['points'],100)

    @unittest.skipUnless(LIBRARY.exists(), 'Requires KiCad ngspice.dll')
    def test_one_model_call_then_actual_readback(self):
        def chat(messages, config):
            self.assertIn('simulate_topology',[t['function']['name'] for t in tools_for_turn(config)])
            self.assertEqual(messages[-1]['role'],'user')
            return call('simulate_topology', AMP)
        result = ask(SimpleNamespace(config={'max_model_calls':1}),
                     '只仿真同相放大器，供电 5 V，输入 0.2 V 到 1 V，增益 3 倍',chat=chat)
        self.assertIn('2.99999',result['answer'])
        self.assertIn('简化',result['answer'])
        self.assertEqual(len(result['usage']),1)

    def test_missing_and_invalid_models(self):
        for values in ([3.3, 5, '2u\n.control'], [1, float('nan'), 1]):
            with self.assertRaises(ValueError):
                fixture('ldo',values)
        for request in ({**AMP, 'gain':5}, {**CAP,'output_v':1.8}, {**BUS,'bus_pf':.0001}):
            with self.assertRaises(ValueError):
                simulate(request)
        with patch('eg_rag.design.simulation._run',return_value={'samples':[[0,1e-9,2e-9],[0,0,0]]}):
            with self.assertRaises(ValueError):
                simulate(AMP)
        self.assertFalse(simulation_requested('不用仿真，只要生成原理图'))
        self.assertNotIn('simulate_topology',[t['function']['name'] for t in tools_for_turn({})])

    def test_cannot_claim_missing_or_out_of_scope_result(self):
        for qualifier in ('，验证环路稳定性','，输出电容 4.7 μF','，负载持续 5 μs',''):
            def chat(messages, config):
                if qualifier and messages[-1]['role']=='user':
                    return call('simulate_topology', CAP)
                return {'content':'仿真通过。'}
            with patch('eg_rag.design.simulation._run') as run:
                result = ask(SimpleNamespace(config={}), '仿真 LDO，5 V 转 3.3 V，负载 50 mA'+qualifier, chat=chat)
                self.assertNotIn('仿真通过',result['answer'])
                run.assert_not_called()

    def test_task_requires_actual_receipt(self):
        task = {'goal':'仿真 5 V 转 3.3 V LDO，负载 50 mA', 'plan':{'deliverable':'text'},
                'rounds':[{'result':{'answer':'仿真通过'},'tools':[]}]}
        self.assertFalse(TaskAgent.gate(None,task,None)['passed'])
        task['rounds'][0]['tools'].append({'name':'simulate_topology', 'result':{
            'simulation':{'family':'amplifier','passed':True,'measured':{'gain':3}}}})
        self.assertFalse(TaskAgent.gate(None,task,None)['passed'])


class Reuse(unittest.TestCase):
    def test_repeated_search_once_and_new_turn_fresh(self):
        kb = SimpleNamespace(config={}, search=Mock(return_value=[{'id':'a'*24,'text':'sample'}]))
        def chat(messages, config):
            i = sum(m['role']=='tool' for m in messages)
            return call('search_knowledge',{'query':'sample'},str(i)) if i<2 else {'content':'完成'}
        for expected in (1,2):
            result = ask(kb,'搜索笔记 sample',chat=chat)
            self.assertEqual(kb.search.call_count,expected)
            self.assertEqual(len(result['evidence']),1)

    def test_refresh_misses_changes_and_empty_reads(self):
        cache = TurnReads()
        fetch = Mock(return_value={'evidence':[{'id':'a','text':'first'}]})
        def read(**kw):
            return cache.run(fetch,None,'read_url',kw,Mock())
        read(page=1)['evidence'][0]['text']='mutated'
        self.assertEqual(read(page=1)['evidence'][0]['text'],'first')
        self.assertEqual(fetch.call_count,1)
        read(page=2)
        read(page=2,refresh=True)
        read(page=2)
        self.assertEqual(fetch.call_count,4)
        fetch.return_value={'evidence':[]}
        read(page=3)
        read(page=3)
        self.assertEqual(fetch.call_count,6)

    def test_review_keeps_changed_load_and_unmodified_history(self):
        sample = {'load_ma':50,'facts':['x'*800]}
        original = {'result':{'simulation':sample}, 'events':[{'simulation':sample},
                    {'simulation':{**sample,'load_ma':100}}]}
        reduced = review_payload(original)
        self.assertEqual(reduced['events'][0]['simulation'],{'same_as':'$.result.simulation'})
        self.assertEqual(reduced['events'][1]['simulation']['load_ma'],100)
        self.assertEqual(original['events'][0]['simulation'],sample)
