"""Counterexamples for inference strength, independent of the live evaluation."""
import json
import unittest

from eg_rag.agent.answer_stream import CheckedPreview
from eg_rag.agent.claim_support import assess_claims, deliver_claims, support_request
from eg_rag.agent.reasoning import check_direct, check_inference


class InferenceFlow(unittest.TestCase):
    def setUp(self):
        self.source = 'e' * 24
        self.note = '优先考虑缩短敏感信号路径，减少耦合。'
        self.req = support_request('如何排查布线故障？', '检查时钟线。', {self.source:{'text':self.note}}, [])
        self.req['qualitative'] = True

    def row(self, text, **fields):
        return dict(block=1, verdict='conditional', answer=text, quotes=[dict(id=1,line=1)], **fields)

    def check_stream(self, rows):
        payload = json.dumps({'checks':rows},ensure_ascii=False)
        preview = CheckedPreview(self.req)
        result = assess_claims(payload,self.req,require_answer=True)
        text = ''.join(preview(payload[i:i+9]) for i in range(0,len(payload),9))
        self.assertEqual(text, deliver_claims(result['kept'],[]) if result['kept'] else '')
        return text, result

    def test_no_promotion_even_with_confident_label(self):
        for phrase in ['布线必须采用这种走向，否则一定失效。','我已实测确定所有批次都通过。',
                       '仅凭这一个条件就能保证稳定。','只要走线够短就会稳定。']:
            with self.subTest(phrase=phrase):
                text,result=self.check_stream([self.row(phrase,relation='fact')])
                self.assertFalse(text)
                self.assertEqual(len(result['rejected']),1)

    def test_usable_advice_survives_withheld_guarantee(self):
        rows=[self.row('不能保证。建议对比改线前后的串扰。',relation='limited'),
              self.row('布线必须最短。',relation='necessary',premise=self.note),
              self.row('可先尝试缩短走线，再测耦合。',relation='heuristic')]
        text,result=self.check_stream(rows)
        self.assertNotIn('必须',text)
        self.assertIn('不能保证',text)
        self.assertEqual([item['relation'] for item in result['kept']],['limited','heuristic'])

    def test_direction_and_scope_are_independent(self):
        rule='调试接口必须供电才能读回数据。'
        claim={'relation':'necessary','premise':'接口必须供电'}
        self.assertEqual(check_inference('没有供电无法读回。',claim,self.req,{'k':[rule]}),'necessary')
        claim['relation']='sufficient'
        with self.assertRaises(ValueError):
            check_inference('在接口有供电时就能保证读回。',claim,self.req,{'k':[rule]})
        with self.assertRaises(ValueError):
            check_inference('只要供电就可以读回。',dict(claim,premise='供电即可'),self.req,{'k':[rule]})
        rule='验收规定两路同时有效即可判为通过。'
        claim['premise']='两路同时有效即可判为通过'
        self.assertEqual(check_inference('按此判据，两路均有效时可以通过。',claim,self.req,{'k':[rule]}),'sufficient')

    def test_measurement_stays_in_scope(self):
        claim={'relation':'observation','premise':'实测峰值 8 mV'}
        obs='我实测峰值 8 mV。'
        request={'question':obs}
        self.assertEqual(check_inference('该次测得 8 mV。',claim,request,{}),'observation')
        for text in ['该次测得 9 mV。','已实测 8 mA。','这就能证明所有样品合格。']:
            with self.assertRaises(ValueError):
                check_inference(text,claim,request,{})
        for text in ['如果实测峰值 8 mV。','你实测峰值 8 mV 吗？','换个话题。']:
            with self.assertRaises(ValueError):
                check_inference('该次测得 8 mV。',claim,dict(question=text,previous_question=obs),{})
        follow=dict(question='继续看刚才的记录。',previous_question=obs)
        self.assertEqual(check_inference('该次测得 8 mV。',claim,follow,{}),'observation')

    def test_observation_does_not_swallow_model_conditions(self):
        request = {'question':'我测得幅值 30 mV，能否据此定位故障？'}
        self.assertEqual(check_inference('你测得的是 30 mV。理论比较应参考输入 5 V。', {}, request, {}), 'observation')
        with self.assertRaises(ValueError):
            check_inference('你测得的是 50 mV。理论比较应参考输入 5 V。', {}, request, {})
        self.assertEqual(check_inference('不能仅凭幅值就能证明故障。必须检查接线。', {}, request, {}), 'limited')

    def test_review_protocol_cannot_substitute_inference_for_support(self):
        self.req['reasoning_check'] = True
        row = self.row('只要这样布线就可以通过。')
        row['verdict'] = 'sufficient'
        text, result = self.check_stream([row])
        self.assertFalse(text)
        self.assertIn('verdict',result['rejected'][0]['reason'])

    def test_direct_scope(self):
        request = {'question':'本次测得增量 15 mV，按规定应如何判断？'}
        check_direct('本次测得增量 15 mV。验证前必须断开信号源。', request)
        for bad in ['本次测得增量 20 mV。', '本次测得增量 15 mV。根因就是供电。', '我已上板验证。']:
            with self.assertRaises(ValueError):
                check_direct(bad, request)

    def test_no_global_absence_or_causal_leap(self):
        for text in ['本地知识库没有任何相关记录。','这不能证明稳定，但一定会消除干扰。']:
            with self.assertRaises(ValueError):
                check_inference(text,{},self.req,{})
        self.assertEqual(check_inference('本轮未找到对应依据，可以进一步排查。',{},self.req,{}),'fact')
