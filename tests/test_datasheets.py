import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from eg_rag.agent.claim_support import assess_claims, deliver_claims, evidence_questions, support_request
from eg_rag.tools.datasheet_values import supported_quantities
from eg_rag.tools.knowledge import Knowledge

try:
    import pymupdf
except ImportError:
    pymupdf = None


class DatasheetClaims(unittest.TestCase):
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
        result = assess_claims(json.dumps({'checks':[row]}), request)
        self.assertIn('无法据此保证功能正常', deliver_claims(**result))
        self.assertFalse(result['gaps'])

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
