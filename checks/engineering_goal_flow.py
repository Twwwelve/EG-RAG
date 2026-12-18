"""Goal-mode CAD tests with a local model double and real KiCad artifacts."""
import json
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from eg_rag.agent.cad_capabilities import cad_kind, check_revision_inputs, check_topology_inputs, topology_family
from eg_rag.agent.task_agent import TaskAgent
from eg_rag.design.chat import DesignArtifacts, ROOT
from eg_rag.tools.knowledge import Knowledge
from eg_rag.tools.registry import tools_for_turn


def call(tool, **args):
    return {'tool_calls':[{'id':tool,'function':{'name':tool,'arguments':json.dumps(args)}}]}


class EngineeringGoals(unittest.TestCase):
    def test_reject_conflicting_model_or_tool_values(self):
        self.assertEqual(cad_kind('生成 TMP102 的 LDO PCB'),'unsupported_cad')
        self.assertIsNone(cad_kind('导入 CSV 数据到 Python 项目'))
        self.assertIsNone(cad_kind('修改项目测试脚本'))
        check_topology_inputs('5 V 转 3300 mV，负载0.05 A',dict(family='ldo',supply_v=5,output_v=3.3,load_ma=50))
        for request,bad in [
            ('5 V 转 1.8 V，负载 50 mA',dict(family='ldo',supply_v=5,output_v=3.3,load_ma=50)),
            ('增益3倍，输入 200 mV 到 1 V',dict(family='amplifier',gain=3,input_min_v=.1,input_max_v=1)),
            ('速率0.4 MHz，总线电容0.10 nF',dict(family='i2c_temperature',speed_khz=100,bus_pf=100)),
            ('地址0x49',dict(family='i2c_temperature'))]:
            with self.assertRaises(ValueError):
                check_topology_inputs(request,bad)

    def test_revision_value_and_reference_must_match(self):
        q = '将 C2 改成 4700 nF，R10 设为 4.7 kΩ'
        args = {'operations':[{'op':'set_value','ref':'C2','value':'4.7uF'},
                             {'op':'set_value','ref':'R10','value':'4700'}]}
        check_revision_inputs(q,args)
        for incorrect in (q.replace('C2','C3'),q.replace('nF','pF')):
            with self.assertRaises(ValueError):
                check_revision_inputs(incorrect,args)

    def test_select_from_request_not_planner(self):
        for text, target in [('生成同相放大器 PCB','amplifier'), ('画 TMP102 的原理图','i2c_temperature'),
                             ('生成 TLV75533PDBVR KiCad 工程','ldo')]:
            self.assertEqual(cad_kind(text),'topology_pcb')
            self.assertEqual(topology_family(text),target)
        self.assertEqual(cad_kind('生成 LM358 同相放大器 PCB'),'unsupported_cad')
        self.assertEqual(cad_kind('导入现有 TMP117 工程并重新布线'),'kicad_revision')
        self.assertIsNone(cad_kind('只解释如何生成 LDO 电路图'))
        self.assertNotIn('build_topology_project',[t['function']['name'] for t in tools_for_turn({'_engineering':True})])

    @unittest.skipUnless((ROOT/'tools/freerouting/2.6.0/freerouting-cli.exe').exists(),'Requires PCB toolchain')
    def test_generate_import_edit_and_revalidate(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        (root/'notes').mkdir()
        config = root/'fixture.json'
        config.write_text(json.dumps({'vault':'notes','database':'db.sqlite'}),encoding='utf8')
        kb = Knowledge(config, overrides={'project_id':'fixture'})
        kb.index()
        agent = TaskAgent(root, lambda _:kb)
        self.addCleanup(agent.close)

        def task(goal, steps):
            def client(messages, config, *, allow_tools=True):
                if not allow_tools:
                    data = json.loads(messages[-1]['content'])
                    result = {'steps':['执行'],'criteria':[],'deliverable':'text'}
                    if 'criteria' in data:
                        result = {'checks':[{'id':'1','passed':True,'evidence':'tool'}],
                                  'blocked_reason':'','next_action':''}
                    return {'content':json.dumps(result)}
                if steps:
                    name, args = steps.pop(0)
                    self.assertIn(name,[t['function']['name'] for t in tools_for_turn(config)])
                    return call(name,**args)
                return {'content':'检查已结束。'}
            agent.chat = client
            identifier = agent.create('default',{'goal':goal,'max_iterations':1})['task_id']
            limit = time.monotonic()+300
            while identifier in agent.pending and time.monotonic()<limit:
                time.sleep(.1)
            result = agent.store.get(identifier)
            self.assertEqual(result['status'],'completed',(result['summary'],result['gate'],
                [event['result'].get('error') for turn in result['rounds'] for event in turn['tools']]))
            return result

        with patch.object(Knowledge,'read_url',return_value={'evidence':[{'id':'c'*24,'text':'MCP6001R isolated fixture'}]}):
            with_simulation = (ROOT/'tools/kicad/10.0/bin/ngspice.dll').is_file()
            if with_simulation:
                planned = task('生成一块 PCB，供电 5 V，把 0.4 到 2.4 V 的信号映射到 0.6 到 3.6 V，要求一阶低通截止频率 1 kHz，同时仿真。',[
                    ('build_topology_project',dict(family='signal_chain'))])
                gate = planned['gate']
                self.assertEqual([b['kind'] for b in gate['blocks']],['lowpass','amplifier'])
                self.assertAlmostEqual(gate['simulation']['measured']['output_max_v'],3.6,places=4)
                self.assertEqual(gate['goal']['input_min_v'],.4)
                planned['goal'] = planned['goal'].replace('3.6 V','3.8 V')
                self.assertFalse(agent.gate(planned,kb)['passed'])
                planned['goal'] = planned['goal'].replace('3.8 V','3.6 V')
                DesignArtifacts(kb).file(gate['design_id'],'plan')[0].write_text('{}',encoding='utf8')
                self.assertFalse(agent.gate(planned,kb)['passed'])
                chain = task('生成一块 PCB，供电 5 V，输入 0.4 到 2.4 V，先分压到一半，再 RC 低通，截止频率 1 kHz，最后同相放大 3 倍，同时仿真。',[
                    ('build_topology_project',dict(family='signal_chain',supply_v=5,input_min_v=.4,input_max_v=2.4,
                       stages=['divider','lowpass','amplifier'],ratio=.5,gain=3,cutoff_hz=1000))])
                proof = chain['gate']
                self.assertEqual([b['kind'] for b in proof['blocks']],['divider','lowpass','amplifier'])
                self.assertAlmostEqual(proof['simulation']['measured']['gain'],1.5,places=4)
                self.assertAlmostEqual(proof['simulation']['measured']['cutoff_hz'],1000,delta=50)
                store = DesignArtifacts(kb)
                circuit = store.file(proof['design_id'],'circuit')[0]
                circuit.write_text('{}')
                self.assertFalse(agent.gate(chain,kb)['passed'])
            goal = '生成 5V 转 3.3V 的 LDO 电路板，负载 50 mA' + ('，同时仿真输出电容压降' if with_simulation else '')
            build = task(goal,[
                ('build_topology_project',dict(family='ldo',supply_v=5,output_v=3.3,load_ma=50))])
        store = DesignArtifacts(kb)
        design = store.get(build['gate']['design_id'])
        self.assertEqual(design['family'],'ldo')
        if with_simulation:
            report = build['gate']['simulation']
            self.assertAlmostEqual(report['measured']['drop_mv'], 50/2.2, places=4)
            with zipfile.ZipFile(store.file(design['design_id'],'bundle')[0]) as archive:
                self.assertTrue({'simulation.cir','waveform.csv','reports/simulation.json'} <= set(archive.namelist()))
            waveform = store.file(design['design_id'],'waveform')[0]
            self.assertIn('time_s,output_v',waveform.read_text())
            waveform.write_text('truncated')
            self.assertFalse(agent.gate(build,kb)['passed'])
        self.assertEqual(design['pcb']['unconnected_count'],0)
        source = store.file(design['design_id'],'schematic')[0]
        kb.config['project_directory'] = str(source.parent)
        base = task('导入 KiCad 工程稳压板，运行 ERC 和 DRC',[
            ('import_kicad_project',dict(name='稳压板',path=source.name))])
        edit = task('续做 KiCad 工程稳压板，C2 改为 4.7uF，重新跑 ERC 和 DRC',[
            ('inspect_kicad_project',dict(name='稳压板')),
            ('edit_kicad_project',dict(name='稳压板',revision=base['gate']['design_id'],
                                       operations=[{'op':'set_value','ref':'C2','value':'4.7uF'}]))])
        self.assertEqual(edit['gate']['parent_revision'],base['gate']['design_id'])
        self.assertEqual(edit['gate']['changed_pins'],[])
        self.assertFalse(agent.gate(base,kb)['passed'])
        store.file(edit['gate']['design_id'],'drc')[0].write_text('{}',encoding='utf8')
        self.assertFalse(agent.gate(edit,kb)['passed'])
