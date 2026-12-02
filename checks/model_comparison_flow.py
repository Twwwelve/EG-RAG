"""Offline transport and benchmark regressions; never load private settings."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
import compare_agent_models as comparison
from eg_rag.observability import Monitor
from eg_rag.integrations.llm import api_chat
from train_lora_trajectories import generated_usage, evaluation_signature, resumed_predictions


class ModelComparisonFlow(unittest.TestCase):
    def test_resume_checks_order_protocol_and_usage_before_generation(self):
        with TemporaryDirectory() as tmp:
            base=Path(tmp)
            args=SimpleNamespace(resume_evaluation=True,out=base/'run.jsonl',dataset_version='v4',
                model=base/'model',adapter=base/'adapter',max_length=8192,new_tokens=2048,turns=6,
                batch_size=2,seed=42,split='eval',eval_limit=0,collect_usage=True)
            profile=SimpleNamespace(data_hashes=lambda:{'fixture':'hash'},SYSTEM='fixture',TOOLS=[])
            manifest={'signature':evaluation_signature(args,profile)}
            args.out.with_suffix('.protocol.json').write_text(json.dumps(manifest))
            predictions=[{'id':i,'usage':{'prompt_tokens':1,'completion_tokens':1,'total_tokens':2}} for i in ('a','b')]
            comparison.data.write_rows(args.out.with_suffix('.partial.jsonl'),predictions)
            rows=[{'id':'a'},{'id':'b'},{'id':'c'},{'id':'d'}]
            self.assertEqual(len(resumed_predictions(args,rows,profile)),2)
            args.new_tokens=1024
            with self.assertRaises(ValueError):resumed_predictions(args,rows,profile)
            args.new_tokens=2048
            with self.assertRaises(ValueError):resumed_predictions(args,rows[::-1],profile)
            predictions[0]['usage']['total_tokens']=3
            comparison.data.write_rows(args.out.with_suffix('.partial.jsonl'),predictions)
            with self.assertRaises(ValueError):resumed_predictions(args,rows,profile)
            predictions[0].pop('usage')
            comparison.data.write_rows(args.out.with_suffix('.partial.jsonl'),predictions)
            with self.assertRaises(ValueError):resumed_predictions(args,rows,profile)

    def test_reasoning_is_retained_across_native_tool_turns(self):
        tokenizer=SimpleNamespace(apply_chat_template=lambda *a,**k:[1]*10)
        session=SimpleNamespace(calls=[],execute=lambda *args:{'text':'fixture'})
        responses=[]
        def fake(messages,config,**kwargs):
            responses.append(len(messages))
            if len(responses)==1:
                return {'role':'assistant','content':'','reasoning_content':'fixture thinking',
                        'tool_calls':[{'id':'call_1','type':'function','function':{'name':'read_evidence','arguments':'{"chunk_id":"fixture"}'}}],
                        '_metrics':{'usage':{'total_tokens':10},'finish_reason':'tool_calls'}}
            self.assertEqual(messages[2]['reasoning_content'],'fixture thinking')
            self.assertEqual(messages[3]['tool_call_id'],'call_1')
            return {'role':'assistant','content':'{"action":"inspect"}',
                    '_metrics':{'usage':{'total_tokens':20},'finish_reason':'stop'}}
        with patch.object(comparison.data,'ToolSession',return_value=session):
            state=comparison.evaluate_case({'id':'a','question':'q'},None,tokenizer,{},fake)
        self.assertEqual(state['usage']['total_tokens'],30)
        self.assertEqual(len(responses),2)

    def test_aggregate_rejects_different_ids_and_keeps_unknown_usage(self):
        row=comparison.data.read_rows(comparison.data.DATA/'eval.jsonl')[0]
        prediction=dict(id=row['id'],answer=row['target'],raw=[],calls=[],seconds=1,error=None)
        result=comparison.aggregate([row],[prediction],2)
        self.assertIsNone(result['usage']['total_tokens'])
        self.assertIsNone(result['tool_success_rate'])
        self.assertEqual(result['total']['correct'],1)
        self.assertEqual(result['decision_checks']['strict_correct'],0)
        with self.assertRaises(ValueError):comparison.aggregate([row],[],2)

    def test_latency_uses_nearest_rank_percentiles(self):
        rows=comparison.data.read_rows(comparison.data.DATA/'eval.jsonl')[:20]
        predictions=[dict(id=r['id'],answer=r['target'],raw=[],calls=[],seconds=i+1,error=None)
                     for i,r in enumerate(rows)]
        result=comparison.aggregate(rows,predictions,20)
        self.assertEqual(result['p50_seconds'],10)
        self.assertEqual(result['p95_seconds'],19)

    def test_actual_generated_tokens_exclude_padding_after_eos(self):
        self.assertEqual(generated_usage([8,9,2,0,0],10,[2,0]),
                         {'prompt_tokens':10,'completion_tokens':3,'total_tokens':13})
        self.assertEqual(generated_usage([8,9],10,2)['completion_tokens'],2)
        self.assertEqual(generated_usage([2,2,2],10,2)['completion_tokens'],1)

    def test_final_usage_and_no_secret_in_errors(self):
        tokenizer=SimpleNamespace(apply_chat_template=lambda *a,**k:[1]*10)
        with patch.object(comparison.data,'ToolSession',return_value=SimpleNamespace(calls=[])):
            def fake(*a,**kw):
                self.assertEqual(kw['tool_schemas'],comparison.data.TOOLS)
                self.assertEqual(kw['max_tokens'],2048)
                return {'role':'assistant','content':json.dumps({'action':'inspect'}),
                        '_metrics':{'usage':{'prompt_tokens':10,'completion_tokens':5,'total_tokens':15},'finish_reason':'stop'}}
            state=comparison.evaluate_case({'id':'a','question':'q'},None,tokenizer,{},fake)
            self.assertEqual(state['usage']['total_tokens'],15)
            self.assertEqual(state['answer'],{'action':'inspect'})
            def failed(*a,**kw):raise ValueError('sensitive provider payload')
            state=comparison.evaluate_case({'id':'a','question':'q'},None,tokenizer,{},failed)
            self.assertEqual(state['error'],'model_response_error')
            self.assertNotIn('sensitive',json.dumps(state))

    def test_output_cap_is_not_valid_final(self):
        tokenizer=SimpleNamespace(apply_chat_template=lambda *a,**k:[1])
        fake=lambda *a,**kw:{'content':'{}','_metrics':{'usage':None,'finish_reason':'length'}}
        with patch.object(comparison.data,'ToolSession',return_value=SimpleNamespace(calls=[])):
            state=comparison.evaluate_case({'id':'a','question':'q'},None,tokenizer,{},fake)
        self.assertEqual(state['error'],'output_budget')
        self.assertIsNone(state['answer'])

    def test_monitor_keeps_comparison_separate(self):
        with TemporaryDirectory() as tmp:
            monitor=Monitor(Path(tmp)/'monitor.db')
            monitor.save_evaluation({'id':'a','created_at':'2026','scope':'retriever_only'})
            monitor.save_evaluation({'id':'b','created_at':'2026','scope':'model_comparison','models':{}})
            self.assertEqual([r['id'] for r in monitor.model_comparisons()],['b'])

    def test_transport_uses_only_supplied_tools_and_output_cap(self):
        captured=[]
        class Response:
            def __enter__(self):return self
            def __exit__(self,*args):pass
            def read(self):return b'{"choices":[{"message":{"role":"assistant","content":"{}"},"finish_reason":"stop"}]}'
        def opened(request,**kwargs):
            captured.append(json.loads(request.data));return Response()
        with patch('eg_rag.integrations.llm.urllib.request.urlopen',opened),patch.dict('os.environ',{},clear=True):
            api_chat([],{'api_base':'https://example.invalid','api_key':'fake','model':'fake'},
                     tool_schemas=[],max_tokens=2048,temperature=0)
        self.assertEqual(captured[0]['tools'],[])
        self.assertEqual(captured[0]['max_tokens'],2048)
        self.assertEqual(captured[0]['temperature'],0)


if __name__=='__main__':unittest.main()
