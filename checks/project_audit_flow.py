"""Regressions for tool dispatch, boundaries and state found during the project audit."""
import importlib.util
import io
import json
from pathlib import Path
from contextlib import redirect_stdout
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from eg_rag.api.service import AgentService
from eg_rag.circuit_review import calculate
from eg_rag.harness import design_enabled
from eg_rag.knowledge import Knowledge
from eg_rag.memory.tasks import Tasks
from eg_rag.observability import Monitor
from eg_rag.quality import OnlineReviewer
from eg_rag.task_agent import TaskAgent
from eg_rag.tools import execute_tool

ROOT = Path(__file__).resolve().parents[1]


class ProjectAuditFlow(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root/'notes').mkdir()
        (self.root/'notes/facts.md').write_text('# Principle\nGain is conditional.', encoding='utf-8')
        config = self.root/'public-fixture.json'
        config.write_text(json.dumps({'vault':'notes','database':'index.db'}), encoding='utf-8')
        self.kb = Knowledge(config)
        self.kb.index()

    def test_common_dispatch_retains_source_and_calculation(self):
        hit = self.kb.search('Gain')[0]
        arguments = {'claim':'Gain is 1', 'source_id':hit['id'], 'quote':'Gain is conditional.',
                     'source_kind':'principle', 'assumptions':'Linear feedback',
                     'calculation':'noninverting_gain', 'inputs':{'rf_ohm':0,'rg_ohm':10000}}
        with self.assertRaisesRegex(ValueError, '本轮'):
            execute_tool(self.kb,'review_circuit_claim',arguments)
        result = execute_tool(self.kb,'review_circuit_claim',arguments,context={'evidence':{hit['id']:hit}})
        self.assertEqual(result['calculation']['result']['gain_v_per_v'],1)
        self.assertEqual(result['document_hash'],hit['document_hash'])
        task = TaskAgent.__new__(TaskAgent)
        task.store = Tasks(self.root/'tasks.db')
        saved = task.store.create('default',{'goal':'Explain'})
        task.store.update(saved['task_id'],lambda value:value['rounds'].append({'tools':[]}))
        task.record(saved['task_id'],1,'tool_result',name='review_circuit_claim',arguments=arguments,result=result)
        restored = task.store.get(saved['task_id'])['rounds'][0]['tools'][0]['result']
        self.assertEqual(restored['calculation'],result['calculation'])
        self.assertEqual(restored['quote'],result['quote'])

    def test_missing_tool_arguments_produce_recoverable_errors(self):
        for name in ('read_project_file','write_project_file'):
            with self.assertRaisesRegex(ValueError, '缺少参数'):
                execute_tool(self.kb,name,{})

    def test_search_parameters_cannot_remove_result_limit(self):
        for method in (self.kb.search,self.kb.lexical_search):
            for value in (True,1.5,0,21):
                with self.assertRaises(ValueError):
                    method('Gain',limit=value)
            with self.assertRaises(ValueError):
                method([],limit=1)
            with self.assertRaises(ValueError):
                method('Gain',page=False)

    def test_design_followup_survives_discussion_but_stops_at_new_device(self):
        turns = [{'question':'生成 TMP117 原理图','designs':[{'design_id':'previous','kind':'tmp117_design'}]},
                 {'question':'这里的电容是干什么的','designs':[]}]
        self.assertTrue(design_enabled({'question':'改成 400 kHz','turns':turns}))
        turns.append({'question':'改用 ADS1115','designs':[]})
        self.assertFalse(design_enabled({'question':'改成 400 kHz','turns':turns}))
        request = '请按上一版方案生成新的 KiCad 工程并重新核验。'
        self.assertTrue(design_enabled({'question': request, 'turns': turns[:-1]}))
        self.assertFalse(design_enabled({'question': request, 'turns': turns}))
        self.assertFalse(design_enabled({'question': request, 'turns': []}))
        self.assertFalse(design_enabled({'question': '先给 PCB 方案，不用实际生成工程。', 'turns': turns[:-1]}))
        self.assertFalse(design_enabled({'question': '设计「控制板」，生成 KiCad 工程。', 'turns': turns[:-1]}))
        result = calculate('i2c_pullup',dict(pullup_ohm=4700,bus_pf=50,tolerance_pct=0,
                           rise_limit_ns=300,vpull_v=3.3,vol_max_v=0,iol_ma=3))
        self.assertTrue(result['result']['within_limits'])

    def test_jobs_are_scoped_and_connection_probe_has_no_tools(self):
        service = AgentService.__new__(AgentService)
        service.lock = threading.Lock()
        service.jobs = {'job':{'workspace_id':'one'}}
        self.assertEqual(service.job('job','one')['workspace_id'],'one')
        with self.assertRaisesRegex(ValueError,'当前项目'):
            service.job('job','two')
        service.settings = SimpleNamespace(read=lambda:{'model':'fixture'})
        with patch('eg_rag.api.service.api_chat',return_value={'content':'ok'}) as client:
            self.assertTrue(service.connection()['connected'])
            self.assertFalse(client.call_args.kwargs['allow_tools'])

    def test_malformed_deliverables_and_closed_review_fail_cleanly(self):
        store = Tasks(self.root/'tasks.db')
        with self.assertRaises(ValueError):
            store.create('default',{'goal':'Explain','deliverable':[]})
        with self.assertRaises(ValueError):
            Monitor(self.root/'monitor.db').feedback('missing',[])
        task = TaskAgent.__new__(TaskAgent)
        task.json_call = lambda *args:{'steps':['Explain'],'criteria':[],'deliverable':[]}
        with self.assertRaises(ValueError):
            task.plan({'goal':'Explain','acceptance':'','deliverable':'auto','task_id':'id'},self.kb)
        reviewer = OnlineReviewer.__new__(OnlineReviewer)
        reviewer.monitor = SimpleNamespace(run=lambda _: {'status':'completed','answer':'ok'})
        reviewer.lock = threading.Lock()
        reviewer.stop = threading.Event()
        reviewer.stop.set()
        with self.assertRaisesRegex(ValueError,'关闭'):
            reviewer.submit('run',{'online_review_enabled':True})

    def test_validation_script_import_and_help_have_no_runtime_side_effects(self):
        with patch('eg_rag.knowledge.Knowledge',side_effect=AssertionError('Unexpected knowledge load')):
            for name in ('validate_engineering_answers','validate_engineering_retrieval','validate_agent_harness'):
                spec = importlib.util.spec_from_file_location(name,ROOT/'scripts'/f'{name}.py')
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                with patch('sys.argv',[name,'--help']), redirect_stdout(io.StringIO()):
                    with self.assertRaises(SystemExit) as result:
                        module.main()
                    self.assertEqual(result.exception.code,0)

    def test_lora_invalid_budgets_fail_before_loading_model(self):
        import sys
        with patch.object(sys,'path',[str(ROOT/'scripts'),*sys.path]):
            spec = importlib.util.spec_from_file_location('audit_lora_local',ROOT/'scripts/lora_local.py')
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        for options in (['train','--max-steps','0'], ['train','--max-length','0'],
                        ['evaluate','--new-tokens','0'], ['evaluate','--new-tokens','512']):
            arguments = ['lora_local',*options,'--model',str(self.root),'--out',str(self.root/'new-output')]
            with patch('sys.argv',arguments), patch.object(module,'run') as run, patch('sys.stderr',io.StringIO()):
                with self.assertRaises(SystemExit) as result:
                    module.main()
                self.assertEqual(result.exception.code,2)
                run.assert_not_called()
