"""Natural-language design, evidence binding and guarded tool dispatch."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from eg_rag.agent import run_query
from eg_rag.agent.cad_capabilities import cad_kind,check_topology_inputs
from eg_rag.design.pro_planning import bind,candidate,continue_request
from eg_rag.design.board_planner import select
from eg_rag.tools.knowledge import Knowledge
from eg_rag.tools.registry import tools_for_turn
from checks.catalog_flow import fixture

TEXT='想给仪器做块板，帮我用嘉立创专业版画好。电源有 4.5 伏，降到 2.8 V，信号最低 90 mV 最高 1.9 V，采样至少 16 位，I²C 时钟 0.1 MHz，总共 0.07 nF。'
INTENT=dict(blocks=['regulate','sample'],priorities=['accuracy'],supply_v=4.5,output_v=2.8,
            input_min_v=.09,input_max_v=1.9,min_bits=16,speed_khz=100,bus_pf=70)


class PlanningFlow(unittest.TestCase):
    def test_voltage_and_units_bound_to_text(self):
        roles,goal,order=bind(TEXT,INTENT)
        self.assertEqual(roles,['regulate','sample'])
        self.assertEqual(goal['bus_pf'],70)
        self.assertEqual(order,['accuracy'])
        for changed in [dict(input_min_v=90),dict(speed_khz=.1),dict(bus_pf=.07),
                        dict(input_max_v=2.8,output_v=1.9),dict(blocks=['sample']),
                        dict(input_min_v=-.09),dict(supply_v=True),dict(extra='unsupported')]:
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                bind(TEXT,dict(INTENT,**changed))
        for bad in [TEXT.replace('90 mV','-90 mV'),TEXT.replace('0.07 nF','未知'),
                    TEXT+'还要测温',TEXT+'两路差分',TEXT+'还要 1.8 V 供电']:
            with self.subTest(text=bad), self.assertRaises(ValueError):
                bind(bad,INTENT)

    def test_rank_replay_and_untrusted_directive(self):
        self.assertEqual(cad_kind(TEXT),'topology_pcb')
        args=dict(family='multi',intent=INTENT)
        check_topology_inputs(TEXT,args)
        for bad in [dict(family='multi'), dict(args,rail=3.3)]:
            with self.assertRaises(ValueError):
                check_topology_inputs(TEXT,bad)
        table=fixture()
        table['intent']=INTENT
        report={}
        plan=select(TEXT,table,report)
        self.assertEqual(plan['rail'],2.8)
        self.assertEqual(plan['modules']['sample'],'AZ9016')
        self.assertEqual(plan,select(TEXT,json.loads(json.dumps(table))))
        self.assertEqual(INTENT,report['intent'])

    def test_clarification_scope(self):
        q=TEXT.replace('0.07 nF','未知')
        self.assertTrue(candidate(q))
        self.assertFalse(candidate('怎么用嘉立创专业版画原理图？'))
        self.assertFalse(candidate('嘉立创专业版先不要出图，帮我设计思路'))
        for text in ['新项目需要 5 V','取消，0.07 nF','电容 0.07 nF 够吗？','你好']:
            self.assertEqual(continue_request(text,[{'pending_pro':q}]),text)
        self.assertEqual(continue_request('70 pF',[]),'70 pF')

    def test_original_trigger_calls_model_and_reuses_only_pending_question(self):
        from eg_rag.design.chat import DesignArtifacts
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'fixture.json'
            (path.parent/'vault').mkdir()
            path.write_text(json.dumps(dict(vault='vault',database='runtime/index.db',provider='deepseek')),encoding='utf8')
            kb=Knowledge(path)
            kb.index()
            question='生成嘉立创专业版同板 PCB，'+TEXT.replace('0.07 nF','未知')
            calls=[]
            def chat(messages,config,**kwargs):
                calls.append(messages[-1])
                schemas=tools_for_turn(config)
                self.assertEqual(len(schemas),1)
                self.assertIn('intent',schemas[0]['function']['parameters']['required'])
                if len(calls)==1:
                    return {'content':'还缺一项参数。请告诉我总线电容的估计值。'}
                return {'tool_calls':[dict(id='real-model-id',type='function',function={
                    'name':'build_topology_project','arguments':json.dumps(dict(family='multi',intent=INTENT))})]}
            with patch.object(DesignArtifacts,'build_topology',side_effect=ValueError('商城无报价')) as build:
                first=run_query(kb,question,chat=chat,session_id='native')
                self.assertIn('电容',first['answer'])
                build.assert_not_called()
                second=run_query(kb,'总共 70 pF，继续。',chat=chat,session_id='native')
                self.assertIn('商城无报价',second['answer'])
                self.assertEqual(len(calls),2)
                self.assertIn('4.5 伏',build.call_args.kwargs['request'])
                self.assertEqual(build.call_args.args[0]['intent'],INTENT)
