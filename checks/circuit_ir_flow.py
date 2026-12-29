"""Graph, constraint and netlist checks independent of the network and CAD installs."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from eg_rag.agent import run_query
from eg_rag.design.circuit_ir import compile_spec,connections
from eg_rag.design.ir_checks import audit
from eg_rag.design.pro_planning import candidate
from eg_rag.integrations.pro import payload,verify
from eg_rag.tools.knowledge import Knowledge
from eg_rag.tools.registry import tools_for_turn

TEXT='帮我在嘉立创专业版完成原理图和 PCB。3.3 V 供电，两路模拟输入均为 0.2 到 1.4 V，独立跟随后交给 16 位 ADC，100 kHz，61 pF。'


def graph():
    return dict(version=1,rails=[dict(net='P',v=3.3)],speed_khz=100,bus_pf=61,
                inputs=[dict(net=k,low=.2,high=1.4) for k in ('A','B')],
                parts=[dict(ref=r,value=k,pins=n.split()) for r,k,n in [
                    ('J1','J6','P GND A B SCL SDA'),
                    ('U1','MCP6001R','X P A X GND'),
                    ('U2','MCP6001R','Y P B Y GND'),
                    ('U3','ADS1115IDGSR','GND NC GND GND Y GND X P SDA SCL'),
                    ('C1','100nF','P GND'),('C2','100nF','P GND'),('C3','100nF','P GND'),
                    ('R1','4700','P SCL'),('R2','4700','P SDA')]])


class GraphFlow(unittest.TestCase):
    def test_physical_graph_to_both_backends(self):
        ir=graph()
        snap=deepcopy(ir)
        report=audit(ir,TEXT)
        self.assertEqual(report['ranges']['X'],[.2,1.4])
        spec=compile_spec(ir)
        parts={p['ref']:p['nets'] for p in payload(spec)['parts']}
        self.assertEqual(parts['U3']['7'],'X')
        self.assertEqual(parts['U3']['5'],'Y')
        self.assertEqual(parts['U3']['2'],'')
        self.assertEqual(ir,snap)
        self.assertEqual(len(spec['layout']),len(ir['parts']))
        self.assertEqual(len(set(spec['layout'].values())),len(ir['parts']))
        self.assertEqual(len(spec['nets']['P']),9)
        facts=dict(nets=connections(ir),components={p['ref']:p['value'] for p in spec['components']},
                   netlist_sha256='example')
        audit(ir,TEXT,actual=facts)
        facts['nets']['U3.5']='X'
        with self.assertRaisesRegex(ValueError,'回读'):
            audit(ir,TEXT,actual=facts)

    def test_closed_contract(self):
        for mutation in [
            lambda p:p.update(extra=42),
            lambda p:p.update(version=True),
            lambda p:p['rails'][0].update(v=float('nan')),
            lambda p:p['parts'][2].update(ref='U1'),
            lambda p:p['parts'][1].update(value='../something'),
            lambda p:p['parts'][0]['pins'].append('A'),
            lambda p:p['parts'][3]['pins'].__setitem__(2,'P'),
            lambda p:p['parts'][2]['pins'].__setitem__(0,'X'),
            lambda p:p['parts'][3]['pins'].__setitem__(1,'A'),
            lambda p:p['parts'][1]['pins'].__setitem__(2,'Y'),
            lambda p:p['parts'][1]['pins'].__setitem__(2,'X;bad'),
            lambda p:p['parts'][-1].update(value='20k'),
            lambda p:p['parts'].pop(5),
            lambda p:p.update(bus_pf=60),
            lambda p:p['inputs'][0].update(low=.1),
        ]:
            ir=graph()
            mutation(ir)
            with self.subTest(ir=ir),self.assertRaises(ValueError):
                audit(ir,TEXT)
                compile_spec(ir)

    def test_binding(self):
        for q in [TEXT.replace('61 pF','0.061 nF'),TEXT.replace('0.2 到 1.4 V','200 到 1400 mV')]:
            audit(graph(),q)
        for q in [TEXT+'需要测温',TEXT+'5 V',TEXT+'差分',TEXT+'增益 2 倍',TEXT.replace('16 位','24 位'),TEXT+'接 AIN0']:
            with self.subTest(q=q),self.assertRaises(ValueError):
                audit(graph(),q)

    def test_untrusted_readback(self):
        ir=graph()
        spec=compile_spec(ir)
        nets=connections(ir)
        result=dict(readback={'原理图':nets,'PCB':nets.copy()},schPins=len(nets),pcbPins=len(nets),
                    parts=len(ir['parts']),name='ir',tracks=80,route='completed',drc=True,schDrc=True,issues=[],
                    details=dict(state='passed',failedItems=0,totalCount=0,violations=[]))
        verify(result,spec)
        result['readback']['PCB']['U3.5']='X'
        with self.assertRaisesRegex(ValueError,'回读'):
            verify(result,spec)

    def test_cascade_and_current_limits(self):
        ir=graph()
        ir['inputs'].pop()
        ir['parts'][0].update(value='J5',pins=['P','GND','A','SCL','SDA'])
        ir['parts'][2]['pins'][2]='X'
        ir['parts'][3]['pins'][6]='GND'
        question=TEXT.replace('两路','一路').replace('独立跟随','两级串联跟随')
        report=audit(ir,question)
        self.assertEqual(report['ranges']['Y'],[.2,1.4])
        self.assertEqual(json.loads(json.dumps(report)),report)
        # Keep A terminated so the test isolates the cycle from the separate dangling-pin check.
        ir['parts'][3]['pins'][6]='A'
        ir['parts'][1]['pins'][2]='Y'
        with self.assertRaisesRegex(ValueError,'环路'):
            audit(ir,question)

    def test_multirail(self):
        q='5 V 电源稳压到 2.8 V 和 3.3 V，各带一个运放。两路信号 0.22～1.3 V 分别跟随。不要数字采样。'
        ir=dict(version=1,rails=[dict(net=k,v=v) for k,v in [('VIN',5),('A',2.8),('B',3.3)]],
                speed_khz=0,bus_pf=0,inputs=[dict(net=k,low=.22,high=1.3) for k in ('M','N')],
                parts=[dict(ref=r,value=k,pins=n.split()) for r,k,n in [
                ('J1','J6','VIN GND M N P Q'),
                ('U1','TLV75528PDBVR','VIN GND VIN NC A'),
                ('U2','TLV75533PDBVR','VIN GND VIN NC B'),
                ('U3','MCP6001R','P A M P GND'),('U4','MCP6001R','Q B N Q GND'),
                ('C1','2.2uF','VIN GND'),('C2','2.2uF','A GND'),('C3','2.2uF','VIN GND'),
                ('C4','2.2uF','B GND'),('C5','100nF','A GND'),('C6','100nF','B GND')]])
        self.assertEqual(audit(ir,q)['rail_sources'],dict(VIN='external',A='U1',B='U2'))
        compile_spec(ir)
        for index,pin,name in [(2,4,'A'),(1,2,'B'),(3,1,'B'),(1,0,'A')]:
            broken=deepcopy(ir)
            broken['parts'][index]['pins'][pin]=name
            with self.assertRaises(ValueError):
                audit(broken,q)

    def test_agent_dispatch_no_template(self):
        self.assertTrue(candidate(TEXT))
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'fixture.json'
            (path.parent/'vault').mkdir()
            path.write_text(json.dumps(dict(vault='vault',database='runtime/index.db',provider='deepseek')),encoding='utf8')
            kb=Knowledge(path)
            kb.index()
            calls=[]
            def chat(messages,config,**kwargs):
                schema,=tools_for_turn(config)
                fields=schema['function']['parameters']['properties']['intent']['required']
                self.assertIn('parts',fields)
                ir=graph()
                if not calls:
                    ir['parts'][3]['pins'][2]='P'
                calls.append(ir)
                return {'tool_calls':[dict(id='call'+str(len(calls)),type='function',function=dict(
                    name='build_topology_project',arguments=json.dumps(dict(family='multi',intent=ir))))]}
            with patch('eg_rag.design.ir_build.build',side_effect=ValueError('商城无报价')) as build:
                result=run_query(kb,TEXT,chat=chat,session_id='ir')
            self.assertIn('商城无报价',result['answer'])
            self.assertEqual(len(calls),2)
            build.assert_called_once()
            self.assertEqual(build.call_args.args[1],graph())
