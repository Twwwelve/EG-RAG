"""Isolated goal routing, independent component checks and invalid design requests."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

from eg_rag.agent import ask
from eg_rag.agent.analog_goal import followup, proposal, resolve_arguments
from eg_rag.agent.cad_capabilities import check_topology_inputs
from eg_rag.agent.conversation import SYSTEM
from eg_rag.agent.conversation_graph import build_graph
from eg_rag.design.chat import DesignArtifacts
from eg_rag.design.device_library import validate_binding
from eg_rag.design.planning import verify_components
from eg_rag.design.topologies import specification
from eg_rag.integrations.ngspice_worker import LIBRARY
from eg_rag.tools.registry import tools_for_turn


REQUEST = '供电 5 V，把 0.4 到 2.4 V 的信号映射到 0.6 到 3.6 V，要求一阶低通截止频率 1 kHz'


class TopologyPlanning(unittest.TestCase):
    def test_derive_from_endpoints_and_reject_model_overrides(self):
        plan = proposal(REQUEST)
        args = resolve_arguments(plan,{'family':'signal_chain'})
        self.assertEqual(args['stages'],['lowpass','amplifier'])
        self.assertEqual(args['gain'],1.5)
        self.assertEqual(len(plan['alternatives']),1)
        check_topology_inputs(REQUEST,args)
        for edit in (dict(gain=2),dict(cutoff_hz=1),dict(stages=['amplifier','lowpass'])):
            with self.assertRaises(ValueError):
                check_topology_inputs(REQUEST,{**args,**edit})

    def test_order_attenuation_and_units(self):
        q = '3.3 V供电，输入 400 mV～4 V，输出 0.2～2 V，低通截止 0.5 kHz'
        plan = proposal(q)
        args = plan['selected']['arguments']
        self.assertEqual(args['ratio'],.5)
        self.assertEqual(args['cutoff_hz'],500)
        self.assertLess(args['stages'].index('divider'),args['stages'].index('amplifier'))
        explicit = proposal('5V供电，输出0.6-3.6V，输入0.4-2.4V，先同相放大再低通，截止1kHz')
        self.assertEqual(explicit['selected']['arguments']['stages'],['amplifier','lowpass'])
        self.assertFalse(explicit['alternatives'])
        simple = proposal('电源 3300mV，输入 200mV～1V，输出 400mV～2V')
        self.assertEqual(simple['selected']['arguments']['stages'],['amplifier'])
        stage = proposal(REQUEST+'，运放级增益为3倍')
        self.assertEqual(stage['selected']['arguments']['ratio'],.5)
        self.assertIn('error',proposal(REQUEST+'，运放级增益为3倍，不要分压'))

    def test_reject_unsupported_or_contradictory_conditions(self):
        for text in [REQUEST.replace('0.6','0.7'),REQUEST.replace('5 V','3.3 V'),
                     REQUEST.replace('1 kHz',''),REQUEST.replace('供电 5 V',''),
                     REQUEST.replace('0.4','2.4'), REQUEST+'，分压比50%，同相放大2倍',
                     REQUEST+'，供电3V', REQUEST+'，使用 LM358',REQUEST+'，不要运放',
                     REQUEST+'，要求全温',REQUEST+'，输出负载10kΩ',REQUEST+'，用SOIC-8封装',
                     REQUEST+'，输出接ADC', REQUEST+'，禁止低通']:
            with self.subTest(text=text):
                self.assertIn('error',proposal(text))

    def test_card_binding_and_recompute(self):
        plan = proposal(REQUEST)
        spec = specification(**plan['selected']['arguments'])
        self.assertIn('U1.3',spec['nets']['SIG1'])
        self.assertIn('U1.2',spec['nets']['VDD'])
        swapped = deepcopy(spec)
        for net,old,new in [('VDD','U1.2','U1.5'),('GND','U1.5','U1.2')]:
            wires = swapped['nets'][net]
            wires[wires.index(old)] = new
        with self.assertRaises(ValueError):
            validate_binding(swapped,'signal_chain')
        for field, value in [('footprint','SOT-563'),('pins',{}),('value','MCP6001')]:
            copy = deepcopy(spec)
            next(p for p in copy['components'] if p['ref']=='U1')[field]=value
            with self.assertRaises(ValueError):
                validate_binding(copy,'signal_chain')
        for ref in ['R1','R2']:
            copy = deepcopy(spec)
            next(p for p in copy['components'] if p['ref']==ref)['value']='47000'
            with self.assertRaises(ValueError):
                verify_components(plan['goal'],copy)

    def test_mismatched_source_stops_before_output(self):
        plan = proposal(REQUEST)
        with TemporaryDirectory() as directory:
            knowledge = Mock(config={},config_directory=Path(directory))
            knowledge.read_url.return_value={'evidence':[{'text':'MCP6001 only'}]}
            emit = Mock()
            with self.assertRaisesRegex(ValueError,'未核实'):
                DesignArtifacts(knowledge,emit).build_topology(plan['selected']['arguments'],'demo',plan=plan)
            self.assertEqual(emit.call_args.kwargs['parent_tool'],'build_topology_project')
            self.assertFalse((Path(directory)/'runtime/eg-rag-designs').exists())

    def test_followup_only_carries_explicit_changes(self):
        prev = dict(question=REQUEST,chain_plan=proposal(REQUEST))
        revised = followup(prev,'把截止频率改成500 Hz，重新仿真')
        self.assertEqual(revised['selected']['arguments']['cutoff_hz'],500)
        self.assertEqual(prev['chain_plan']['goal']['cutoff_hz'],1000)
        self.assertIn('error',followup(prev,'供电改为3.3V'))
        self.assertIsNone(followup(prev,'生成另一块PCB'))
        self.assertEqual(followup(prev,'按这个方案生成 PCB'),prev['chain_plan'])

    def test_read_only_and_blocked_turns_do_not_offer_writes(self):
        for q in ('只给方案，'+REQUEST+'，解释一下','生成 PCB，'+REQUEST+'，要求全温，同时解释'):
            def chat(messages,config):
                self.assertNotIn('build_topology_project',[t['function']['name'] for t in tools_for_turn(config)])
                return {'content':'已核对目标。'}
            answer=ask(SimpleNamespace(config={'max_model_calls':1}),q,chat=chat)
            self.assertFalse(answer['designs'])

    def test_explicit_handoff_and_reset_in_graph(self):
        calls = []
        def chat(messages,config):
            calls.append([t['function']['name'] for t in tools_for_turn(config)])
            return {'content':'核对中。'}
        graph = build_graph(SimpleNamespace(config={'max_model_calls':2}),chat,SYSTEM)
        state = graph.invoke({'question':'只给方案，'+REQUEST})
        self.assertFalse(calls)
        state = graph.invoke({**state,'question':'把截止频率改为 500 Hz'})
        self.assertNotIn('build_topology_project',calls[-1])
        state = graph.invoke({**state,'question':'按这个方案生成 PCB'})
        self.assertIn('build_topology_project',calls[-1])
        self.assertEqual(state['chain_plan']['selected']['arguments']['cutoff_hz'],500)
        state = graph.invoke({**state,'question':'你好'})
        self.assertFalse(state['chain_plan'])
        self.assertNotIn('build_topology_project',calls[-1])

    def test_local_preview_and_no_false_delivery(self):
        kb = SimpleNamespace(config={'max_model_calls':1})
        result=ask(kb,'只给方案，'+REQUEST,chat=Mock(side_effect=AssertionError('unexpected model call')))
        self.assertIn('总增益 1.5',result['answer'])
        self.assertFalse(result['designs'])
        result=ask(kb,'生成 PCB，'+REQUEST,chat=lambda *_:{'content':'已生成 PCB。'})
        self.assertIn('没有通过核验',result['answer'])
        self.assertNotIn('error',proposal(REQUEST+'，运行 ngspice 仿真'))

    @unittest.skipUnless(LIBRARY.exists(),'Requires ngspice')
    def test_chat_goal_only_simulation(self):
        def chat(messages,config):
            tool = next(t['function'] for t in tools_for_turn(config) if t['function']['name']=='simulate_topology')
            self.assertEqual(tool['parameters']['required'],['family'])
            return {'tool_calls':[{'id':'plan','function':{'name':'simulate_topology',
                    'arguments':json.dumps({'family':'signal_chain'})}}]}
        result = ask(SimpleNamespace(config={'max_model_calls':1}),'只仿真，'+REQUEST,chat=chat)
        self.assertIn('994.',result['answer'])
        self.assertIn('3.599',result['answer'])
