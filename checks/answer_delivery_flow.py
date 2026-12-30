"""Exercise proposal verification and turn-local citations at the chat boundary."""
import json
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from eg_rag.agent import run_query
from eg_rag.agent.answer_intent import wants_excerpt
from eg_rag.agent.answer_stream import CheckedPreview
from eg_rag.tools.answer_checks import LOOKUP, asks_for_candidate, candidate_receipt, citation_gap, offers_candidate
from eg_rag.tools.circuit_review import calculate
from eg_rag.agent.claim_support import assess_claims, check_verdict, deliver_claims, review_messages, support_request
from eg_rag.tools.knowledge import Knowledge


def call(name, **args):
    return {'tool_calls': [{'id': name, 'function': {'name': name, 'arguments': json.dumps(args)}}]}


class AnswerDeliveryFlow(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        (root / 'notes').mkdir()
        config = root / 'fixture.json'
        config.write_text(json.dumps({'vault': 'notes', 'database': 'kb.db'}), encoding='utf8')
        self.kb = Knowledge(config)
        self.kb.install_circuit_notes()

    def test_manual_recommendation_lookup_is_distinct_from_a_new_value(self):
        question = '请自行找原厂手册，区分推荐的标称电容和最小有效电容。'
        self.assertTrue(LOOKUP.search(question))
        self.assertFalse(asks_for_candidate(question))
        self.assertTrue(asks_for_candidate(question + '再建议一个新的电容取值。'))

    def test_selection_is_not_a_setpoint_and_numeric_changes_stay_gated(self):
        question = '3.3 V 电源下要放大慢速传感器信号，该怎样选择运放？'
        for draft in ('在 3.3 V 电源下，选择运放主要看以下几点。', '供电范围 1.8–5.5 V，3.3 V 可用。',
                      '供电为 3.3 V。\n\n## 选择建议\n\n核对共模范围。'):
            self.assertFalse(offers_candidate(draft, question))
        for draft in ('选择运放后，建议把供电改为 5 V。', '选用 4.7 kΩ 反馈电阻。', '上拉电阻可用 2.2 kΩ。'):
            self.assertTrue(offers_candidate(draft, question))

    def test_compact_review_retries_quote_only_without_showing_the_passage(self):
        hit = self.kb.search('NE555',limit=1)[0]
        final = '定时电阻与定时电容共同决定脉冲持续时间。'
        reviews = []
        def client(messages, config):
            if not config.get('_claim_support'):
                if messages[-1]['role'] == 'user':
                    return call('read_evidence', chunk_id=hit['id'])
                return {'content':'\n\n'.join(['解释脉宽的依据。']*6)+f" [{hit['id']}]"}
            reviews.append(messages[0]['content'])
            request = json.loads(messages[-1]['content'])
            row = {'block':6, 'verdict':'conditional', 'quotes':[{'id':1, 'quote':'单稳态主要由定时电阻和电容决定脉宽'}]}
            if len(reviews) == 2:
                row['answer'] = final
            self.assertIn('answer', reviews[-1])
            self.assertEqual(len(request['blocks']), 6)
            return {'content':json.dumps({'checks':[row]})}
        result = run_query(self.kb, 'NE555 的单稳态脉宽由什么决定？', chat=client)
        self.assertEqual(len(reviews), 2)
        self.assertEqual(result['answer'], final+f" [{hit['id']}]")

    def test_summary_filter_rejects_copied_text_unsupported_values_and_partial_json(self):
        key = 'b'*24
        raw = '低压传感器信号调理需要考虑输入共模范围、所需输出摆幅和实际负载，不能仅凭轨到轨标记判断。'
        req = support_request('请根据资料原文总结如何选型，不需要原文。','候选', {key:{'text':raw}}, [])
        self.assertFalse(wants_excerpt(req['question']))
        self.assertFalse(wants_excerpt('给我根据原文概括一下'))
        for answer in (raw, '资料原文：'+raw, '最大供电为 12 V。', '建议改为 4.7 kΩ。', ''):
            row = {'block':1, 'verdict':'conditional', 'quotes':[{'id':key,'line':1}], 'answer':answer}
            preview = CheckedPreview(req)
            payload = json.dumps({'checks':[row]},ensure_ascii=False)
            self.assertEqual(''.join(preview(ch) for ch in payload), '')
        req['question'] = '请贴出对应原文。'
        self.assertTrue(wants_excerpt(req['question']))
        self.assertIn(raw, CheckedPreview(req)(payload))
        req['question'] = '如何选型？'
        req['withhold_proposal'] = True
        row['answer'] = '先对照实际负载检查输出摆幅。'
        checked = CheckedPreview(req)
        delivery = json.dumps({'checks':[row]},ensure_ascii=False)
        self.assertEqual(checked(delivery[:-3]), '')
        self.assertEqual(checked(delivery[-3:]), row['answer']+f' [{key}]')
        self.assertIn('只保留有依据的定性分析', review_messages(req)[0]['content'])

    def test_verified_condition_does_not_duplicate_a_whole_manual_sentence(self):
        key = 'a'*24
        raw = 'With VCC = 5 V the maximum input current is 3 mA.'
        req = support_request('查资料给出输入电流上限。', '电流上限', {key:{'text':raw}}, [])
        req['source_info'] = {key:{'page':4}}
        refs = [{'id':1, 'line':1}]
        row = {'block':1, 'verdict':'conditional', 'answer':'VCC = 5 V 时输入电流最大为 3 mA。',
               'scope':{'kind':'max', 'conditions':refs}, 'quotes':refs}
        text = CheckedPreview(req)(json.dumps({'checks':[row]}))
        self.assertIn('VCC = 5 V', text)
        self.assertEqual(text.count('3 mA'), 1)
        self.assertNotIn('With VCC', text)
        row['answer'] = '输入电流最大为 3 mA。'
        self.assertIn('VCC = 5 V', CheckedPreview(req)(json.dumps({'checks':[row]})))

    def test_concept_can_stream_and_failure_never_dumps_a_manual(self):
        def concept(messages, config):
            self.assertFalse(config['_verify_before_display'])
            return {'content':'负反馈让输出偏差减小。'}
        self.assertIn('负反馈', run_query(self.kb, '负反馈电路的原理是什么？', chat=concept)['answer'])
        hit = self.kb.search('NE555', limit=1)[0]
        self.kb.config['max_model_calls'] = 3
        def missing(messages, config):
            if config.get('_claim_support'):
                return {'content':'invalid'}
            if messages[-1]['role']=='user':
                return call('read_evidence',chunk_id=hit['id'])
            return {'content':'未核验的草稿。 [' + hit['id'] + ']'}
        answer = run_query(self.kb, 'NE555 单稳态电路的原理是什么？', chat=missing)['answer']
        self.assertIn('不能确认', answer)
        self.assertNotIn(hit['text'], answer)
        self.assertNotIn('未核验的草稿', answer)

    def test_supplementary_search_keeps_each_manual_with_its_own_device(self):
        from eg_rag.integrations.datasheets import evidence_text
        def manual(part, key, maximum):
            spec = {'section':'Electrical Characteristics','parameter':'Ground current','unit':'µA',
                    'conditions':'','limits':{'max':maximum},'defaults':'','footnotes':[]}
            return {'id':key*24,'path':part+'.pdf','title':part,'page':4,'text':evidence_text(spec),'spec':spec}
        first, second = manual('ZX410','a','7'), manual('ZX420','b','9')
        searches = []
        def tool(_kb, name, args):
            self.assertEqual(name,'search_knowledge')
            searches.append(args.get('part'))
            return [first] if len(searches)==1 else [first,second]
        def client(messages, config):
            if config.get('_claim_support'):
                return {'content':'{"checks":[]}'}
            if messages[-1]['role']=='tool':
                return {'content':'['+first['id']+']'}
            return call('search_knowledge',query='地电流')
        with patch('eg_rag.agent.conversation_graph.execute_tool',side_effect=tool):
            result = run_query(self.kb,'只查本地知识库。ZX410 和 ZX420 各自的地电流最大值是多少？',chat=client)
        self.assertEqual(searches,[None,'ZX420'])
        self.assertIn('**ZX410',result['answer'])
        self.assertIn('**ZX420',result['answer'])
        self.assertIn(second['id'], result['answer'])
        self.assertNotIn('尚未核实', result['answer'])

    def test_exact_part_lookup_moves_directly_to_verification(self):
        stages = []
        def client(messages, config):
            if config.get('_claim_support'):
                stages.append('check')
                request = json.loads(messages[-1]['content'])
                part_id, lines = next(iter(request['sources'].items()))
                line = next(i for i,text in enumerate(lines, 1) if '脉宽' in text)
                return {'content': json.dumps({'checks':[{'block':1,'verdict':'conditional',
                                          'answer':'定时电阻与电容共同决定单稳态脉宽。',
                                          'quotes':[{'id':part_id,'line':line}]}]})}
            stages.append('search')
            self.assertEqual(len(stages), 1)
            return call('search_knowledge', part='NE555', query='单稳态脉宽')
        result = run_query(self.kb,'查资料，NE555 的单稳态脉宽取决于什么？',chat=client)
        self.assertEqual(stages, ['search','check'])
        self.assertIn('脉宽',result['answer'])

    def test_conditional_quote_retains_its_referent(self):
        key = '1'*24
        request = support_request('输出类型？', '['+key+']', {key:{'text':'甲推挽，乙开漏。后者可共享。'}}, [])
        reply = {'checks':[{'block':1,'verdict':'conditional','quotes':[{'id':key,'line':2}]}]}
        result = assess_claims(json.dumps(reply),request)
        self.assertIn('乙开漏。 后者可共享。',result['kept'][0]['text'])

    def test_manual_lookup_recovers_table_after_verifier_selects_plain_text(self):
        from eg_rag.integrations.datasheets import evidence_text

        old_id, raw_id, current_id = [char * 24 for char in 'abc']
        manual = {'path':'manual.pdf','title':'AX204 manual','page':6}
        old = {'section':'Electrical Characteristics','parameter':'Operating quiescent current',
               'unit':'μA','limits':{'typical':'32'},'conditions':'EN = High',
               'defaults':'VIN = 5 V, TJ = 25 °C','footnotes':[]}
        current = {**old,'parameter':'Shutdown current','conditions':'EN = Low','limits':{'typical':'0.8'}}
        hits = {
            old_id: {**manual,'id':old_id,'text':evidence_text(old),'spec':old},
            raw_id: {**manual,'id':raw_id,'text':'Shutdown current: see Electrical Characteristics.'},
            current_id: {**manual,'id':current_id,'text':evidence_text(current),'spec':current},
        }
        tool_names = []
        checks = []

        def tool(_knowledge, name, arguments):
            tool_names.append(name)
            if name == 'search_knowledge':
                return [hits[old_id if arguments['query'] == 'old' else raw_id]]
            if name == 'find_cloud_sources':
                return {'sources':[{'url':'https://example.org/manual.pdf'}]}
            if name == 'read_url':
                return {'evidence':[hits[raw_id], hits[current_id]]}
            self.fail(f'Unexpected tool: {name}')

        def chat(messages, config):
            if config.get('_claim_support'):
                data = json.loads(messages[-1]['content'])
                checks.append(data)
                self.assertFalse(data.get('manual'), 'Recovered evidence should not require another verifier call')
                selected = raw_id if raw_id in data['sources'] else old_id
                rows = [{'block':block['block'],'verdict':'table','source':selected}
                        for block in data['blocks']]
                return {'content':json.dumps({'checks':rows})}
            if messages[-1]['role'] == 'tool':
                return {'content':f'[{raw_id}]'}
            query = 'old' if 'AX204' in messages[-1]['content'] else 'new'
            return call('search_knowledge', query=query)

        with (
            patch('eg_rag.agent.conversation_graph.execute_tool', side_effect=tool),
            patch.object(self.kb, 'read', side_effect=hits.__getitem__),
        ):
            first = run_query(self.kb,'查 AX204 手册，工作静态电流是多少？',chat=chat,session_id='mode-transition')
            self.assertIn('32 μA', first['answer'])
            answer = run_query(
                self.kb,'沿用刚才的器件，VIN=5 V，TJ=25 °C，EN 拉低。能继续按静态电流作为关断典型值吗？请查关断电流典型值。',
                chat=chat,session_id='mode-transition'
            )['answer']
        self.assertEqual(len(checks), 2)
        self.assertIn('read_url', tool_names)
        self.assertIn('不能直接沿用', answer)
        self.assertIn(f'[{current_id}]', answer)
        self.assertIn('0.8 μA', answer)
        self.assertNotIn('尚未核实', answer)

    def test_one_supported_subquestion_keeps_the_other_open(self):
        from eg_rag.agent.claim_support import evidence_questions
        key = 'd'*24
        questions = evidence_questions('查资料。输入能到正轨吗？输出是否也能到正轨？')
        self.assertEqual(len(questions), 2)
        request = {'question':'输入输出？','questions':questions,'sources':{key:'输入范围包括正轨。'},
                   'blocks':[{'block':i,'text':q,'ids':[key]} for i,q in enumerate(questions,1)]}
        rows = [{'block':1,'verdict':'conditional','answer':'输入可以达到正轨。',
                 'quotes':[{'id':key,'line':1}]}]
        result = assess_claims(json.dumps({'checks':rows}), request)
        self.assertIn('输入可以达到正轨', result['kept'][0]['text'])
        self.assertEqual(result['gaps'][0]['target'],questions[1])

    def test_user_supplied_change_is_not_a_request_to_select_a_value(self):
        self.assertFalse(asks_for_candidate('如果换成更大的电容，只知道标称翻倍，能据此确认吗？'))
        self.assertTrue(asks_for_candidate('请给我建议一个电容取值。'))
        self.assertTrue(asks_for_candidate('能否推荐一个合适的电阻？'))
        self.assertFalse(offers_candidate('不能；增益改为 10 时，可用闭环带宽不能取 1 MHz。',
                                         '沿用原器件，把增益改为 10。能直接取原带宽吗？'))
        self.assertTrue(offers_candidate('建议改为 8.2 kΩ。','如果改为 10 kΩ呢？'))
        self.assertFalse(offers_candidate('1 MHz 单位增益带宽不能直接作为可用闭环带宽。'))

    def test_wrong_direction_and_extra_value_removed_after_recalculation(self):
        base = dict(pullup_ohm=2700, tolerance_pct=1, bus_pf=130, rise_limit_ns=300,
                    vpull_v=3.3, vol_max_v=.4, iol_ma=3)
        query = '查资料。原 I2C 上拉 2.7 kΩ，公差 1%，总线 130 pF。推荐新阻值并核算 300 ns 上升时间。'
        hit = self.kb.search('I2C 上拉与时序', limit=1)[0]
        def client(messages, config):
            self.assertTrue(config['_verify_before_display'])
            last = messages[-1]
            if last['role'] == 'user':
                return call('read_evidence', chunk_id=hit['id'])
            result = json.loads(last['content'])
            if 'candidate' in result:
                return {'content': '建议至少 2.67 kΩ，还可用 4.7 kΩ。'}
            return call('review_circuit_claim', claim='核查上拉', source_id=hit['id'], quote=hit['text'][:45],
                        source_kind='principle', assumptions='单上拉，3.3 V，VOL 0.4 V，IOL 3 mA',
                        calculation='i2c_pullup', inputs=base, candidate_inputs={'pullup_ohm': 2600})
        answer = run_query(self.kb, query, chat=client)['answer']
        self.assertIn('pullup_ohm = 2600 Ω', answer)
        self.assertIn('pullup_ohm <= 2696.', answer)
        self.assertNotIn('4.7 kΩ', answer)
        for value, signs in [(680, [False, True]), (4700, [True, False])]:
            receipt = candidate_receipt('i2c_pullup', base, {'pullup_ohm': value}, query, calculate)
            self.assertEqual([item['passed'] for item in receipt['limits']], signs)

    def test_candidate_respects_fixed_component_and_explicit_output_limit(self):
        base = {'r_ohm': 3300, 'c_nf': 10}
        query = '保持电容，截止频率不超过2 kHz'
        with self.assertRaisesRegex(ValueError, '保持'):
            candidate_receipt('rc_lowpass', base, {'c_nf': 22}, query, calculate)
        with self.assertRaisesRegex(ValueError, '保持'):
            candidate_receipt('rc_lowpass', base, {'r_ohm': 8200, 'c_nf': 22}, '只调电阻', calculate)
        for r, passed in [(4700, False), (8200, True)]:
            receipt = candidate_receipt('rc_lowpass', base, {'r_ohm': r}, query, calculate)
            self.assertEqual(receipt['limits'], [dict(field='cutoff_hz', relation='<=', bound=2000,
                                                      unit='Hz', passed=passed)])

    def test_unverified_suggestion_with_heading_cannot_be_delivered(self):
        draft = '建议\n- 电阻取 4.7 kΩ。'
        answer = run_query(self.kb, 'I2C 上拉电阻有什么注意事项？',
                           chat=lambda *_: {'content': draft})['answer']
        self.assertNotIn('4.7', answer)
        self.assertIn('尚未核实', answer)

    def test_manufacturer_rating_and_new_design_value_are_distinct(self):
        self.assertFalse(asks_for_candidate('电容容差未知，请查推荐工作电源电压范围。'))
        self.assertFalse(offers_candidate('推荐工作电源电压范围为 4.5 V 至 16 V。'))
        self.assertFalse(offers_candidate('跨 -40 °C ≤ TJ ≤ 125 °C 时，输出最小 3.135 V，最大 3.465 V。'))
        self.assertTrue(offers_candidate('负载温度为 25 °C，C ≤ 100 nF。'))
        self.assertTrue(offers_candidate('推荐工作范围内，建议把定时电阻换成 4.7 kΩ。'))
        self.assertTrue(offers_candidate('推荐供电 5 V。'))

    def test_old_valid_id_requires_fresh_read_even_in_same_session(self):
        hit = self.kb.search('SN74LVC1G17', limit=1)[0]
        draft = '施密特输入具有迟滞。 [' + hit['id'] + ']'
        def read(messages, config):
            if config.get('_claim_support'):
                return {'content': json.dumps({'checks':[{'block':1, 'verdict':'supported', 'span':'施密特输入具有迟滞。',
                        'quotes':[{'id':hit['id'], 'quote':'迟滞有助于抑制阈值附近的抖动'}]}]})}
            if messages[-1]['role'] != 'tool':
                return call('read_evidence', chunk_id=hit['id'])
            return {'content': draft}
        args = {'session_id':'cross-turn'}
        self.assertEqual(run_query(self.kb, '请查资料，施密特输入是什么？', chat=read, **args)['answer'], draft)
        q = '再查一下资料并给出来源。'
        self.assertNotIn(hit['id'], run_query(self.kb, q, chat=lambda *_: {'content':draft}, **args)['answer'])
        self.assertEqual(run_query(self.kb, q, chat=read, **args)['answer'], draft)
        for invalid in ['[' + hit['id'][:8] + ']', '[证据ID:12345]', '[fake123]', '[原文](missing.pdf)']:
            self.assertTrue(citation_gap(draft + invalid, {hit['id']:hit}), invalid)

    def test_partial_support_and_circuit_gap_share_one_draft(self):
        hit = self.kb.search('SN74LVC1G17', limit=1)[0]
        citation = ' [' + hit['id'] + ']'
        bad = 'SN74LVC1G17 会把慢边沿整形成一次干净的翻转，按键不会重复计数。' + citation
        def client(messages, config):
            if config.get('_claim_support'):
                request = json.loads(messages[-1]['content'])
                self.assertEqual(set(request['sources']), {hit['id']})
                self.assertTrue(config['_verify_before_display'])
                if request['blocks'][0]['text'] == bad:
                    checks = [{'block':1,'verdict':'conditional','answer':'迟滞有助于抑制阈值附近的抖动，仍不能保证按键只触发一次。',
                               'quotes':[{'id':hit['id'],'quote':'迟滞有助于抑制阈值附近的抖动'}]},
                              {'block':1,'verdict':'gap','need':'circuit','target':'是否只触发一次','missing':'按键事件间隔'}]
                else:
                    self.fail('无需为单条无依据推论重写整份回答')
                return {'content':json.dumps({'checks':checks})}
            if messages[-1]['role'] == 'user':
                return call('read_evidence', chunk_id=hit['id'])
            return {'content':bad}
        run = run_query(self.kb, '查资料，SN74LVC1G17 怎么处理机械按键？', chat=client)
        self.assertIn('迟滞有助于抑制阈值附近的抖动',run['answer'])
        self.assertIn('请补充：按键事件间隔',run['answer'])
        events = json.loads(Path(run['trace_path']).read_text(encoding='utf8'))['events']
        self.assertEqual(len([e for e in events if e['kind']=='claim_support']),1)
        self.assertEqual(len(run['usage']),3)
        self.assertNotIn('按键不会重复计数', run['answer'])

    def test_defective_receipt_can_only_remove_the_affected_claim(self):
        a, b = 'a'*24, 'b'*24
        request = support_request('条件？', f'第一项 [{a}]\n\n第二项 [{b}]',
                                  {a:{'text':'原文一'}, b:{'text':'原文二'}}, [])
        def row(n, key, quote):
            return {'block':n,'verdict':'supported','span':('第一项' if n==1 else '第二项'),'quotes':[{'id':key, 'quote':quote}]}
        first = row(1,a,'原文一')
        quoted = assess_claims(json.dumps({'checks':[first]}), request, quote_only=True)
        self.assertEqual(quoted['kept'][0]['text'], '原文一 ['+a+']')
        numbered = {'block':2,'verdict':'supported','span':'第二项','quotes':[{'id':b,'line':1}]}
        self.assertEqual(check_verdict(json.dumps({'checks':[first, numbered]}), request), [])
        for ordinal in (2, '2'):
            numbered['quotes'][0]['id'] = ordinal
            self.assertEqual(check_verdict(json.dumps({'checks':[first, numbered]}), request), [])
        numbered['quotes'][0]['line'] = 2
        for rows in ([first,row(2,a,'原文一')], [first,row(2,b,'不存在')]):
            partial = assess_claims(json.dumps({'checks':rows}),request)
            self.assertEqual(len(partial['kept']),1)
            self.assertEqual(len(partial['rejected']),1)
            with self.assertRaises(ValueError):
                check_verdict(json.dumps({'checks':rows}),request)
        with self.assertRaises(ValueError):
            check_verdict(json.dumps({'checks':[first, numbered]}), request)

    def test_spec_lookup_preserves_accepted_claim_and_actual_circuit_question(self):
        hit = self.kb.search('NE555',limit=1)[0]
        claim = '单稳态主要由定时电阻和电容决定脉宽'
        raw = {'id':'e'*24,'text':'Fixture: operating voltage at 25 °C is 5 V.','title':'NE555 manual'}
        def chat(messages, config):
            if not config.get('_claim_support'):
                if messages[-1]['role']=='user':
                    return call('read_evidence',chunk_id=hit['id'])
                return {'content':claim+'，所以不会有误差。 [bad-ref]'}
            data = json.loads(messages[-1]['content'])
            if data.get('manual'):
                rows = [{'block':1,'verdict':'conditional','answer':'在 25 °C 下工作电压为 5 V。',
                         'quotes':[{'id':raw['id'],'line':1}]}]
            else:
                rows = [
                    {'block':1,'verdict':'supported','span':claim,'quotes':[{'id':hit['id'],'quote':claim}]},
                    {'block':1,'verdict':'gap','target':'推荐供电','missing':'供电范围','need':'evidence','part':'TI NE555 datasheet electrical characteristics',
                     'query':'datasheet operating voltage'},
                    {'block':1,'verdict':'gap','target':'实板误差','missing':['电阻容差','电容容差'],'need':'circuit'}]
            return {'content':json.dumps({'checks':rows})}
        for outcome in ('success','failure','offline'):
            question = '请查 NE555 资料，说明脉宽、推荐供电范围和本板误差。'
            if outcome=='offline':
                question += '只用本地笔记。'
            with self.subTest(outcome=outcome), patch.object(self.kb,'read_url') as fetch:
                fetch.return_value = {'evidence':[raw]}
                if outcome=='failure':
                    fetch.side_effect = ValueError('模拟原文不可用')
                run = run_query(self.kb, question, chat=chat)
                self.assertIn(claim,run['answer'])
                self.assertIn('请补充：电阻容差、电容容差',run['answer'])
                self.assertNotIn('不会有误差',run['answer'])
                self.assertNotIn('bad-ref',run['answer'])
                if outcome=='offline':
                    fetch.assert_not_called()
                else:
                    fetch.assert_called_once()
                self.assertIn(raw['id'] if outcome=='success' else '尚未核实',run['answer'])

    def test_lm393_limit_requires_its_temperature_row(self):
        key = 'a'*24
        original = ('Classic LM393, VCC = 5 V.\n'
                    'Input common-mode upper limit at 25 °C: VCC − 1.5 V.\n'
                    'Input common-mode upper limit over operating temperature: VCC − 2 V.')
        question = 'LM393 的输入共模上限是多少？'
        request = support_request(question, f'输入共模上限为 VCC − 2 V [{key}]',
                                  {key:{'text':original}}, [])
        request['source_info'] = {key:{'page':6}}
        numeric = {'block':1, 'verdict':'supported', 'span':'输入共模上限为 VCC − 2 V',
                   'quotes':[{'id':key,'line':3}]}
        bare = assess_claims(json.dumps({'checks':[numeric]}), request)
        self.assertFalse(bare['kept'])
        self.assertEqual(bare['gaps'][0]['need'], 'spec')
        numeric['scope'] = {'kind':'max', 'conditions':[{'id':key,'line':1}, {'id':key,'line':3}]}
        checked = assess_claims(json.dumps({'checks':[numeric]}), request)
        self.assertIn('over operating temperature', checked['kept'][0]['text'])
        self.assertIn('VCC = 5 V', checked['kept'][0]['text'])
        self.assertNotIn('1.5 V', checked['kept'][0]['text'])

    def test_tlv755p_does_not_ask_for_resolved_minimum_or_given_voltage(self):
        key = 'a'*24
        question = 'TLV755P 输出 3.3 V，选的电容能保证稳定吗？'
        request = support_request(question, f'最低有效电容为 0.47 µF [{key}]',
                                  {key:{'text':'最低有效电容为 0.47 µF'}}, [])
        rows = [
            {'block':1, 'verdict':'supported', 'span':'最低有效电容为 0.47 µF',
             'quotes':[{'id':key,'line':1}], 'resolves':['manual_min_capacitance'],
             'supplied':[{'key':'board_output_voltage','quote':'输出 3.3 V'},
                         {'key':'board_cap_bias_curve','quote':'实测偏压曲线已知'}]},
            *[{'block':1,'verdict':'gap','need':'circuit','target':'电容稳定性','key':name,'missing':label}
              for name,label in [('manual_min_capacitance','手册最低值'),('board_output_voltage','实板输出电压'),
                                 ('board_cap_bias_curve','实装电容的偏压降额曲线')]],
        ]
        checked = assess_claims(json.dumps({'checks':rows}), request)
        answer = deliver_claims(checked['kept'], checked['gaps'], checked['rejected'])
        self.assertIn('0.47 µF', answer)
        self.assertIn('请补充：实装电容的偏压降额曲线', answer)
        self.assertNotIn('手册最低值', answer)
        self.assertNotIn('实板输出电压', answer)

    def test_manual_followup_rechecks_previously_cited_source_before_replying(self):
        key = 'a'*24
        raw = {'id':key, 'title':'NE555', 'path':'manual.pdf', 'page':5,
               'text':'传播时间取决于供电与负载。'}
        receipt_questions = []

        def chat(messages, config):
            if config.get('_claim_support'):
                request = json.loads(messages[-1]['content'])
                receipt_questions.append(request['question'])
                return {'content':json.dumps({'checks':[{'block':1, 'verdict':'conditional',
                        'answer':'不能忽略负载，传播时间取决于供电与负载。',
                        'quotes':[{'id':key,'line':1}]}]})}
            if messages[-1]['role']=='user' and 'NE555' in messages[-1]['content']:
                return call('read_evidence',chunk_id=key)
            return {'content':f'传播时间取决于供电与负载。 [{key}]'}

        with patch.object(self.kb,'read',return_value=raw) as read:
            run_query(self.kb, '查 NE555 手册，传播时间由什么决定？', session_id='scope', chat=chat)
            run = run_query(self.kb, '沿用刚才的器件，负载的影响能否忽略？', session_id='scope', chat=chat)
        self.assertEqual(read.call_count, 2)
        self.assertEqual(len(receipt_questions), 2)
        self.assertIn('传播时间取决于供电与负载', run['answer'])

    def test_truncated_review_retries_same_draft_within_turn_budget(self):
        hit = self.kb.search('SN74LVC1G17', limit=1)[0]
        draft = '迟滞有助于抑制阈值附近的抖动。 [' + hit['id'] + ']'
        judgments = []
        def client(messages, config):
            if config.get('_claim_support'):
                judgments.append(messages)
                if len(judgments) == 1:
                    return {'content':'', '_metrics':{'finish_reason':'length'}}
                return {'content':json.dumps({'checks':[{'block':1, 'verdict':'supported','span':'迟滞有助于抑制阈值附近的抖动。',
                        'quotes':[{'id':hit['id'],'quote':'迟滞有助于抑制阈值附近的抖动'}]}]})}
            if messages[-1]['role'] == 'user':
                return call('read_evidence', chunk_id=hit['id'])
            return {'content':draft}
        self.kb.config['max_model_calls'] = 4
        run = run_query(self.kb, '查资料，SN74LVC1G17 的迟滞有何作用？', chat=client)
        self.assertEqual(run['answer'], draft)
        self.assertEqual(len(run['usage']), 4)
        self.assertEqual(judgments[0][1], judgments[1][1])
        self.assertNotEqual(judgments[0][0], judgments[1][0])
