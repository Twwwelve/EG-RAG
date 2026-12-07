"""Exercise proposal verification and turn-local citations at the chat boundary."""
import json
import tempfile
import unittest
from pathlib import Path

from eg_rag.agent import run_query
from eg_rag.answer_checks import candidate_receipt, citation_gap
from eg_rag.circuit_review import calculate
from eg_rag.knowledge import Knowledge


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

    def test_old_valid_id_requires_fresh_read_even_in_same_session(self):
        hit = self.kb.search('SN74LVC1G17', limit=1)[0]
        draft = '施密特输入具有迟滞。[' + hit['id'] + ']'
        def read(messages, config):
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
