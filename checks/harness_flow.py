"""Regression cases derived from observed context, citation and evaluator failures."""
import copy
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from eg_rag.agent import ask, run_query, conversation_history
from eg_rag.agent.harness import request_context, reconcile_citations, needs_engineering_context
from eg_rag.tools.registry import tool_failed
from eg_rag.integrations.llm import api_chat
from eg_rag.tools.knowledge import Knowledge
from eg_rag.monitoring.review import review_answer


class HarnessFlow(unittest.TestCase):
    def test_preloaded_evidence_only_replaces_identical_text(self):
        from eg_rag.agent.conversation_graph import compact_evidence
        source = {'id':'some-id','text':'MIN 4.5 V at 25 °C','page':4}
        data = [source, {**source,'text':'MAX 16 V at 85 °C'}]
        messages = [{'role':'user','content':json.dumps(source)},
                    {'role':'assistant','tool_calls':[{'id':'a','function':{'name':'search_knowledge'}}]},
                    {'role':'tool','tool_call_id':'a','content':json.dumps(data)}]
        compact = json.loads(compact_evidence(messages, [source])[-1]['content'])
        self.assertEqual(compact[0], {'id':'some-id','text_ref':'some-id','page':4})
        self.assertEqual(compact[1], data[1])
        self.assertEqual(json.loads(messages[-1]['content']), data)

    def test_old_repair_instructions_are_not_replayed_as_new_policy(self):
        messages=[{'role':'system','content':'policy'},{'role':'system','content':'runtime'},
                  {'role':'user','content':'old question'},{'role':'system','content':'old repair'},
                  {'role':'assistant','content':'old answer'},{'role':'user','content':'new question'},
                  {'role':'system','content':'current repair'}]
        projected,_=request_context(messages)
        self.assertNotIn('old repair',str(projected))
        self.assertIn('current repair',str(projected))
        self.assertEqual(messages[3]['content'],'old repair')

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name); (root/'vault').mkdir()
        (root/'vault/TMP117.md').write_text('# TMP117\n\nUse 0.1 uF bypass capacitor.', encoding='utf-8')
        path = root/'config.json'
        path.write_text(json.dumps({'vault':'vault','database':'index.db','provider':'deepseek','model':'configured-model'}))
        self.kb = Knowledge(path); self.kb.index()

    def test_request_projection_preserves_current_tool_pairs_and_durable_history(self):
        old_tool = {'role':'tool','tool_call_id':'old','content':json.dumps({'text':'X'*30000})}
        active = [{'role':'user','content':'continue with confirmed address'},
                  {'role':'assistant','tool_calls':[{'id':'active'}],'reasoning_content':'protocol field'},
                  {'role':'tool','tool_call_id':'active','content':'{"text":"actual current evidence"}'}]
        messages = [{'role':'system','content':'policy'},{'role':'system','content':'runtime'},
                    {'role':'user','content':'address is 0x49'}, {'role':'assistant','tool_calls':[{'id':'old'}]},
                    old_tool, {'role':'assistant','content':'Confirmed'}, *active]
        before = copy.deepcopy(messages)
        output, metrics = request_context(messages)
        self.assertEqual(messages, before)
        self.assertEqual(output[-3:-1], active[:-1])
        self.assertEqual(output[-1]['tool_call_id'], active[-1]['tool_call_id'])
        self.assertEqual(json.loads(output[-1]['content']), json.loads(active[-1]['content']))
        self.assertIn('0x49', json.dumps(output))
        self.assertGreater(metrics['saved_chars'],20000)
        self.assertNotIn('old', [m.get('tool_call_id') for m in output])

    def test_short_requests_keep_protocol_metadata(self):
        messages = [{'role':'assistant','content':'answer','reasoning_content':'required'}]
        self.assertEqual(request_context(messages)[0], messages)

    def test_configured_api_budget_removes_history_with_conditions_intact(self):
        protected = {'role':'system','content':'Current design: 12 V input'}
        active = [{'role':'user','content':'Recompute'},
                  {'role':'assistant','tool_calls':[{'id':'current'}]},
                  {'role':'tool','tool_call_id':'current','content':'{}'}]
        messages = [{'role':'system','content':'policy'}, protected,
                    {'role':'user','content':'old ' + 'x' * 5000}, {'role':'assistant','content':'old reply'}, *active]
        config = {'api_base':'http://127.0.0.1:8','api_key':'fixture','model':'fixture','provider':'openai_compatible',
                  '_budget_context':True,'context_window_tokens':1500,'context_output_tokens':512}
        data = {'choices':[{'message':{'role':'assistant','content':'done'}}]}
        with patch('eg_rag.integrations.llm.urllib.request.urlopen', return_value=io.BytesIO(json.dumps(data).encode())) as opened:
            api_chat(messages, config, allow_tools=False)
            payload = json.loads(opened.call_args.args[0].data)
            self.assertEqual(payload['messages'], [messages[0], protected, *active])
            self.assertEqual(payload['max_tokens'], 512)
        with patch('eg_rag.integrations.llm.urllib.request.urlopen') as opened:
            with self.assertRaisesRegex(ValueError, '上下文预算'):
                api_chat([protected, {'role':'user','content':'x' * 5000}], config, allow_tools=False)
            opened.assert_not_called()

    def test_general_identity_does_not_inherit_engineering_topic(self):
        self.assertFalse(needs_engineering_context({'question':'你是什么模型，介绍一下功能',
            'turns':[{'question':'生成 TMP117 PCB'}]}))
        self.assertTrue(needs_engineering_context({'question':'方案B','turns':[{'question':'吹风机电路'}]}))
        self.assertTrue(needs_engineering_context({'question':'继续', 'messages':[
            {'role':'user','content':'继续'}, {'role':'assistant','tool_calls':[{'function':{'name':'build_tmp117_pcb'}}]}]}))

    def test_live_historical_citation_is_added_and_stale_one_is_repaired(self):
        hit = self.kb.search('TMP117')[0]
        evidence, missing = reconcile_citations(self.kb, '['+hit['id']+']', {})
        self.assertIn(hit['id'], evidence); self.assertEqual(missing, [])
        answers = iter([{'content':'unsupported ['+'f'*24+']'}, {'content':'Evidence is unavailable; parameter remains unverified.'}])
        result = ask(self.kb,'A specific fact',chat=lambda *args:next(answers))
        self.assertNotIn('f'*24, result['answer'])

    def test_valid_carried_reference_is_persisted_in_this_turn(self):
        hit = self.kb.search('TMP117')[0]
        run_query(self.kb,'prior turn',session_id='carry',chat=lambda *args:{'content':'prior'})
        result = run_query(self.kb,'follow up',session_id='carry',chat=lambda *args:{'content':'0.1 uF ['+hit['id']+']'})
        self.assertEqual(result['evidence'][0]['id'], hit['id'])
        self.assertEqual(conversation_history(self.kb,'carry')['messages'][-1]['evidence'][0]['id'],hit['id'])

    def test_runtime_identity_matches_environment_without_exposing_secret(self):
        def client(messages, config):
            runtime = messages[1]['content']
            self.assertIn('environment-model',runtime)
            self.assertNotIn('private-key-value',json.dumps(messages))
            return {'content':'Current configured model is environment-model.'}
        self.kb.config['api_key']='private-key-value'
        with patch.dict(os.environ,{'EG_RAG_MODEL':'environment-model'}):
            ask(self.kb,'你是什么模型',chat=client)

    def test_tool_result_is_provided_to_evaluator(self):
        run = {'question':'Generate board','answer':'DRC errors 0','evidence':[],
               'designs':[{'design_id':'design','status':'verified','pcb':{'drc_errors':0}}]}
        def judge(messages, config, **kwargs):
            evidence = json.loads(messages[-1]['content'])['evidence']
            self.assertIn('pcb.drc_errors = 0',evidence['tool:design'])
            return {'content':json.dumps({'relevance':1,'reason':'tool snapshot','needs_evidence':True,
                'conditions':'consistent','claims':[{'text':'DRC errors 0','verdict':'supported',
                'evidence_id':'tool:design','quote':'pcb.drc_errors = 0','reason':'actual recorded tool'}]})}
        result=review_answer(run,{},chat=judge)
        self.assertEqual(result['status'],'completed'); self.assertEqual(result['faithfulness'],1)

    def test_bad_claim_excerpt_is_unknown_instead_of_dropping_whole_review(self):
        run={'question':'hello','answer':'hello','evidence':[]}
        judge=lambda *a,**k:{'content':json.dumps({'relevance':1,'reason':'general','needs_evidence':False,
            'conditions':'not_applicable','claims':[{'text':'not in the answer','verdict':'supported',
            'evidence_id':'','quote':'','reason':'bad excerpt'}]})}
        result=review_answer(run,{},chat=judge)
        self.assertEqual(result['status'],'completed');self.assertTrue(result['validation_issues'])
        self.assertEqual(result['claims'][0]['verdict'],'uncertain')

    def test_json_output_is_used_only_for_non_tool_calls(self):
        response={'choices':[{'message':{'role':'assistant','content':'{}'}}]}
        config={'model':'fixture','api_key':'fixture','api_base':'https://example.invalid','_json_output':True}
        with patch('eg_rag.integrations.llm.urllib.request.urlopen',return_value=io.BytesIO(json.dumps(response).encode())) as send:
            api_chat([],config,allow_tools=False)
        self.assertEqual(json.loads(send.call_args.args[0].data)['response_format'],{'type':'json_object'})

    def test_sse_rebuilds_tools_and_never_previews_reasoning_or_arguments(self):
        chunks = [
            {'choices': [{'delta': {'reasoning_content': '内部推理'}}]},
            {'choices': [{'delta': {'content': '暂拟'}}]},
            {'choices': [{'delta': {'tool_calls': [{'index': 0, 'id': 'call1',
                                                   'function': {'name': 'search_knowledge', 'arguments': '{"q'}}]}}]},
            {'choices': [{'delta': {'tool_calls': [{'index': 0, 'function': {'arguments': '":1}'}}]},
                          'finish_reason': 'tool_calls'}]},
            {'choices': [], 'usage': {'total_tokens': 42}},
        ]
        body = ''.join('data: ' + json.dumps(chunk) + '\n\n' for chunk in chunks) + 'data: [DONE]\n\n'
        response = io.BytesIO(body.encode())
        response.headers = {'Content-Type': 'text/event-stream'}
        config = {'api_base': 'https://example.invalid', 'api_key': 'fixture', 'model': 'fixture', 'provider': 'deepseek'}
        previews = []
        with patch('eg_rag.integrations.llm.urllib.request.urlopen', return_value=response) as send:
            message = api_chat([], config, on_delta=previews.append)
        self.assertEqual(message['reasoning_content'], '内部推理')
        self.assertEqual(message['tool_calls'][0]['function']['arguments'], '{"q":1}')
        self.assertEqual(message['_metrics']['usage']['total_tokens'], 42)
        self.assertEqual(previews, ['暂拟', None, None])
        self.assertTrue(json.loads(send.call_args.args[0].data)['stream'])

    def test_aborted_sse_is_not_a_final_answer(self):
        response = io.BytesIO(b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n')
        response.headers = {'Content-Type': 'text/event-stream'}
        previews = []
        config = {'api_base': 'https://example.invalid', 'api_key': 'fixture', 'model': 'fixture'}
        with patch('eg_rag.integrations.llm.urllib.request.urlopen', return_value=response):
            with self.assertRaisesRegex(RuntimeError, '未提交'):
                api_chat([], config, on_delta=previews.append)
        self.assertEqual(previews, ['partial'])

    def test_repeated_identical_tool_failure_does_not_repeat_side_effects(self):
        count = 0
        def client(messages, config):
            nonlocal count
            count += 1
            if count == 4:
                return {'content':'The tool failed; inputs must be corrected.'}
            return {'tool_calls':[{'id':'attempt'+str(count),'function':{'name':'write_project_file',
                                   'arguments':'{"path":"invalid.txt","content":"value"}'}}]}
        with patch('eg_rag.agent.conversation_graph.execute_tool',side_effect=ValueError('outside bound project')) as tool:
            ask(self.kb,'execute',chat=client)
        self.assertEqual(tool.call_count,2)
        self.assertTrue(tool_failed({'status':'failed','checks':{'passed':False}}))


if __name__=='__main__':unittest.main()
