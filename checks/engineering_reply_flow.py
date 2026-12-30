"""Offline regression of obligation tracking and incremental engineering answers."""
import json
import tempfile
import unittest
from pathlib import Path

from eg_rag.agent import run_query
from eg_rag.agent.answer_stream import CheckedPreview, SentencePreview
from eg_rag.agent.claim_support import assess_claims, support_request
from eg_rag.tools.answer_checks import asks_for_candidate
from eg_rag.agent.engineering_reply import causal_answer, make_frame, missing_facets, validate_strength
from eg_rag.tools.knowledge import Knowledge


class EngineeringReplyFlow(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        (root / 'notes').mkdir()
        config = root / 'fixture.json'
        config.write_text(json.dumps({'vault':'notes', 'database':'kb.db'}), encoding='utf8')
        self.kb = Knowledge(config)
        self.events = []
        self.question = '电源偶尔掉电。是否应检查接线？给一个验证方法。'

    def run_turn(self, question, chat):
        return run_query(self.kb, question, chat=chat, session_id='local',
                         record=lambda kind, **data: self.events.append((kind, data)))['answer']

    def test_frame_carries_observation_not_assumption(self):
        frame = make_frame('电源偶尔掉电。假设负载异常。是否能判断原因？')
        self.assertEqual(frame['observations'], ['电源偶尔掉电'])
        self.assertEqual(frame['assumptions'], ['假设负载异常'])
        self.assertFalse(make_frame('帮我写一封邀请函', self.question))
        self.assertTrue(make_frame('继续，能确认原因吗？', self.question)['prior'])

    def test_reject_causal_leap_not_qualified_advice(self):
        frame = make_frame(self.question)
        validate_strength('不能说明唯一原因。建议观察前后变化。', frame)
        with self.assertRaises(ValueError):
            validate_strength('暂不能确认，但这就证明是接插件。', frame)
        self.assertEqual(missing_facets(frame,'无法确认。'), ['验证方法'])

    def test_semantic_pass_only_releases_a_limited_prefix(self):
        def chat(messages, config):
            if config.get('_claim_support'):
                self.assertEqual(json.loads(messages[-1]['content'])['prefix'],'不能确定。')
                return {'content':json.dumps({'answer':'还可能是热保护，建议比较温度和电压变化。'})}
            preview = config['_preview_filter']
            self.assertEqual(preview('不能确定。根因就是接点。'),'不能确定。')
            return {'content':'不能确定。根因就是接点。'}
        answer = self.run_turn('电源偶尔掉电。能断定是接点吗？',chat)
        self.assertTrue(answer.startswith('不能确定。'))
        self.assertNotIn('就是', answer)
        self.assertIn('热保护', answer)
        self.assertTrue(any(k=='causal_check' and d['applied'] for k,d in self.events))

    def test_cutoff_keeps_only_complete_checked_rows(self):
        request = support_request('电路怎么排查？', '先做检查。', {'a'*24:{'text':'电源可靠性需要核验。'}}, [])
        request['qualitative'] = True
        preview = CheckedPreview(request)
        row = dict(block=1, verdict='conditional', answer='先测量供电是否稳定。', quotes=[dict(id=1,line=1)])
        with self.assertRaises(ValueError):
            preview.recover()
        self.assertIn('先测量', preview('{"checks":[' + json.dumps(row) + ',{"block":'))
        self.assertEqual(json.loads(preview.recover())['checks'],[row])

    def test_checked_prefix_keeps_markdown_closer(self):
        reply = {'content':json.dumps({'answer':'建议检查接线。'})}
        result = causal_answer(reply, self.question, make_frame(self.question), '**无法确认。**', '**无法确认。')
        self.assertEqual(result, '**无法确认。**\n\n建议检查接线。')

    def test_sentence_stream_stops_before_a_risky_sentence(self):
        stream = SentencePreview(make_frame(self.question), self.question)
        self.assertEqual(stream('不能直接'), '')
        self.assertEqual(stream('确定。建议先观察'), '不能直接确定。')
        self.assertEqual(stream('接线。换成 300 Ω。'), '建议先观察接线。')
        self.assertEqual(stream('结论。'), '')

    def test_direct_answer_supplement_keeps_first_decision(self):
        replies = iter(['无法确认。', '检查接点两端的压差是否随振动变化。'])
        answer = self.run_turn(self.question, lambda messages, config: {'content':next(replies)})
        self.assertEqual(answer, '无法确认。\n\n检查接点两端的压差是否随振动变化。')
        self.assertEqual([d['missing'] for k,d in self.events if k=='engineering_coverage'],
                         [['验证方法'], []])

    def test_unsupported_supplement_does_not_replace_decision(self):
        replies = iter(['无法确认。', '这就证明接线有误。'])
        answer = self.run_turn(self.question, lambda messages, config: {'content':next(replies)})
        self.assertTrue(answer.startswith('无法确认。'))
        self.assertNotIn('证明接线有误', answer)

    def test_filtered_preview_only_for_tool_free_concepts(self):
        def chat(messages, config):
            self.assertTrue(config['_final_answer'])
            self.assertTrue(config['_verify_before_display'])
            preview = config['_preview_filter']
            self.assertEqual(preview('不能确定。'), '不能确定。')
            return {'content':'不能确定。应先测量接点两端。'}
        self.run_turn(self.question, chat)

    def test_partial_review_only_repairs_missing_block(self):
        self.kb.install_circuit_notes()
        attempts = []
        def chat(messages, config):
            if not config.get('_claim_support'):
                return {'tool_calls':[{'id':'find', 'function':{'name':'search_knowledge',
                        'arguments':json.dumps({'query':'滤波 网络'})}}]}
            request = json.loads(messages[-1]['content'])
            attempts.append(request.get('pending'))
            block = len(attempts)
            row = {'block':block, 'answer':['不能只看电容。','还需检查等效电阻。'][block-1],
                   'verdict':'conditional','quotes':[{'id':1,'line':1}]}
            return {'content':json.dumps({'checks':[row]})}
        answer = self.run_turn('查本地资料。滤波网络能否只看电容？还要检查什么？',chat)
        self.assertEqual(attempts,[None,[2]])
        self.assertEqual(answer.count('不能只看电容'),1)
        self.assertIn('还需检查等效电阻',answer)
        self.assertEqual(len([d for k,d in self.events if k=='engineering_coverage'][-1]['claims']),2)

    def test_trend_does_not_require_a_design_receipt(self):
        self.assertFalse(asks_for_candidate('减小电阻会有什么影响？'))
        self.assertTrue(asks_for_candidate('请建议减小电阻到多少。'))

    def test_keep_only_independent_limited_conclusion(self):
        request = support_request('激励会影响响应吗？', '判断。', {'a'*24:{'text':'结果还受负载影响。'}}, [])
        request['qualitative'] = True
        row = dict(block=1, verdict='conditional', answer='只知道激励不能保证响应；必须更换滤波网络。',
                   quotes=[dict(id=1,line=1)])
        def accepted():
            return assess_claims(json.dumps({'checks':[row]}), request, require_answer=True)['kept']
        self.assertNotIn('更换', accepted()[0]['text'])
        row['answer'] = '幅度不能保证；必须在低温条件下。'
        self.assertFalse(accepted())
