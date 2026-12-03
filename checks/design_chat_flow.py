"""Real EDA through chat, persisted history, artifact HTTP and failure checks."""
import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

from eg_rag.agent import conversation_history, run_query
from eg_rag.api.web import AgentHTTPServer
from eg_rag.design.chat import DesignArtifacts, ROOT
from eg_rag.knowledge import Knowledge
from eg_rag.tools import execute_tool


class DesignChatFlow(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name).resolve();(self.root/'vault').mkdir()
        import shutil
        (self.root/'vault/器件').mkdir()
        shutil.copy2(ROOT/'vault/器件/TMP117设计规则.md',self.root/'vault/器件/TMP117设计规则.md')
        self.config=self.root/'config.json'
        self.config.write_text(json.dumps({'vault':'vault','database':'runtime/index.db','provider':'deepseek',
            'api_base':'https://api.deepseek.com','api_key':'simulated-key','model':'example-model'}),encoding='utf-8')
        self.kb=Knowledge(self.config)

    def test_invalid_requirements_are_rejected_before_generation(self):
        for arguments in ({'supply_v':6},{'i2c_speed_hz':1000000},{'package':'DSBGA'},{'out':'../secret'},{'i2c_speed_hz':True}):
            with self.assertRaises(ValueError):execute_tool(self.kb,'build_tmp117_schematic',arguments)
        self.assertFalse((self.root/'runtime/eg-rag-designs').exists())

    def test_isolated_chat_advertises_design_tool(self):
        import io
        from eg_rag.integrations.llm import api_chat
        def response(request,**kwargs):
            payload=json.loads(request.data)
            names={t['function']['name'] for t in payload['tools']}
            self.assertIn('build_tmp117_schematic',names)
            self.assertNotIn('write_project_file',names)
            return io.BytesIO(json.dumps({'choices':[{'message':{'role':'assistant','content':'ok'}}]}).encode())
        with patch('eg_rag.integrations.llm.urllib.request.urlopen',side_effect=response):
            api_chat([{'role':'user','content':'生成 TMP117 原理图'}],{**self.kb.config, '_cad_enabled': True})

    def test_tool_failure_is_retained_without_pass_claim(self):
        from types import SimpleNamespace
        with patch('eg_rag.design.chat.subprocess.run',return_value=SimpleNamespace(returncode=2,stdout=b'failure',stderr=b'')):
            design=execute_tool(self.kb,'build_tmp117_schematic',{})
        self.assertEqual(design['status'],'failed');self.assertIn('error',design)
        self.assertNotIn('checks',design);self.assertEqual(design['files'],[])
        self.assertEqual(DesignArtifacts(self.kb).get(design['design_id'])['status'],'failed')

    @unittest.skipUnless((ROOT/'.venv-eda/Scripts/python.exe').exists(),'Prepare the local M0 EDA environment first')
    def test_chat_http_real_build_history_reports_and_boundaries(self):
        def chat(messages,config):
            if messages[-1]['role']=='tool':
                result=json.loads(messages[-1]['content'])
                self.assertEqual(result['status'],'verified')
                return {'content':'固定样例已生成，网表与 ERC 通过。'}
            if messages[-1]['content']=='继续聊点别的':return {'content':'可以。'}
            return {'tool_calls':[{'id':'cad-build','type':'function','function':{'name':'build_tmp117_schematic','arguments':'{}'}}]}
        def run(knowledge,question,**kwargs):
            kwargs['chat'] = chat
            return run_query(knowledge, question, **kwargs)
        server=AgentHTTPServer(('127.0.0.1',0),self.config)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        base=f'http://127.0.0.1:{server.server_port}'
        def request(path,body=None):
            address=base+path+('&' if '?' in path else '?')+'workspace_id=default'
            query=urllib.request.Request(address,data=None if body is None else json.dumps(body).encode(),headers={'Content-Type':'application/json'})
            return opener.open(query,timeout=20)
        try:
            with patch('eg_rag.api.service.run_query',side_effect=run),patch.object(server.service.reviewer,'submit'):
                with request('/api/messages',{'session_id':'schematic-chat','question':'生成 TMP117 原理图并核验'}) as response:job=json.load(response)
                for _ in range(240):
                    with request('/api/jobs/'+job['job_id']) as response:status=json.load(response)
                    if status['status'] in {'failed','completed'}:break
                    time.sleep(.1)
                self.assertEqual(status['status'],'completed',status)
                design=status['result']['designs'][0];identifier=design['design_id']
                self.assertTrue(design['checks']['passed'])
                self.assertEqual(design['checks']['erc_exit_code'],0)
                with request('/api/sessions/schematic-chat') as response:history=json.load(response)
                self.assertEqual(history['messages'][-1]['designs'][0]['design_id'],identifier)
                durable=conversation_history(Knowledge(self.config,overrides={'project_id':'default'}),'schematic-chat')
                self.assertEqual(durable['messages'][-1]['designs'][0]['design_id'],identifier)
                for key,signature in [('pdf',b'%PDF'),('preview',b'<?xml'),('bundle',b'PK'),('erc',b'{'),('comparison',b'{')]:
                    with request(f'/api/designs/{identifier}/files/{key}') as response:self.assertTrue(response.read().startswith(signature),key)
                for bad in ('config.json','..','build.log'):
                    with self.assertRaises(urllib.error.HTTPError):request(f'/api/designs/{identifier}/files/{bad}')
                project=self.root/'project';project.mkdir()
                workspace=server.service.workspaces.create('another',str(project))
                other=DesignArtifacts(server.service.knowledge(workspace['id']))
                with self.assertRaises(ValueError):other.get(identifier)
                store=DesignArtifacts(server.service.knowledge('default'))
                record=store.get(identifier)
                self.assertTrue(Path(record['directory']).is_relative_to(self.root/'runtime'))
                run_query(server.service.knowledge('default'),'继续聊点别的',session_id='schematic-chat',chat=chat)
                history=conversation_history(server.service.knowledge('default'),'schematic-chat')
                self.assertEqual(history['messages'][1]['designs'][0]['design_id'],identifier)
                self.assertEqual(history['messages'][-1]['designs'],[])
                path,_=store.file(identifier,'pdf');path.write_bytes(b'tampered')
                with self.assertRaises(urllib.error.HTTPError):request(f'/api/designs/{identifier}/files/pdf')
        finally:
            server.shutdown();thread.join(timeout=3);server.server_close()

    def test_completed_tool_survives_model_failure_and_resume(self):
        design={'design_id':'fixture-id','status':'verified','files':[]}
        count=0
        def chat(messages,config):
            nonlocal count
            count+=1
            if count==1:return {'tool_calls':[{'id':'once','type':'function','function':{'name':'build_tmp117_schematic','arguments':'{}'}}]}
            raise ValueError('simulated provider failure after CAD')
        with patch('eg_rag.conversation_graph.execute_tool',return_value=design) as tool:
            with self.assertRaises(ValueError):run_query(self.kb,'generate TMP117 schematic',session_id='recover-cad',chat=chat)
            self.assertEqual(tool.call_count,1)
            history=conversation_history(self.kb,'recover-cad')
            self.assertEqual(history['messages'][-1]['designs'],[design])
            from eg_rag.agent import resume_query
            result=resume_query(self.kb,'recover-cad',chat=lambda m,c:{'content':'recovered'})
            self.assertEqual(tool.call_count,1);self.assertEqual(result['designs'],[design])

    @unittest.skipUnless((ROOT/'tools/freerouting/2.6.0/freerouting-cli.exe').exists(),'Prepare the PCB toolchain first')
    def test_real_pcb_chat_and_artifact_http(self):
        arguments={'supply_v':3.3,'i2c_speed_hz':400000,'address':'0x49','alert_mode':'therm'}
        def chat(messages,config):
            if messages[-1]['role']=='tool':return {'content':'PCB 已生成并核验。'}
            return {'tool_calls':[{'id':'pcb-build','type':'function','function':{'name':'build_tmp117_pcb','arguments':json.dumps(arguments)}}]}
        result=run_query(self.kb,'生成 TMP117 电路板',session_id='pcb-delivery',chat=chat)
        prior_id = result['designs'][0]['design_id']
        result = run_query(self.kb, '请按上一版方案生成新的 KiCad 工程并重新核验。',
                           session_id='pcb-delivery', chat=chat)
        design=result['designs'][0]
        self.assertNotEqual(design['design_id'], prior_id)
        self.assertEqual(design['kind'],'tmp117_pcb');self.assertEqual(design['status'],'verified')
        self.assertTrue(design['pcb']['passed']);self.assertEqual(design['pcb']['unconnected_count'],0)
        history=conversation_history(self.kb,'pcb-delivery')
        self.assertEqual(history['messages'][-1]['designs'][0]['design_id'],design['design_id'])
        server=AgentHTTPServer(('127.0.0.1',0),self.config)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        base=f'http://127.0.0.1:{server.server_port}/api/designs/{design["design_id"]}/files/'
        try:
            for key,signature in [('pcb',b'(kicad_pcb'),('pcb_top',b'<?xml'),('pcb_bottom',b'<?xml'),('bundle',b'PK')]:
                with opener.open(base+key+'?workspace_id=default&download=1') as response:
                    self.assertTrue(response.read().startswith(signature),key)
                    self.assertIn('attachment',response.headers.get('Content-Disposition',''))
            with opener.open(base+'drc?workspace_id=default') as response:
                report=json.load(response)
                self.assertEqual(report['violations'],[]);self.assertEqual(report['unconnected_items'],[]);self.assertEqual(report['schematic_parity'],[])
        finally:
            server.shutdown();thread.join(timeout=3);server.server_close()


if __name__=='__main__':unittest.main()
