"""Regression checks for role assignment, binding, manual selection and board feedback."""
import json
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import patch

from eg_rag.agent.cad_capabilities import cad_kind, topology_family, check_topology_inputs
from eg_rag.design.board_checks import addresses, audit_board
from eg_rag.design.board_planner import select
from eg_rag.design.topologies import specification
from eg_rag.tools.electrical_limits import Limits
from eg_rag.tools.registry import tools_for_turn
from scripts.verify_multi import CASES, EXPECTED


class MultiDevice(TestCase):
    def test_roles_are_composed_on_one_board(self):
        for name,text in CASES:
            with self.subTest(name=name):
                self.assertEqual(cad_kind(text),'topology_pcb')
                self.assertEqual(topology_family(text),'multi')
                args=select(text)
                self.assertEqual(set(args['modules']),EXPECTED[name])
                s=specification(**args)
                self.assertEqual(len(s['ports']),len(EXPECTED[name]))
                self.assertEqual(set(s['layout']),{p['ref'] for p in s['components']})
                self.assertEqual(len(s['layout']),len(set(s['layout'].values())))
                self.assertEqual(sum(pin.startswith('R') for pin in s['nets']['SDA']),1)
                for p in s['ports'].values():
                    self.assertIn(p['pins']['gnd'],s['nets']['GND'])
                    if 'vdd' in p['pins']:
                        self.assertIn(p['pins']['vdd'],s['nets']['VDD'])
                if 'amplify' in args['modules']:
                    self.assertEqual(sum(pin.startswith('U') for pin in s['nets']['BUFFER']),2)

    def test_no_model_overrides_and_unsupported_constraints(self):
        check_topology_inputs(CASES[0][1],{'family':'multi'})
        with self.assertRaises(ValueError):
            check_topology_inputs(CASES[0][1],{'family':'multi','rail':1.2})
        schema=next(t['function']['parameters'] for t in tools_for_turn({'_topology_family':'multi'})
                    if t['function']['name']=='build_topology_project')
        self.assertEqual(set(schema['properties']),{'family'})
        for text in [CASES[1][1].replace('1.4 V','2.5 V'),CASES[0][1]+' 用 ZZ9999',
                     CASES[2][1].replace('3.0 V','1.2 V'),CASES[2][1].replace('130 pF','未定')]:
            with self.assertRaises(ValueError):
                select(text)

    def test_off_board_is_distinct(self):
        self.assertEqual(topology_family('生成同相放大器 PCB，输出接 ADC'),'amplifier')
        text=CASES[1][1].replace('接 ADC','输出接 ADC')
        self.assertEqual(set(select(text)['modules']),{'amplify','sample'})
        self.assertEqual(topology_family(text.replace('输出接 ADC','输出接外部 ADC')),'amplifier')

    def test_both_address_table_orders_and_missing_rows(self):
        for raw in ['GND 1011100b\nVDD 1011101b','1011100 Ground\n1011101 V+']:
            hit=dict(text='Target address\n'+raw,id='abc',page=3,document_hash='test')
            self.assertEqual(addresses(Limits([hit],'sample')),{'GND':92,'VDD':93})
        self.assertFalse(addresses(Limits([],'sample')))

    def test_changes_only_free_parameters_on_rebuild(self):
        class Fixture:
            sources={}
            def bound(self,*a):return 200
            def __init__(self,ref):self.ref=ref
            def supply(self,*a):return (1,6)
            def expression(self,*a):return ()
        with tempfile.TemporaryDirectory() as tmp:
            d=Path(tmp)
            (d/'reports').mkdir()
            def run(args):
                s=specification(**args)
                nets={pin:n for n,pins in s['nets'].items() for pin in pins}
                nets.update({pin:'NC' for pin in s['no_connect']})
                values={p['ref']:p['value'] for p in s['components']}
                f=dict(nets=nets,components=values,requirements=args['goal'],netlist_sha256='x')
                (d/'circuit.json').write_text(json.dumps(s))
                (d/'reports/engineering-facts.json').write_text(json.dumps(f))
                docs={r:Fixture(p) for r,p in args['modules'].items()}
                with patch('eg_rag.design.board_checks.addresses',return_value={'GND':91,'VDD':92}),patch(
                    'eg_rag.design.board_checks.bus_limits',return_value=dict(vol=.4,vil=.8,rise=300,clock=400,sink=3)):
                    return audit_board(d,args,docs)
            plan=select(CASES[0][1])
            first,revision=run(plan)
            self.assertEqual(first['status'],'incompatible')
            self.assertEqual(plan['goal'],revision['goal'])
            self.assertEqual(plan['modules'],revision['modules'])
            self.assertNotEqual(plan['straps'],revision['straps'])
            self.assertLess(revision['pullup'],plan['pullup'])
            second,next_plan=run(revision)
            self.assertEqual(second['status'],'within_limits')
            self.assertIsNone(next_plan)
            blocked,revision=run(select(CASES[-1][1]))
            self.assertEqual(blocked['status'],'incompatible')
            self.assertIsNone(revision)
