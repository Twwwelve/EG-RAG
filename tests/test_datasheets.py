import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from eg_rag.agent.claim_support import assess_claims, bind_parallel_devices, deliver_claims, evidence_blocks, evidence_questions, support_request
from eg_rag.agent.datasheet_delivery import available_columns, question_conditions, scoped_request
from eg_rag.tools.datasheet_values import condition_assignments, condition_covers, restore_condition_symbols, supported_quantities
from eg_rag.tools.knowledge import Knowledge

try:
    import pymupdf
except ImportError:
    pymupdf = None


class DatasheetClaims(unittest.TestCase):
    def test_missing_second_manual_cannot_inherit_first_devices_value(self):
        question = 'ZX410 和 ZX420 各自的地电流最大值是多少？'
        key = 'c'*24
        spec = {'section':'Electrical Characteristics','parameter':'Ground current','unit':'µA',
                'conditions':'','limits':{'max':'8'},'defaults':'','footnotes':[]}
        sources = {key:'Ground current maximum 8 µA'}
        request = {'question':question, 'sources':sources, 'blocks':evidence_blocks(question,sources),
                   'source_info':{key:{'path':'ZX410.pdf','spec':spec}}}
        bind_parallel_devices(request)
        result = assess_claims('{"checks":[]}',request)
        self.assertEqual([item['source'] for item in result['kept']], [key])
        self.assertEqual([(gap['need'],gap['part']) for gap in result['gaps']], [('spec','ZX420')])
        self.assertIn('ZX420',deliver_claims(**result))

    def test_measured_points_are_compared_against_each_devices_recommended_range(self):
        question = '比较 ZX410 和 ZX420。分别给出推荐输入共模范围。实测 −200 mV 与 +4 V 每款是否覆盖？'
        spec = {'section':'Recommended Operating Conditions','parameter':'Common-mode input range',
                'unit':'V','limits':{'min':'-0.1','max':'3.6'},'conditions':'','defaults':'','footnotes':[]}
        first, second = 'a'*24, 'b'*24
        sources = {first:'device A', second:'device B'}
        request = {'question':question, 'sources':sources, 'blocks':evidence_blocks(question,sources),
                   'source_info':{first:{'path':'ZX410.pdf','spec':spec},
                                  second:{'path':'ZX420.pdf','spec':{**spec,'limits':{'min':'-1','max':'5'}}}}}
        bind_parallel_devices(request)
        result = assess_claims('{"checks":[]}',request)
        self.assertFalse(result['gaps'])
        self.assertEqual([item['source'] for item in result['kept']], [first,first,second,second])
        answer = deliver_claims(**result)
        self.assertEqual(answer.count('超出该规格'), 2)
        self.assertEqual(answer.count('范围内。'), 2)
        self.assertIn('**ZX410** -200 mV 低于',answer)
        self.assertIn('**ZX420** +4 V 落在',answer)
        request['source_info'][second]['spec']['section'] = 'Absolute Maximum Ratings'
        result = assess_claims('{"checks":[]}',request)
        self.assertEqual(len(result['gaps']),2)
        self.assertEqual({item['source'] for item in result['kept']},{first})

    def test_multiple_devices_reuse_only_their_own_prior_limits(self):
        question = '还是刚才两款。结温覆盖 −20 °C 至 +60 °C。各自地电流最大值是多少？可以沿用刚才的室温最大值做整个温区的预算吗？'
        info = {}
        for part, maximum in [('ZX410','7'),('ZX420','9')]:
            for temp, value in [('25°C','7'),('-20°C to 60°C',maximum)]:
                spec = {'section':'Electrical Characteristics','parameter':'Ground current','unit':'µA',
                        'conditions':'TJ = '+temp,'limits':{'max':value},'defaults':'','footnotes':[]}
                info[str(len(info)+1)*24] = {'path':part+'.pdf','spec':spec}
        sources = {key:'table row' for key in info}
        request = {'question':question, 'previous_question':'ZX410 和 ZX420，TJ=25°C',
                   'previous_specs':['1'*24,'3'*24], 'source_info':info, 'sources':sources,
                   'blocks':evidence_blocks(question,sources)}
        bind_parallel_devices(request)
        result = assess_claims('{"checks":[]}',request)
        self.assertFalse(result['gaps'])
        answer = deliver_claims(**result)
        self.assertIn('**ZX410** 可以沿用', answer)
        self.assertIn('**ZX420** 不能直接沿用', answer)

    def test_decision_keeps_application_paragraph_after_numeric_rows(self):
        hits = {str(i):{'page':1,'text':'row','spec':{'parameter':'Input voltage'}} for i in range(6)}
        hits['detail'] = {'page':8, 'text':'Output swing depends on load current.'}
        request = support_request('是否能保证输出摆幅？','[draft]',hits,[],include_tables=True)
        self.assertIn('detail',request['sources'])

    def test_parallel_requests_keep_shared_rails_but_bind_each_state_and_parameter(self):
        standby, active = 'a'*24, 'b'*24
        question = ('查 ZX410。保持 VDD=5 V，分别给 VON=0 V 时的 ISD 和 '
                    'VON=5 V 时的 IQ 最大值与工况。')
        spec = {'section':'Electrical Characteristics','parameter':'I Shutdown current SD','unit':'μA',
                'conditions':'VON = 0 V','defaults':'VDD = 5 V','limits':{'max':'0.8'},'footnotes':[]}
        request = {'question':question, 'sources':{standby:'MAX 0.8 μA',active:'MAX 10 μA'},
                   'source_info':{standby:{'spec':spec, 'path':'ZX410.pdf','page':6},
                                  active:{'spec':{**spec,'parameter':'I Quiescent current Q','limits':{'max':'10'},
                                                  'conditions':'VON = 5 V'},'path':'ZX410.pdf','page':6}}}
        request['blocks'] = evidence_blocks(question, request['sources'])
        request['questions'] = [block['text'] for block in request['blocks']]
        self.assertEqual(len(request['blocks']), 2)
        for block, voltage in zip(request['blocks'], ('0','5')):
            scoped = scoped_request(request, block)
            self.assertEqual(question_conditions(scoped), condition_assignments(f'VDD=5 V, VON={voltage} V'))
        result = assess_claims('{"checks":[]}', request)
        self.assertFalse(result['gaps'])
        self.assertEqual([claim['source'] for claim in result['kept']], [standby,active])

        # The first item is still deliverable even if the second row is missing
        # and a verifier tries to cite the first row for both states.
        del request['source_info'][active]
        receipt = {'block':2,'verdict':'table','source':standby,'columns':['max']}
        result = assess_claims(json.dumps({'checks':[receipt]}), request)
        self.assertEqual([claim['source'] for claim in result['kept']], [standby])
        self.assertEqual([gap['block'] for gap in result['gaps']], [2])
        self.assertIn('VON=5 V', deliver_claims(**result))

    def test_alternative_supply_description_does_not_inherit_the_off_rail(self):
        question = 'ZX410 的 VCC=0 V。请对比 Ioff 和有供电时的 IOZ 测试条件及含义。'
        blocks = evidence_blocks(question, [])
        self.assertEqual(len(blocks), 2)
        self.assertIn('含义', blocks[0]['text'])
        self.assertIn('含义', blocks[1]['text'])
        self.assertIn('VCC', question_conditions(scoped_request({'question':question}, blocks[0])))
        self.assertNotIn('VCC', question_conditions(scoped_request({'question':question}, blocks[1])))

        question += '哪项原厂规格适合评估刚才的断电漏电？'
        off, powered = 'a'*24, 'b'*24
        row = {'section':'Electrical Characteristics','parameter':'Ioff','unit':'μA','defaults':'','footnotes':[],
               'limits':{'max':'±10'},'conditions':'VCC = 0 V'}
        sources = {off:'Ioff MAX ±10 μA', powered:'IOZ MAX 10 μA'}
        blocks = evidence_blocks(question, sources)
        request = {'question':question, 'sources':sources, 'blocks':blocks,'questions':[block['text'] for block in blocks],
                   'source_info':{off:{'path':'ZX410.pdf','spec':row},
                                  powered:{'path':'ZX410.pdf','spec':{**row,'parameter':'IOZ','conditions':'VCC = 3.6 V'}}}}
        result = assess_claims('{"checks":[]}', request)
        self.assertFalse(result['gaps'])
        self.assertIn(f'应查手册的 Ioff 规格。 [{off}]', deliver_claims(**result))

    def test_three_loads_with_an_implied_variable_are_independent(self):
        question = 'ZX410 在 TA=25 °C。输出摆幅最大值在 RL=10 kΩ 和 2 kΩ 和 RL=1 kΩ 下分别是多少？'
        blocks = evidence_blocks(question, [])
        self.assertEqual(len(blocks), 3)
        expected = [condition_assignments(f'TA=25 °C, RL={value} kΩ') for value in ('10','2','1')]
        self.assertEqual([question_conditions(scoped_request({'question':question}, b)) for b in blocks],
                         expected)

    def test_separate_sentences_and_named_modes_both_preserve_each_branch(self):
        question = 'ZX410，VCC=0 V 的 Ioff 最大值是多少？VCC=3 V 的 IOZ 最大值是多少？'
        blocks = evidence_blocks(question, [])
        self.assertEqual(len(blocks), 2)
        self.assertTrue(all(block.get('scope') for block in blocks))
        inherited = {'question':'沿用刚才的器件和条件。', 'previous_question':question}
        self.assertNotIn('VCC', question_conditions(inherited))
        phrased = 'ZX410，分别给出断电漏电和正常供电时的高阻态漏电最大值。'
        blocks = evidence_blocks(phrased, [])
        self.assertEqual(len(blocks), 2)
        self.assertTrue(all(block.get('scope') for block in blocks))

    def test_detached_pdf_subscripts_keep_conditions_on_the_correct_quantity(self):
        self.assertEqual(restore_condition_symbols('V = 5 V, I = 0 A ON OUT, VIN = 5 V'),
                         'VON = 5 V, IOUT = 0 A, VIN = 5 V')
        self.assertEqual(restore_condition_symbols('V or V = 5.5V I O'), 'VI or VO = 5.5V')
        self.assertEqual(restore_condition_symbols('V = 0 to 5.5V O'), 'VO = 0 to 5.5V')

    def test_qualitative_guarantee_with_manual_test_conditions_can_be_delivered(self):
        key = 'a'*24
        q = '能只凭这条规格保证整条线的总漏电吗？'
        spec = {'section':'Electrical Characteristics','parameter':'Ioff','unit':'μA',
                'conditions':'VCC = 0 V, VO = 5.5 V','defaults':'','limits':{'max':'±10'},'footnotes':[]}
        request = {'question':q,'questions':[q],'sources':{key:'PARAMETER: Ioff\nMAX ±10 μA'},
                   'source_info':{key:{'spec':spec,'page':6}},
                   'blocks':[{'block':1,'text':q,'ids':[key]}]}
        receipt = {'block':1,'verdict':'conditional','quotes':[{'id':key,'line':1}],
                   'answer':'不能。该规格只涵盖 VCC = 0 V、VO = 5.5 V 时这一个器件的漏电。'}
        result = assess_claims(json.dumps({'checks':[receipt]}),request)
        self.assertFalse(result['gaps'])
        self.assertIn('不能', deliver_claims(**result))
        receipt['answer'] = '不能。该规格涵盖的最大值是 5.5 V。'
        self.assertFalse(assess_claims(json.dumps({'checks':[receipt]}),request)['kept'])

    def test_recovers_each_requested_column_from_the_matching_condition_row(self):
        room, hot, near_rail, other = ('a'*24,'b'*24,'c'*24,'d'*24)
        full = '全温最大值是多少'
        question = '查 ZX410。VS=5 V、TA=25 °C，按表头默认工况，VOS 典型值是多少？最大值是多少？' + full
        spec = {'section':'Electrical Characteristics','parameter':'VOS Input offset voltage','unit':'mV',
                'limits':{'typical':'±0.7','max':'±1.2'},'conditions':'VS = 5 V',
                'defaults':'TA = -40 °C to 125 °C, VCM = VS/2. Typical values are at TA = 25 °C.',
                'footnotes':[]}
        specs = {
            room: {**spec,'conditions':'VS = 5 V, TA = 25 °C'},
            hot: {**spec,'limits':{'max':'±3.1'},'conditions':'VS = 5 V, TA = -40 °C to 125 °C'},
            near_rail: {**spec,'limits':{'typical':'±4.6','max':'±5.3'},'conditions':'VS = 5 V, TA = 25 °C, VCM = (V+) - 0.1 V'},
            other: {**spec,'limits':{'max':'±0.1'},'conditions':'VS = 5 V, TA = 25 °C'},
        }
        questions = evidence_questions(question)
        request = {'question':question, 'questions':questions, 'sources':{key:'Specification' for key in specs},
                   'source_info':{key:{'spec':value,'path':'ZX410.pdf' if key != other else 'ZX411.pdf','page':5}
                                  for key,value in specs.items()},
                   'blocks':[{'block':i,'text':q,'ids':list(specs)} for i,q in enumerate(questions,1)]}
        checks = [{'block':1,'verdict':'table','source':room,'columns':['typical']},
                  {'block':2,'verdict':'gap','need':'spec','target':'最大值','missing':'最大值'},
                  {'block':3,'verdict':'table','source':room,'columns':['max']}]
        result = assess_claims(json.dumps({'checks':checks}), request)
        answer = deliver_claims(**result)
        self.assertEqual(len(questions), 3)
        self.assertFalse(result['gaps'] or result['rejected'])
        self.assertIn(f'典型值 ±0.7 mV，最大值 ±1.2 mV [{room}]', answer)
        self.assertIn(f'最大值 ±3.1 mV [{hot}]', answer)
        self.assertNotIn(near_rail, answer)
        self.assertNotIn(other, answer)

    def test_temperature_change_covers_an_interval_and_keeps_previous_load(self):
        room, narrow, wide, wrong, raw = ('a'*24,'b'*24,'c'*24,'d'*24,'e'*24)
        spec = {'section':'Electrical Characteristics','parameter':'IGND Ground current','unit':'nA',
                'limits':{'max':'16'}, 'conditions':'IOUT=0 mA, TJ = 25 °C','defaults':'VIN = 3 V','footnotes':[]}
        specs = {room:spec,
                 narrow:{**spec,'conditions':'IOUT=0 mA, TJ = -40 °C to +85 °C','limits':{'max':'23'}},
                 wide:{**spec,'conditions':'IOUT=0 mA, TJ = -40 °C to +125 °C','limits':{'max':'41'}},
                 wrong:{**spec,'conditions':'IOUT=300 mA, TJ = -40 °C to +125 °C','limits':{'max':'900'}}}
        question = '同一款电源，电压和负载不变，结温范围改为 −40 至 +125 °C。还能沿用刚才的 IGND 最大值吗？请给全温的 IGND 最大值。'
        questions = evidence_questions(question)
        sources = {key:'Manual' for key in [*specs, raw]}
        request = {'question':question, 'questions':questions, 'sources':sources,
                   'previous_question':'ZX410，VIN=3 V、IOUT=0 mA、TJ=25 °C 时 IGND 最大值是多少？',
                   'previous_specs':[room],
                   'source_info':{key:{'spec':data,'path':'ZX410.pdf','page':5} for key,data in specs.items()},
                   'blocks':[{'block':i,'text':q,'ids':list(sources)} for i,q in enumerate(questions,1)]}
        checks = [{'block':1,'verdict':'table','source':raw,'operation':'reuse','previous':room},
                  {'block':2,'verdict':'table','source':wrong,'columns':['max']}]
        result = assess_claims(json.dumps({'checks':checks}), request)
        answer = deliver_claims(**result)
        self.assertFalse(result['gaps'] or result['rejected'])
        self.assertIn('不能直接沿用', answer)
        self.assertIn(f'最大值 41 nA [{wide}]', answer)
        self.assertEqual(answer.count('最大值 41 nA'), 1)
        self.assertNotIn(wrong, answer)
        self.assertNotIn(narrow, answer)
        temp = condition_assignments(question)['TJ']
        self.assertTrue(condition_covers(temp, condition_assignments('TJ=25 °C')['TJ']))
        self.assertFalse(condition_covers(condition_assignments('TJ = -40 °C to 85 °C')['TJ'], temp))

    def test_typical_column_is_not_promoted_to_a_temperature_range_guarantee(self):
        spec = {'limits':{'typical':'8','max':'12'}, 'defaults':'All typical values are at TJ = 25 °C.',
                'footnotes':[], 'parameter':'Output current', 'section':'Electrical Characteristics',
                'unit':'mA', 'conditions':'TJ = -40 °C to 125 °C'}
        target = '全温的典型值是多少'
        key = 'a'*24
        request = {'question':'TJ = -40 至 125 °C', 'questions':[target],
                   'blocks':[{'block':1,'text':target,'ids':[key]}],
                   'sources':{key:'TYP 8 mA'}, 'source_info':{key:{'page':4,'spec':spec}}}
        self.assertEqual(available_columns(spec, request, target), {'max'})
        receipt = {'block':1,'verdict':'conditional','quotes':[{'id':key,'line':1}],
                   'scope':{'kind':'typical','conditions':[]}}
        self.assertFalse(assess_claims(json.dumps({'checks':[receipt]}), request)['kept'])
        request['question'] = 'TJ=25 °C'
        self.assertEqual(available_columns(spec, request, '典型和最大值是多少'), {'typical','max'})

    def test_guarantee_checks_an_explicit_receiver_threshold_against_the_minimum(self):
        key = 'a'*24
        question = 'ZX410 接收端要求至少 3.90 V。VOH 最小值是多少？能保证满足接收端要求吗？'
        questions = evidence_questions(question)
        spec = {'section':'Electrical Characteristics','parameter':'VOH High level output voltage','unit':'V',
                'limits':{'min':'3.80','typical':'4.30'},'conditions':'VCC = 4.5 V, IOH = -8 mA, TA = 85 °C',
                'defaults':'','footnotes':[]}
        request = {'question':question, 'questions':questions, 'sources':{key:'Manual row'},
                   'source_info':{key:{'spec':spec,'path':'ZX410.pdf'}},
                   'blocks':[{'block':i,'text':q,'ids':[key]} for i,q in enumerate(questions,1)]}
        result = assess_claims('{"checks":[]}', request)
        self.assertFalse(result['gaps'])
        answer = deliver_claims(**result)
        self.assertIn('无法保证满足 3.90 V', answer)
        self.assertIn('TA = 85 °C', answer)
        self.assertNotIn('4.30 V', answer)

    def test_structured_rows_survive_draft_and_reply_without_repeating_values(self):
        raw, table = 'a'*24, 'b'*24
        hits = {raw:{'text':'Long plain text'}, table:{'text':'MAX 14 mV', 'spec':True}}
        request = support_request('输出限值是多少？', f'[{raw}]', hits, [], include_tables=True)
        self.assertIn(table, request['sources'])
        spec = {'section':'Electrical Characteristics','parameter':'Output voltage','unit':'mV',
                'limits':{'max':'14'},'conditions':'VCC = 5 V','defaults':'TA = 25 °C','footnotes':[]}
        request.update(questions=['输出限值是多少'], blocks=[{'block':1,'text':'输出限值是多少','ids':[raw,table]}],
                       source_info={table:{'page':7,'spec':spec}})
        row = {'block':1,'verdict':'table','source':2,'columns':['max']}
        answer = deliver_claims(**assess_claims(json.dumps({'checks':[row]}), request))
        self.assertIn('14 mV', answer)
        self.assertIn('VCC = 5 V', answer)
        self.assertIn(table, answer)

    def test_measured_limit_comparison_and_unanswered_judgment(self):
        key = 'a'*24
        q = '本板实测 3.8 V。是否仍在推荐范围内，且这能否保证功能正常？'
        questions = evidence_questions(q)
        self.assertEqual(len(questions), 2)
        spec = {'section':'Recommended Operating Conditions','parameter':'Supply voltage','unit':'V',
                'limits':{'min':'1.4','max':'3.6'},'conditions':'','defaults':'','footnotes':[]}
        request = {'question':q,'questions':questions,'sources':{key:'MIN 1.4 V\nMAX 3.6 V'},
                   'blocks':[{'block':n,'text':text,'ids':[key]} for n,text in enumerate(questions,1)],
                   'source_info':{key:{'page':7,'spec':spec}}}
        row = {'block':1,'verdict':'table','source':key,'columns':['min','typical','max'],
               'operation':'compare','value':'3.8 V'}
        result = assess_claims(json.dumps({'checks':[row]}), request)
        self.assertIn('3.8 V 高于上限 3.6 V', result['kept'][0]['text'])
        self.assertEqual([g['block'] for g in result['gaps']], [2])
        for forged in ('8 V', '3.8 mV'):
            row['value'] = forged
            self.assertFalse(assess_claims(json.dumps({'checks':[row]}), request)['kept'])
        row['value'] = '3.8 V'
        spec['section'] = 'Absolute Maximum Ratings'
        spec['limits'] = {'max':'4'}
        request['blocks'][0]['text'] = '是否超出绝对最大额定'
        result = assess_claims(json.dumps({'checks':[row]}), request)
        self.assertIn('无法据此保证功能正常', deliver_claims(**result))
        self.assertFalse(result['gaps'])

    def test_shared_table_row_keeps_each_judgment_and_just_one_set_of_conditions(self):
        primary, alternate = 'a'*24, 'b'*24
        spec = {'section':'Recommended Operating Conditions','parameter':'Input voltage','unit':'V',
                'limits':{'min':'-0.2','nominal':'2.5','max':'5'},'conditions':'Mode A','defaults':'TA = 25 °C',
                'footnotes':['Referenced to GND.']}
        questions = ['-250 mV 是否超出范围', '4.8 V 是否在范围内', 'Mode A 标称值是多少', 'Mode B 最大值是多少']
        sources = {primary:'Input voltage in mode A',alternate:'Input voltage in mode B'}
        request = {'question':'；'.join(questions), 'questions':questions, 'sources':sources,
                   'blocks':[{'block':i,'text':question,'ids':list(sources)} for i,question in enumerate(questions,1)],
                   'source_info':{primary:{'spec':spec}, alternate:{'spec':{**spec,'conditions':'Mode B'}}}}
        result = assess_claims(json.dumps({'checks':[
            {'block':1,'verdict':'table','source':1,'operation':'compare','value':'-250 mV'},
            {'block':2,'verdict':'table','source':primary,'operation':'compare','value':'4.8 V'},
            {'block':3,'verdict':'table','source':primary,'columns':['nominal']},
            {'block':4,'verdict':'table','source':alternate,'columns':['max']},
        ]}), request)
        answer = deliver_claims(**json.loads(json.dumps(result)))
        self.assertFalse(result['gaps'] or result['rejected'])
        self.assertIn(f'-250 mV 低于下限 -0.2 V，超出该规格。 [{primary}]', answer)
        self.assertIn(f'4.8 V 落在 -0.2–5 V 范围内。 [{primary}]', answer)
        self.assertIn(f'最小值 -0.2 V，标称值 2.5 V，最大值 5 V [{primary}]', answer)
        self.assertIn(f'最大值 5 V [{alternate}]', answer)
        self.assertEqual(answer.count('推荐工作条件 · Input voltage'), 2)
        self.assertEqual(answer.count('Mode A；TA = 25 °C；Referenced to GND.'), 1)
        self.assertIn('Mode B；TA = 25 °C；Referenced to GND.', answer)
        self.assertEqual(deliver_claims([{'text':'已存的核验结论'}], []), '已存的核验结论')

    def test_quote_fallback_and_table_delivery_share_the_same_row(self):
        key = 'a'*24
        questions = ['最小值是多少', '最大值是多少']
        spec = {'section':'Electrical Characteristics','parameter':'Output voltage','unit':'mV',
                'limits':{'min':'10','max':'14'},'conditions':'VCC = 5 V','defaults':'TA = 25 °C','footnotes':[]}
        request = {'question':'；'.join(questions),'questions':questions,
                   'blocks':[{'block':i,'text':q,'ids':[key]} for i,q in enumerate(questions,1)],
                   'sources':{key:'MIN 10 mV\nMAX 14 mV'},'source_info':{key:{'page':7,'spec':spec}}}
        result = assess_claims(json.dumps({'checks':[
            {'block':1,'verdict':'table','source':key,'columns':['min']},
            {'block':2,'verdict':'conditional','quotes':[{'id':key,'line':2}],
             'scope':{'kind':'max','conditions':[]}},
        ]}), request)
        answer = deliver_claims(**result)
        self.assertFalse(result['gaps'] or result['rejected'])
        self.assertEqual(answer.count(spec['parameter']), 1)
        self.assertEqual(answer.count('VCC = 5 V'), 1)
        self.assertIn(f'最小值 10 mV，最大值 14 mV [{key}]', answer)

    def test_reuse_requires_a_read_old_row_and_actual_condition_change(self):
        first, second = 'a'*24, 'b'*24
        q = 'VCC 换成 15 V。还能沿用刚才的限值吗？请给新限值。'
        questions = evidence_questions(q)
        old = {'section':'Electrical Characteristics','parameter':'Output voltage','unit':'mV',
               'limits':{'max':'14'},'conditions':'V = 5V CC','defaults':'','footnotes':[]}
        current = {**old,'limits':{'max':'40'},'conditions':'V = 15V CC'}
        request = {'question':q,'questions':questions,'sources':{first:'MAX 14 mV',second:'MAX 40 mV'},
                   'blocks':[{'block':1,'text':questions[0],'ids':[first,second]},
                             {'block':2,'text':questions[1],'ids':[first,second]}],
                   'source_info':{first:{'page':7,'spec':old},second:{'page':7,'spec':current}},
                   'previous_question':'VCC=5 V 时输出范围是多少？','previous_specs':[first]}
        row = {'block':1,'verdict':'table','source':second,'operation':'reuse','previous':first}
        result = assess_claims(json.dumps({'checks':[row]}), request)
        self.assertIn('不能直接沿用', result['kept'][0]['text'])
        request['blocks'][1]['text'] = '请给 15 V 那一行的最大值'
        mistake = {'block':2,'verdict':'table','source':'invalid'}
        result = assess_claims(json.dumps({'checks':[row, mistake]}), request)
        self.assertFalse(result['gaps'])
        self.assertIn('40 mV', deliver_claims(**result))
        table_only = {'block':2,'verdict':'table','source':second}
        answer = deliver_claims(**assess_claims(json.dumps({'checks':[row, table_only]}), request))
        self.assertIn('不能直接沿用', answer)
        self.assertIn(f'[{first}]', answer)
        self.assertEqual(answer.count('最大值 40 mV'), 1)
        self.assertEqual(answer.count('V = 15V CC'), 1)
        result = assess_claims(json.dumps({'checks':[table_only]}), request)
        self.assertIn('不能直接沿用', deliver_claims(**result))
        self.assertFalse(result['gaps'])
        request['source_info'][first]['path'] = request['source_info'][second]['path'] = 'manual.pdf'
        result = assess_claims(json.dumps({'checks':[mistake]}), request)
        self.assertIn('不能直接沿用', deliver_claims(**result))
        self.assertIn('40 mV', deliver_claims(**result))
        self.assertFalse(result['gaps'])
        request['previous_specs'] = []
        self.assertFalse(assess_claims(json.dumps({'checks':[row]}), request)['kept'])

    def test_conditions_that_describe_same_value_remain_with_that_question(self):
        question = '静态电流典型值是多少？注明 EN 状态、负载和开关状态。'
        self.assertEqual(len(evidence_questions(question)), 1)
        question = '全温最小值是多少？同时给出这条规格的结温和输入电压条件。'
        self.assertEqual(len(evidence_questions(question)), 1)

    def test_plain_passage_falls_back_to_named_parameter_after_state_change(self):
        old_id, raw_id, new_id, reduced_id, other_id = [char * 24 for char in 'abcde']
        old = {'section':'Electrical Characteristics','parameter':'I Operating quiescent current Q','unit':'μA',
               'limits':{'typical':'32','max':'60'},'conditions':'EN = High',
               'defaults':'VIN = 5 V and TJ = 25 °C', 'footnotes':[]}
        new = {**old,'parameter':'I Shutdown current SD(2)','conditions':'EN = Low',
               'limits':{'typical':'0.8','max':'9'},'footnotes':['Current into VIN.']}
        reduced = {**new,'conditions':'EN = Low TJ = -20°C to +70°C','limits':{'typical':'0.8','max':'3'}}
        unrelated = {**new,'limits':{'typical':'0.2'}}
        q = '沿用器件，VIN=5 V，TJ=25 °C，EN 拉低。能继续按刚才的静态电流作为关断典型值吗？请查关断电流典型值。'
        parts = evidence_questions(q)
        sources = {old_id:'Old measurement',raw_id:'The shutdown current is listed in the table.',
                   new_id:'New measurement',reduced_id:'Narrow temperature range',other_id:'Unrelated measurement'}
        info = {key:{'path':'manual.pdf','spec':spec} for key,spec in
                [(old_id,old),(new_id,new),(reduced_id,reduced),(other_id,unrelated)]}
        info[other_id]['path'] = 'other.pdf'
        info[raw_id] = {'path':'manual.pdf','page':6}
        request = {'question':q,'questions':parts,'previous_question':'查 AX204 的静态电流。',
                   'previous_specs':[old_id],'sources':sources,'source_info':info,
                   'blocks':[{'block':i,'text':text,'ids':list(sources)} for i,text in enumerate(parts,1)]}
        receipts = {'checks':[{'block':1,'verdict':'table','operation':'reuse','source':raw_id,'previous':old_id},
                              {'block':2,'verdict':'table','source':raw_id,'columns':['typical']}]}
        result = assess_claims(json.dumps(receipts), request)
        answer = deliver_claims(**result)
        self.assertFalse(result['gaps'])
        self.assertIn('不能直接沿用', answer)
        self.assertIn('典型值 0.8 μA', answer)
        self.assertIn('EN = Low', answer)
        self.assertIn(f'[{new_id}]', answer)
        self.assertNotIn(f'[{raw_id}]', answer)
        self.assertNotIn('最大值', answer)

        # Conflicting typical values, contradictory conditions or provenance
        # outside the selected manual must never turn into an asserted value.
        for change in ('conflict', 'other manual', 'wrong voltage', 'no changed state'):
            with self.subTest(change=change):
                reduced['limits']['typical'] = '1.2' if change == 'conflict' else '0.8'
                info[new_id]['path'] = info[reduced_id]['path'] = 'other.pdf' if change == 'other manual' else 'manual.pdf'
                request['question'] = (q.replace('VIN=5 V','VIN=10 V') if change == 'wrong voltage'
                                       else q.replace('EN 拉低','EN 拉高') if change == 'no changed state' else q)
                self.assertFalse(assess_claims(json.dumps(receipts), request)['kept'])

    def test_normalizes_dimensions_sign_and_range_order(self):
        self.assertTrue(supported_quantities('0.012 V', '12 mV'))
        self.assertTrue(supported_quantities('−0.3–5.5 V', '-300 mV to 5500 mV'))
        self.assertTrue(supported_quantities('2 µA', '0.002 mA'))
        for claim in ('12 V', '-12 mV', '±12 mV', '12 mA'):
            with self.subTest(claim=claim):
                self.assertFalse(supported_quantities(claim, '12 mV'))
        self.assertFalse(supported_quantities('5.5–1.4 V', '1.4 V to 5.5 V'))
        self.assertFalse(supported_quantities('最小值 5.5 V，最大值 1.4 V', 'MIN 1.4 V, MAX 5.5 V'))

    def test_table_conditions_and_limits_are_bound_to_the_same_row(self):
        key = 'a'*24
        q = 'VCC=5 V 时输出范围是多少？'
        spec = {'section':'Electrical Characteristics','parameter':'Output voltage','unit':'mV',
                'limits':{'min':'10','max':'14'},'conditions':'VCC = 5 V','defaults':'TA = 25 °C','footnotes':[]}
        request = {'question':q,'questions':[q], 'blocks':[{'block':1,'text':q,'ids':[key]}],
                   'sources':{key:'MIN 10 mV\nMAX 14 mV'},'source_info':{key:{'page':7,'spec':spec}}}
        row = {'block':1,'verdict':'conditional','quotes':[{'id':key,'line':1},{'id':key,'line':2}],
               'scope':{'kind':'range','conditions':[]},'answer':'最小 10 mV，最大 14 mV。'}
        self.assertIn('VCC = 5 V', deliver_claims(**assess_claims(json.dumps({'checks':[row]}), request)))
        wrong = {**row, 'answer':'最小 14 mV，最大 10 mV。'}
        corrected = deliver_claims(**assess_claims(json.dumps({'checks':[wrong]}), request))
        self.assertIn('最小值 10 mV', corrected)
        self.assertNotIn('最小 14 mV', corrected)
        extra = {**row, 'answer':'输出范围为 10–14 mV，也适用于 22 V。'}
        fallback = deliver_claims(**assess_claims(json.dumps({'checks':[extra]}), request))
        self.assertIn('最小值 10 mV', fallback)
        self.assertNotIn('22 V', fallback)
        request['question'] = 'VCC=15 V 时输出范围是多少？'
        self.assertFalse(assess_claims(json.dumps({'checks':[row]}), request)['kept'])
        request['question'] = 'AMP123A 在 VCC=5 V 时输出范围是多少？'
        spec['conditions'] = 'VCC = 5 V, AMP123B'
        self.assertFalse(assess_claims(json.dumps({'checks':[row]}), request)['kept'])

    def test_rejects_wrong_unit_sign_and_other_mode_at_delivery(self):
        key = 'a'*24
        question = '该档的输出是多少？'
        request = {
            'questions': [question], 'question': question,
            'blocks': [{'block':1, 'text':question, 'ids':[key]}],
            'sources': {key: 'Mode A: 25 °C, VDD = 5 V.\nMode A: output = 12 mV.\nMode B: 85 °C, VDD = 3 V.'},
            'source_info': {key: {'page':7}},
        }
        for answer, line in [('输出是 12 V。', 1), ('输出是 −12 mV。', 1), ('输出是 12 mV。', 3),
                             ('输出是 0.012 V。', 1)]:
            with self.subTest(answer=answer, line=line):
                rows = [{'block':1, 'verdict':'conditional', 'answer':answer, 'quotes':[{'id':1,'line':2}],
                         'scope':{'kind':'typical','conditions':[{'id':1,'line':line}]}}]
                result = assess_claims(json.dumps({'checks':rows}), request)
                output = deliver_claims(**result)
                self.assertEqual(bool(result['kept']), answer == '输出是 0.012 V。')
                self.assertNotIn('85 °C', output)


@unittest.skipIf(pymupdf is None, 'PDF extras unavailable')
class DatasheetCache(unittest.TestCase):
    def test_only_inherits_a_cell_when_its_geometry_spans_the_next_row(self):
        from eg_rag.integrations.datasheets import table_specs

        grid = [
            ['PARAMETER', None,'TEST CONDITIONS','MIN','MAX','UNIT'],
            ['IIN','Input A','VI = 3 V','','2','μA'],
            ['ILEAK',None,'VI = 0 V','','3','μA'],
            [None,None,'VI = 5 V','','4',None],
        ]
        rows = []
        for i in range(len(grid)):
            top = i * 20
            cells = [(x,top,x+20,top+20) for x in range(0,120,20)]
            for j, value in enumerate(grid[i]):
                if value is None:
                    cells[j] = None
            if i == 2:
                cells[0], cells[5] = (0,top,40,top+40), (100,top,120,top+40)
            rows.append(SimpleNamespace(bbox=(0,top,120,top+20),cells=cells))
        table = SimpleNamespace(rows=rows,extract=lambda: grid)
        words = [(64,4,76,14,'MIN'),(84,4,96,14,'MAX')]
        words += [(86,20*i+4,94,20*i+14,value) for i,value in enumerate(('2','3','4'),1)]

        results = list(table_specs(table, words, 'Electrical Characteristics', '', {}))

        self.assertEqual([r['parameter'] for r in results], ['IIN Input A','ILEAK','ILEAK'])
        self.assertEqual([r['limits']['max'] for r in results], ['2','3','4'])

    def test_pdf_keeps_independent_min_typ_max_for_merged_temperature_headers(self):
        from eg_rag.integrations.datasheets import page_specs

        with pymupdf.open() as document:
            page = document.new_page()
            page.insert_text((50, 63), '5.1 Electrical Characteristics')
            page.insert_text((50, 81), 'over recommended operating free-air temperature range')
            xs = (50, 145, 230, 270, 310, 350, 390, 430, 470, 520)
            for x in (50, 145, 230, 350, 470, 520):
                page.draw_line((x, 100), (x, 163))
            for x in (270, 310, 390, 430):
                page.draw_line((x, 121), (x, 163))
            for y in (100, 142, 163):
                page.draw_line((50, y), (520, y))
            page.draw_line((230, 121), (470, 121))
            for x, label in ((53,'PARAMETER'),(149,'TEST CONDITIONS'),(234,'TA = 25°C'),(354,'-40°C to 125°C'),(474,'UNIT')):
                page.insert_text((x, 114), label, fontsize=8)
            for x, label in zip(xs[2:8], ('MIN','TYP','MAX','MIN','TYP','MAX')):
                page.insert_text((x+4, 134), label, fontsize=8)
            for x, label in zip(xs, ('Input voltage','VDD = 5 V','1','2','3','0.5','','3.5','V')):
                page.insert_text((x+4, 154), label, fontsize=8)
            rows = list(page_specs(page, page.get_text(sort=True)))
        self.assertEqual([r['limits'] for r in rows], [{'min':'1','typical':'2','max':'3'}, {'min':'0.5','max':'3.5'}])
        self.assertEqual([r['conditions'] for r in rows], ['VDD = 5 V, TA = 25°C','VDD = 5 V, TA = -40°C to 125°C'])
        self.assertEqual(len({r['group'] for r in rows}), 2)

    @staticmethod
    def pdf(value):
        with pymupdf.open() as document:
            page = document.new_page()
            page.insert_text((50, 63), '5.1 Electrical Characteristics')
            page.insert_text((50, 81), 'TA = 25 C unless otherwise noted')
            xs, ys = (50, 150, 290, 355, 420, 485, 545), (100, 120, 140, 160)
            for x in xs:
                page.draw_line((x, ys[0]), (x, ys[-1]))
            for y in ys:
                page.draw_line((xs[0], y), (xs[-1], y))
            rows = [('PARAMETER', 'TEST CONDITIONS', 'MIN', 'TYP', 'MAX', 'UNIT'),
                    ('Output Voltage', 'Mode A, VDD = 5 V', '10', value, '14', 'mV'),
                    ('Output Voltage', 'Mode B, VDD = 3 V', '-9', '-6', '-3', 'mV')]
            for y, row in zip(ys, rows):
                for x, text in zip(xs, row):
                    page.insert_text((x+3, y+14), text, fontsize=9)
            return document.tobytes()

    def test_pdf_index_and_revision_invalidate_cached_rows(self):
        url = 'https://example.org/amp123.pdf'
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cfg = root/'fixture.json'
            cfg.write_text(json.dumps({'vault':'.', 'database':'index.sqlite3'}), encoding='utf-8')
            knowledge = Knowledge(cfg)
            with patch('eg_rag.integrations.cloud.download', side_effect=[
                (self.pdf('12'), 'application/pdf', url), (self.pdf('13'), 'application/pdf', url),
            ]) as download:
                original = knowledge.read_url(url, 'Output Voltage', title='AMP123')
                specs = [hit for hit in original['evidence'] if 'spec' in hit]
                row = next(hit for hit in specs if hit['spec']['limits']['typical'] == '12')
                self.assertEqual(row['spec']['unit'], 'mV')
                self.assertEqual(row['spec']['conditions'], 'Mode A, VDD = 5 V')
                self.assertIn('25 C', row['spec']['defaults'])
                self.assertTrue(knowledge.read_url(url, 'Output Voltage')['cached'])
                self.assertEqual(download.call_count, 1)
                with patch.object(knowledge, 'search', return_value=[]):
                    result = knowledge.read_url(url, 'Output Voltage VDD=5 V', limit=1)
                self.assertEqual(result['evidence'][0]['id'], row['id'])
                revised = knowledge.read_url(url, 'Output Voltage', refresh=True, title='AMP123')
                self.assertTrue(any(h.get('spec', {}).get('limits', {}).get('typical') == '13' for h in revised['evidence']))
                with self.assertRaises(ValueError):
                    knowledge.read(row['id'])
