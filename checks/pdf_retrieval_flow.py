"""PDF-first Windows imports, constrained fallback and checkpointed PCB delivery."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from eg_rag.agent import conversation_history, resume_query, run_query
from eg_rag.design.chat import ROOT
from eg_rag.integrations import cloud
from eg_rag.integrations.onnx_runtime import pdf_module
from eg_rag.tools.knowledge import Knowledge


def example_pdf():
    with pdf_module().open() as doc:
        doc.new_page().insert_text((40,40),'MCP6001R pin configuration supply voltage')
        doc.new_page().insert_text((40,40),'MCP6001 supply voltage')
        return doc.tobytes()


def call_tool(name):
    return {'tool_calls':[{'id':name,'function':{'name':name,'arguments':'{"family":"signal_chain"}'}}]}


@unittest.skipUnless(importlib.util.find_spec('pymupdf'), 'Requires PyMuPDF')
class PDFRetrieval(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root/'notes').mkdir()
        fixture = self.root/'fixture.json'
        fixture.write_text(json.dumps(dict(vault='notes',database='runtime/index.db',
                                           retrieval_strategy='adaptive')),encoding='utf8')
        self.kb = Knowledge(fixture)
        self.kb.index()

    @unittest.skipUnless(sys.platform == 'win32' and importlib.util.find_spec('fastembed'),
                         'Windows retrieval environment only')
    def test_clean_process_imports_after_pdf(self):
        # The parent may already have imported native libraries. Use fresh processes.
        path = self.root/'notes'/'manual.pdf'
        path.write_bytes(example_pdf())
        for mode in ('local','cloud'):
            with self.subTest(mode=mode):
                program = """
from pathlib import Path
import sys
from eg_rag.integrations.cloud import extract
from eg_rag.tools.knowledge import Knowledge
path = Path(sys.argv[1])
if sys.argv[2] == 'local':
    assert Knowledge(path.parents[1]/'fixture.json').index()['chunks'] == 2
else:
    assert extract(path.read_bytes(),'application/pdf')[2] == 'pdf'
from eg_rag.integrations.onnx_runtime import prepare
prepare()
import fastembed
import onnxruntime
assert 'CPUExecutionProvider' in onnxruntime.get_available_providers()
# Exercise the native CPU backend using the bundled multiplication sample, no weights.
import numpy as np
from onnxruntime.datasets import get_example
session = onnxruntime.InferenceSession(get_example('mul_1.onnx'),providers=['CPUExecutionProvider'])
x = np.arange(6,dtype=np.float32).reshape(3,2)
out, = session.run(None,{session.get_inputs()[0].name:x})
np.testing.assert_array_equal(out,[[0,2],[6,12],[20,30]])
"""
                result = subprocess.run([sys.executable,'-B','-X','utf8','-c',program,str(path),mode],
                                        cwd=ROOT,capture_output=True,timeout=60)
                self.assertEqual(result.returncode,0,result.stderr[-700:])

    def test_pdf_fallback_preserves_scope_and_does_not_write_vectors(self):
        url = 'https://example.org/manual.pdf'
        (self.root/'notes'/'other.md').write_text('MCP6001R supply voltage',encoding='utf8')
        self.kb.index()
        with patch.object(cloud,'download',return_value=(example_pdf(),'application/pdf',url)), \
                patch('eg_rag.tools.retrieval.encoder',side_effect=ImportError('DLL load failed')), \
                self.assertLogs('eg_rag.tools.retrieval',level='WARNING'):
            result = self.kb.read_url(url,query='MCP6001R pin configuration supply voltage')
            self.assertEqual([r['page'] for r in result['evidence']],[1])
            self.assertEqual(result['evidence'][0]['retrieval']['strategy'],'engineering_bm25')
            self.assertFalse(self.kb.read_url(url,query='MCP6001R',page=2)['evidence'])
            self.assertFalse(self.kb.search('MCP6001R',page=1,part='MCP6001'))
            for strategy in ('vector','hybrid','hybrid_rerank'):
                hits = self.kb.search('MCP6001R',part='MCP6001R',page=1,strategy=strategy)
                self.assertEqual([h['retrieval']['strategy'] for h in hits],['bm25'])
        self.assertFalse((self.kb.database.parent/'vectors.sqlite3').exists())

    def test_fallback_is_not_scored_as_dense_retrieval(self):
        from eg_rag.monitoring.retrieval import RetrievalEvaluation
        (self.root/'notes'/'device.md').write_text('MCP6001R supply voltage',encoding='utf8')
        evaluator = RetrievalEvaluation(self.kb)
        with patch('eg_rag.tools.retrieval.encoder',side_effect=ImportError('onnxruntime')), \
                patch.object(evaluator.monitor,'save_evaluation') as save, \
                self.assertLogs('eg_rag.tools.retrieval',level='WARNING'), \
                self.assertRaisesRegex(ValueError,'降级'):
            evaluator.run([{'query':'MCP6001R','relevant':[{'path':'device.md'}]}],strategy='adaptive')
        save.assert_not_called()

    @unittest.skipUnless((ROOT/'tools/freerouting/2.6.0/freerouting-cli.exe').is_file()
                         and (ROOT/'tools/kicad/10.0/bin/ngspice.dll').is_file(), 'Requires local EDA')
    def test_resume_after_pdf_import_error_builds_latest_plan_once(self):
        session = 'pdf-recovery'
        def chat(messages,config):
            if messages[-1]['role']=='tool':
                return {'content':'已取得工具回执。'}
            return call_tool('simulate_topology' if config.get('_simulation_family') else 'build_topology_project')

        run_query(self.kb,'只给方案，供电 5 V，输入 0.4～2.4 V，输出 0.6～3.6 V，一阶低通截止频率 1 kHz。',
                  chat=chat,session_id=session)
        run_query(self.kb,'把截止频率改为 500 Hz，重新仿真。',chat=chat,session_id=session)
        q = '按这个方案生成 PCB。'
        with patch.object(self.kb,'read_url',side_effect=ImportError('onnxruntime_pybind11_state')), \
                self.assertRaises(ImportError):
            run_query(self.kb,q,chat=chat,session_id=session)
        self.assertFalse((self.root/'runtime/eg-rag-designs').exists())
        with patch.object(cloud,'download',return_value=(example_pdf(),'application/pdf','https://example.org/doc.pdf')), \
                patch('eg_rag.tools.retrieval.encoder',side_effect=ImportError('onnxruntime_pybind11_state')), \
                self.assertLogs('eg_rag.tools.retrieval',level='WARNING'):
            result = resume_query(self.kb,session,chat=chat)
        self.assertEqual(len(result['designs']),1)
        design = result['designs'][0]
        self.assertEqual(design['requirements']['cutoff_hz'],500)
        self.assertEqual(design['status'],'verified',design.get('error'))
        self.assertTrue(design['checks']['netlist_passed'])
        self.assertTrue(design['pcb']['passed'])
        self.assertIn('bundle',{f['key'] for f in design['files']})
        self.assertEqual(len(list((self.root/'runtime/eg-rag-designs').iterdir())),1)
        history = conversation_history(self.kb,session)
        self.assertEqual([m['content'] for m in history['messages']].count(q),1)
