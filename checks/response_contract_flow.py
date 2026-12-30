"""Offline checks for intent, calculation acceptance, and incremental delivery."""
import json
import unittest

from eg_rag.agent.answer_intent import qualitative
from eg_rag.agent.answer_stream import CheckedPreview
from eg_rag.agent.calculation_delivery import check_continuation, criteria, ideal_range, repeat_arguments
from eg_rag.agent.claim_support import (
    assess_claims, checked_quotes, deliver_claims, qualitative_sources, support_request, without_given_condition,
)
from eg_rag.agent.engineering_facts import verified_answer
from eg_rag.agent.harness import needs_engineering_context
from eg_rag.tools.answer_checks import asks_for_candidate, offers_candidate, output_limits
from eg_rag.tools.calculation_inputs import InputMismatch, check_call
from eg_rag.tools.circuit_review import calculate


class DeliveryContract(unittest.TestCase):
    def test_excluded_subject_and_positive_subject(self):
        for question in ['请改写通知，不要举电路例子。','解释如何写邮件，不要讨论电子电路。']:
            self.assertFalse(needs_engineering_context({'question':question}))
        self.assertTrue(needs_engineering_context({'question':'分析放大器，不要讨论电子电路以外的话题。'}))
        self.assertFalse(qualitative('如何选？请给出最大负载和典型电流。'))

    def test_numbers_belong_to_actions(self):
        self.assertFalse(asks_for_candidate('只把电容换成 47 nF，其余不变，复算一下。'))
        self.assertFalse(asks_for_candidate('核算分压电阻，不要推荐新阻值。'))
        self.assertFalse(offers_candidate('3.3 V 下建议按以下顺序筛选。'))
        self.assertFalse(offers_candidate('在 5 V 下，建议先检查输入。'))
        for text in ('建议用 3.9 kΩ','可将电容改为 470 pF','电阻应取 680 Ω','建议供电 3 V'):
            self.assertTrue(offers_candidate(text), text)

    def test_premise_does_not_license_ratings(self):
        question = '2.5 V 供电下如何选型？'
        advice = '2.5 V 单电源下，先确认输入范围。'
        self.assertNotIn('2.5',without_given_condition(advice,question))
        middle = '先检查功耗，2.5 V 供电下还需留出余量。'
        self.assertNotIn('2.5',without_given_condition(middle,question))
        self.assertIn('80 mA',without_given_condition('实测 80 mA，'+middle,question))
        self.assertIn('12 V',without_given_condition('建议改为 12 V，'+middle,question))
        for other in ('2.5 V 供电下保证工作，先确认输入范围。','最大允许电压 2.5 V。','2.5 V 负载下先看误差。'):
            self.assertEqual(without_given_condition(other,question),other)
        self.assertEqual(without_given_condition(advice,'12.5 V 电源下'),advice)

    def test_ideal_range_requires_unambiguous_linear_mapping(self):
        q = '输入 0.25～1.25 V，同相增益为 3 倍，理想输出是什么？'
        self.assertIn('0.75～3.75 V', ideal_range(q))
        for other in (q+'有偏置', q+'同相放大 4 倍', q.replace('同相','反相'), q.replace('0.25','0.25 mV')):
            self.assertFalse(ideal_range(other))

    def test_checked_rows_keep_order_with_changed_block_numbers(self):
        key = 'c'*24
        request = support_request('怎么选型？','条件\n\n要点',{key:{'text':'注意输入共模范围。检查输出端负载。'}},[])
        request.update(qualitative=True, withhold_proposal=True, derived='理想值已计算。')
        rows = [dict(block=idx,verdict='conditional',answer=sentence,quotes=[dict(id=1,line=1)])
                for idx,sentence in [(2,'先检查负载。'),(1,'不能忽略输入范围。'),(1,'建议改为 3 V。')]]
        raw = json.dumps({'checks':rows},ensure_ascii=False)
        project = CheckedPreview(request)
        fragments = [project(ch) for ch in raw]
        text = ''.join(fragments)
        checked = assess_claims(raw,request,require_answer=True)
        self.assertEqual(text, request['derived']+'\n\n'+deliver_claims(checked['kept'],[]))
        self.assertEqual(sum(bool(delta) for delta in fragments),2)
        self.assertNotIn('3 V', text)

    def test_loaded_output_is_not_input_and_bound_is_inclusive(self):
        calc = calculate('voltage_divider',dict(vin_v=6,r_top_ohm=1000,r_bottom_ohm=1000,load_ohm=1000))
        q = '输入 6 V，上臂 1 kΩ，下臂 1 kΩ，负载改为 1 kΩ，输出电压是否至少 2000 mV？'
        check_call(q, calc)
        self.assertTrue(output_limits(calc,q)[0]['passed'])
        self.assertFalse(output_limits(calc,q.replace('至少','高于'))[0]['passed'])
        with self.assertRaises(InputMismatch):
            check_call(q.replace('输入 6','输入 5'), calc)

    def test_repair_line_only_inside_the_selected_source(self):
        req = dict(qualitative=True,sources={'a':'同相增益受反馈比影响。\n注意摆幅。','b':'负载有限。'})
        def resolve(value):
            return checked_quotes({'quotes':[{'id':1,'line':value}]},{'ids':['a']},req)
        self.assertEqual(resolve('2'), resolve('注意摆幅。'))
        for bad in ('摆幅', '负载有限。',0,-1,'3',True):
            with self.assertRaises(ValueError):
                resolve(bad)

    def test_methods_recover_later_prose_without_renumbering_citations(self):
        sources = {'one':'引用原行'}
        hits = {str(i):dict(text='数值表',spec=True) for i in range(8)}
        hits.update(a=dict(text='原理',path='f',page=1),b=dict(text='同页',path='f',page=1),
                    c=dict(text='应用',path='f',page=2),d=dict(text='x'*12000,path='d'))
        qualitative_sources(sources,hits)
        self.assertEqual(list(sources),['one','a','c'])

    def test_recompute_single_explicit_edit_only(self):
        previous = dict(source_id='src',quote='公式',source_kind='principle',
                        calculation=calculate('voltage_divider',dict(vin_v=8,r_top_ohm=2000,r_bottom_ohm=3000,load_ohm=1000)))
        args = repeat_arguments(previous,'只把负载换成 8 kΩ，复算，其余条件不变。')
        self.assertEqual(args['inputs'],dict(vin_v=8,r_top_ohm=2000,r_bottom_ohm=3000,load_ohm=8000))
        self.assertEqual(previous['calculation']['inputs']['load_ohm'],1000)
        for question in ('按新条件重算', '其他不变，复算截止频率', '只调整负载，复算'):
            self.assertIsNone(repeat_arguments(previous,question))

    def test_preserve_bounds_and_reject_silent_changes(self):
        first = calculate('rc_lowpass',dict(r_ohm=2000,c_nf=10))
        second = calculate('rc_lowpass',dict(r_ohm=2000,c_nf=100))
        previous = dict(question='截止频率低于 2 kHz',circuit_reviews=[dict(calculation=first)])
        q = '只将电容改为 100 nF，其他不变，复算满足原要求吗？'
        with self.assertRaises(InputMismatch):
            check_continuation(calculate('rc_lowpass',dict(r_ohm=1500,c_nf=100)),q,[previous])
        check_continuation(second,q,[previous])
        self.assertEqual(criteria(second,'新算例',[previous]),[])
        self.assertFalse(criteria(second,q+'截止频率必须低于 500 Hz',[previous])[0]['passed'])
        self.assertFalse(criteria(second,q,[previous,dict(question='其他话题')]))
        state = dict(question=q,turns=[previous],reviews=[dict(source_id='src',quote='依据',
                     document_hash='hash',calculation=second)],evidence={'src':dict(text='依据',document_hash='hash')})
        text = verified_answer(state,'不满足，建议改为 99 nF。',lambda *a,**kw:None)
        self.assertTrue(text.startswith('满足截止频率低于 2000 Hz'))
        self.assertIn('200 µs',text)
        self.assertNotIn('99 nF',text)
