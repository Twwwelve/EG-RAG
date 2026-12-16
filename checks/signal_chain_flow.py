"""Composition tests with deterministic planning, independent formulas and real ngspice."""
import itertools
import json
import math
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from eg_rag.agent import ask
from eg_rag.agent.cad_capabilities import check_topology_inputs, topology_family
from eg_rag.design.m0 import validate_spec
from eg_rag.design.simulation import simulate
from eg_rag.design.topologies import specification, run
from eg_rag.integrations.ngspice_worker import LIBRARY
from eg_rag.tools.registry import tools_for_turn

REQUEST = dict(family='signal_chain', stages=['divider','lowpass','amplifier'], supply_v=5,input_min_v=.4,input_max_v=2.4,gain=3,ratio=.5,cutoff_hz=1000)
QUESTION = '生成一块 PCB，供电 5 V，输入 0.4 到 2.4 V，先分压到一半，再 RC 低通，截止频率 1 kHz，最后同相放大 3 倍，同时仿真。'


class SignalChain(unittest.TestCase):
    def test_routing_and_conditions(self):
        self.assertEqual(topology_family(QUESTION),'signal_chain')
        self.assertIsNone(topology_family(QUESTION+'用 LM358'))
        self.assertIsNone(topology_family(QUESTION.replace('低通','高通')))
        check_topology_inputs(QUESTION,REQUEST)
        check_topology_inputs('使用 MCP6001R，'+QUESTION,REQUEST)
        with self.assertRaises(ValueError):
            check_topology_inputs(QUESTION.replace('截止频率','采样率'),REQUEST)
        for edit in (dict(stages=['lowpass','divider','amplifier']),dict(gain=1.5),
                     dict(ratio=.2),dict(cutoff_hz=1),dict(input_max_v=2),dict(supply_v=3.3)):
            with self.assertRaises(ValueError):
                check_topology_inputs(QUESTION,{**REQUEST,**edit})
        with self.assertRaises(ValueError):
            check_topology_inputs(QUESTION.replace('截止频率 1 kHz',''),REQUEST)

    def test_placement_failure_is_preserved(self):
        with TemporaryDirectory() as directory, patch('eg_rag.design.topologies.build',
                return_value={'passed':True,'netlist_passed':True}), patch('eg_rag.design.topologies.build_board',
                side_effect=ValueError('KiCad 布局与 DSN 导出失败，退出码 3221226505。')):
            report = run(Path(directory),REQUEST)
            self.assertFalse(report['passed'])
            self.assertTrue(report['netlist_passed'])
            self.assertIn('3221226505',report['pcb']['stage_error'])

    def test_source_impedance_in_cutoff(self):
        spec = specification(**REQUEST)
        parts = validate_spec(spec)
        top,bottom,r = [float(parts[ref]['value']) for ref in ('R1','R2','R3')]
        cap = float(parts['C1']['value'].removesuffix('nF'))*1e-9
        expected = 1/(2*math.pi*cap*(r+top*bottom/(top+bottom)))
        self.assertAlmostEqual(expected,spec['calculations']['cutoff_hz'])
        self.assertAlmostEqual(expected,1000,delta=50)
        self.assertGreater(abs(1/(2*math.pi*r*cap)-1000),50)
        self.assertEqual(set(spec['nets']['SIG1']),{'R1.2','R2.1','R3.1'})

    def test_reject_saturation_unreachable_and_untrusted_stages(self):
        self.assertAlmostEqual(specification(**{**REQUEST,'gain':1.08})['calculations']['stage_gain'],1.08)
        for edit in (dict(stages=['amplifier','divider','lowpass']),dict(stages=['amplifier','amplifier']),
                     dict(stages=['amplifier','.control']),dict(stages=[{},'amplifier']),dict(ratio=0),
                     dict(cutoff_hz=float('nan')),dict(gain=11.01),dict(load=1),dict(gain=False)):
            with self.assertRaises(ValueError):
                specification(**{**REQUEST,**edit})

    @unittest.skipUnless(LIBRARY.exists(),'Requires ngspice')
    def test_permutations_solve_against_actual_passives(self):
        for stages in itertools.permutations(REQUEST['stages']):
            with self.subTest(stages=stages):
                result = simulate({**REQUEST,'input_max_v':1.2,'stages':list(stages)})
                self.assertTrue(result['passed'])
                self.assertAlmostEqual(result['measured']['gain'],1.5,delta=.001)
                self.assertAlmostEqual(result['measured']['cutoff_hz'],1000,delta=50)

    @unittest.skipUnless(LIBRARY.exists(),'Requires ngspice')
    def test_standalone_buffer_in_chat(self):
        def chat(messages,config):
            schema = next(t['function'] for t in tools_for_turn(config) if t['function']['name']=='simulate_topology')
            self.assertIn('stages',schema['parameters']['required'])
            args = dict(family='signal_chain',supply_v=3.3,gain=1,stages=['lowpass','amplifier'],
                        input_min_v=.2,input_max_v=2.5,cutoff_hz=500)
            return {'tool_calls':[{'id':'buffer','function':{'name':'simulate_topology','arguments':json.dumps(args)}}]}
        result = ask(SimpleNamespace(config={'max_model_calls':1}),
                     '只仿真，供电 3.3 V，输入 200 mV 到 2.5 V，先 RC 低通截止频率 500 Hz，再接电压跟随器',chat=chat)
        self.assertIn('截止频率',result['answer'])
        self.assertEqual(len(result['usage']),1)
