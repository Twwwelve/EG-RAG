"""Synthetic parts deliberately use unrelated labels, pin order and voltage units."""
import copy
import unittest
from unittest.mock import Mock
from types import SimpleNamespace

from eg_rag.tools.pin_tables import pin_proof
from eg_rag.tools.circuit_review import calculate
from eg_rag.agent.engineering_facts import verified_answer


class EngineeringFacts(unittest.TestCase):
    def setUp(self):
        self.card = SimpleNamespace(part='DEMO8XYZR',source='https://example.org/a.pdf',aliases=('DEMO8',),
                                    pins=[('gnd','GND','down'),('vdd','V+','up'),('out','OUT','right')])
        self.hit = dict(title='DEMO8',url=self.card.source,id='a'*24,page=7,document_hash='a1',
                        text='Table 3 Pin Functions\nNAME ABC XYZ\nGND 2 1\nVDD 1 2\nOUT 3 3')

    def test_specific_column_not_first(self):
        proof = pin_proof(self.card,[self.hit])
        self.assertEqual(proof['column'],'XYZ')
        self.assertEqual(proof['functions'],{'1':'GND','2':'VDD','3':'OUT'})
        self.assertEqual(proof['source_id'],self.hit['id'])

    def test_wrong_variant_stale_document_or_incomplete_table(self):
        for h in [dict(self.hit,url='https://example.org/b.pdf'),dict(self.hit,document_hash=None),
                  dict(self.hit,text=self.hit['text'].replace('XYZ','ZZZ')),
                  dict(self.hit,text=self.hit['text'].split('OUT')[0])]:
            self.assertEqual(pin_proof(self.card,[h])['status'],'unresolved')

    def test_conflict_blocks_generation(self):
        bad = dict(self.hit,text=self.hit['text'].replace('GND 2 1\nVDD 1 2','GND 1 2\nVDD 2 1'))
        with self.assertRaisesRegex(ValueError,'冲突'):
            pin_proof(self.card,[self.hit,bad])

    def test_numbered_table_and_multi_model_columns(self):
        for t in ('XYZ Package\nPin Functions\nNO. NAME\n1 VSS\n2 VCC\n3 VOUT',
                  'Pin Function Table\nDEMO8 DEMO8XYZR\n2 1 VSS\n1 2 VDD\n3 3 VOUT'):
            self.assertEqual(pin_proof(self.card,[dict(self.hit,text=t)])['status'],'matched')

    def calculation_state(self):
        calc=calculate('rc_lowpass',{'r_ohm':1000,'c_nf':100})
        review=dict(source_id=self.hit['id'],quote='Pin Functions',document_hash='a1',calculation=calc)
        return dict(reviews=[review],question='计算截止频率',evidence={self.hit['id']:self.hit})

    def test_result_units_inputs_signed_value_and_hash_do_not_cross_bind(self):
        for field,key,bad in [('inputs','r_ohm',1),('result','cutoff_hz',-1591.55),
                              ('result_units','cutoff_hz','kHz'),('result','time_constant_s',0)]:
            state=self.calculation_state()
            state['reviews'][0]['calculation'][field][key]=bad
            emit=Mock()
            answer=verified_answer(state,'可以投产',emit)
            self.assertIn('核验未通过',answer)
            self.assertFalse(emit.call_args.kwargs['passed'])
        state=self.calculation_state()
        state['reviews'][0]['document_hash']='old'
        self.assertIn('不一致',verified_answer(state,'可以投产',Mock()))

    def test_correct_source_does_not_license_wrong_conclusion(self):
        state=self.calculation_state()
        draft='截止频率为 -1.59 MHz。['+self.hit['id']+']'
        emit=Mock()
        answer=verified_answer(state,draft,emit)
        self.assertIn('1.59 kHz',answer)
        self.assertNotIn('MHz',answer)
        self.assertTrue(emit.call_args.kwargs['draft_replaced'])

    def test_simulation_cannot_exchange_target_and_measurement(self):
        report=dict(passed=True,family='signal_chain',model='理想模型',
                    requirements={'cutoff_hz':2000},measured={'gain':2,'cutoff_hz':1990,
                    'output_min_v':.1,'output_max_v':2},target_error_percent={'cutoff_hz':-.5})
        report['expected']=copy.deepcopy(report['measured'])
        state={'simulation':report}
        answer=verified_answer(state,'截止频率偏差 +0.005%',Mock())
        self.assertIn('-0.500%',answer)
        self.assertNotIn('+0.005%',answer)
        report['target_error_percent']['cutoff_hz']=.005
        self.assertIn('不一致',verified_answer(state,'正确',Mock()))

    def test_unrelated_chat_unchanged(self):
        self.assertEqual(verified_answer({},'解释 Python 3.12',Mock()),'解释 Python 3.12')
