"""Isolated HTTP round trip from a design goal through a restart to a KiCad ZIP."""
from contextlib import contextmanager
from io import BytesIO
import importlib.util
import json
import logging
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.request import build_opener, ProxyHandler, Request
from xml.etree import ElementTree
from zipfile import ZipFile

from checks.pdf_retrieval_flow import example_pdf
from eg_rag.api.web import AgentHTTPServer
from eg_rag.design.chat import ROOT
from eg_rag.design.m0 import compare_netlist
from eg_rag.design.planning import verify_components
from eg_rag.integrations import cloud
from eg_rag.tools.knowledge import Knowledge


@contextmanager
def web_client(config):
    """Use the real loopback endpoints and the same work directory after a restart."""
    with AgentHTTPServer(('127.0.0.1',0),config) as server, patch.object(server.service.reviewer,'submit'):
        thread = threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        opener = build_opener(ProxyHandler({}))
        def request(path,body=None):
            req = Request(f'http://127.0.0.1:{server.server_port}'+path,
                          data=json.dumps(body).encode() if body else None,
                          headers={'Content-Type':'application/json'})
            with opener.open(req,timeout=120) as response:
                if response.headers.get_content_type() == 'application/json':
                    return json.load(response)
                return response.read()
        try:
            yield request
        finally:
            server.shutdown()
            thread.join(timeout=5)


def turn(request,question=None):
    body = {'session_id':'filter-board'}
    if question:
        body['question'] = question
    job = request('/api/messages' if question else '/api/resume',body)
    path = '/api/jobs/'+job['job_id']
    events = request(path+'/stream').splitlines()
    updates = [json.loads(e[6:]) for e in events if e.startswith(b'data: ')]
    result = request(path)
    if not updates or updates[-1]['status'] != result['status']:
        raise AssertionError('SSE did not deliver the final job state')
    return result


class Vectors:
    def passage_embed(self,texts,**kwargs):
        for text in texts:
            yield [1.,0.] if 'MCP6001R' in text else [0.,1.]

    def query_embed(self,query):
        yield [1.,0.]


@unittest.skipUnless(importlib.util.find_spec('pymupdf') and importlib.util.find_spec('numpy')
                     and (ROOT/'tools/freerouting/2.6.0/freerouting-cli.exe').is_file()
                     and (ROOT/'tools/kicad/10.0/bin/ngspice.dll').is_file(), 'Requires PDF, NumPy and EDA')
class PCBHTTPFlow(unittest.TestCase):
    def test_preview_replan_resume_download(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root/'notes').mkdir()
            config = root/'fixture.json'
            config.write_text(json.dumps(dict(vault='notes',database='runtime/knowledge.db',
                retrieval_strategy='adaptive',provider='local',model='fixture',api_base='http://127.0.0.1:1',
                api_key_env='EG_FIXTURE_NONE',api_base_env='EG_FIXTURE_URL',model_env='EG_FIXTURE_MODEL')))
            Knowledge(config).index()
            pdf = example_pdf()
            calls, receipts = [], []
            def transport(req,**kwargs):
                payload = json.loads(req.data)
                last = payload['messages'][-1]
                if last['role']=='tool':
                    receipts.append(json.loads(last['content']))
                    msg = {'content':'已收到检查结果。'}
                else:
                    name = 'simulate_topology' if not calls else 'build_topology_project'
                    self.assertIn(name,[t['function']['name'] for t in payload['tools']])
                    calls.append(name)
                    msg = {'tool_calls':[{'id':name,'type':'function','function':{
                        'name':name,'arguments':'{"family":"signal_chain"}'}}]}
                msg['role'] = 'assistant'
                return BytesIO(json.dumps({'choices':[{'message':msg,'finish_reason':
                               'tool_calls' if 'tool_calls' in msg else 'stop'}]}).encode())

            with patch('eg_rag.integrations.llm.urllib.request.urlopen',side_effect=transport), \
                    patch.object(cloud,'download',return_value=(pdf,'application/pdf','https://example.org/fixture.pdf')), \
                    patch('eg_rag.tools.retrieval.encoder',return_value=Vectors()) as encoder:
                with web_client(config) as request:
                    self.assertIn(b'<html',request('/'))
                    first = turn(request,'只给方案，供电 5 V，输入电压 0.4～2.4 V，输出电压 0.6～3.6 V，要求一阶低通截止频率 1 kHz。')
                    self.assertEqual(first['status'],'completed',first.get('error'))
                    self.assertIn('1.5',first['result']['answer'])
                    self.assertFalse(calls)
                    second = turn(request,'把截止频率改为 500 Hz，重新仿真。')
                    self.assertEqual(second['status'],'completed',second.get('error'))
                    sim = receipts[0]['simulation']
                    self.assertTrue(sim['passed'])
                    self.assertEqual(sim['requirements']['cutoff_hz'],500)
                    self.assertAlmostEqual(sim['measured']['cutoff_hz'],500,delta=25)
                    with patch.object(Knowledge,'read_url',side_effect=ImportError('onnxruntime_pybind11_state')):
                        interrupted = turn(request,'按这个方案生成 PCB。')
                    self.assertEqual(interrupted['status'],'failed')
                    self.assertIn('onnxruntime_pybind11_state',interrupted['error'])
                    self.assertEqual(request('/api/sessions/filter-board')['status'],'pending')
                with web_client(config) as request:
                    job = turn(request)
                    self.assertEqual(job['status'],'completed',job.get('error'))
                    self.assertEqual(calls,['simulate_topology','build_topology_project'])
                    self.assertTrue(encoder.called)
                    design, = job['result']['designs']
                    self.assertEqual(design['status'],'verified',design.get('error'))
                    self.assertEqual(design['requirements'],sim['requirements'])
                    self.assertEqual(design['evidence'][0]['retrieval']['strategy'],'adaptive')
                    monitor = request('/api/monitor/runs/'+job['result']['run_id'])
                    self.assertEqual(monitor['status'],'completed')
                    self.assertEqual(monitor['tool_failures'],0)
                    self.assertIn('build_topology_project',[t['name'] for t in monitor['tools']])
                    self.assertEqual(monitor['designs'][0]['design_id'],design['design_id'])
                    history = request('/api/sessions/filter-board')
                    self.assertEqual(history['status'],'completed')
                    self.assertEqual(sum(m['role']=='user' for m in history['messages']),3)
                    self.assertEqual(history['messages'][-1]['designs'][0]['design_id'],design['design_id'])
                    base = '/api/designs/'+design['design_id']+'/files/'
                    for preview in ('preview?fit=1','pcb_top?readable=1','pcb_bottom?readable=1'):
                        svg = ElementTree.fromstring(request(base+preview))
                        self.assertEqual(svg.tag,'{http://www.w3.org/2000/svg}svg')
                        self.assertIsNotNone(svg.find('.//{http://www.w3.org/2000/svg}path'))
                    with ZipFile(BytesIO(request(base+'bundle?download=1'))) as archive:
                        self.assertIsNone(archive.testzip())
                        for suffix in ('.kicad_sch','.kicad_pro','.kicad_pcb'):
                            self.assertTrue(any(f.endswith(suffix) for f in archive.namelist()),suffix)
                        spec = json.loads(archive.read('circuit.json'))
                        plan = json.loads(archive.read('plan.json'))
                        self.assertEqual(spec['requirements'],sim['requirements'])
                        self.assertEqual(plan['goal']['cutoff_hz'],500)
                        verify_components(plan['goal'],spec)
                        netlist = root/'export.xml'
                        netlist.write_bytes(archive.read('netlist.xml'))
                        self.assertTrue(compare_netlist(spec,netlist)['passed'])
                        erc = json.loads(archive.read('reports/erc.json'))
                        self.assertTrue(erc['sheets'])
                        self.assertFalse(any(sheet['violations'] for sheet in erc['sheets']))
                        drc = json.loads(archive.read('reports/drc.json'))
                        for key in ('violations','unconnected_items','schematic_parity'):
                            self.assertEqual(drc[key],[])
                        self.assertTrue(json.loads(archive.read('reports/pcb-netlist-comparison.json'))['passed'])
                        pcb = json.loads(archive.read('reports/pcb-validation.json'))
                        self.assertTrue(pcb['placement_passed'] and pcb['tracks'] > 0)
                        self.assertEqual(pcb['unconnected_count'],0)
                        logging.getLogger(__name__).info(
                            'measured=%s tracks=%s vias=%s ignored_erc=%s ignored_drc=%s '
                            'monitor_retrieval_calls=%s design_evidence=%s resumed_ms=%s',
                            sim['measured'],pcb['tracks'],pcb['vias'],len(erc.get('ignored_checks',[])),
                            len(drc.get('ignored_checks',[])),monitor['retrieval_calls'],
                            len(design['evidence']),monitor['latency_ms'])
