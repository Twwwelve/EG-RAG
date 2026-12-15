"""Isolated evidence checks, including the final graph response."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from eg_rag.agent import run_query
from eg_rag.agent.claim_support import deliver_claims
from eg_rag.agent.application_checks import capacitance, signals, swing, topic_for
from eg_rag.tools.application_evidence import cached_passages, verify_limit_direction
from eg_rag.tools.knowledge import Knowledge


def hit(key, text, page=4, **fields):
    return dict(id=key*24,path='ZX530.pdf',title='ZX530',page=page,text=text,**fields)


class ApplicationConstraints(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        (root/'notes').mkdir()
        config = root/'fixture.json'
        config.write_text(json.dumps({'vault':'notes','database':'kb.db'}))
        self.kb = Knowledge(config)
        self.kb.index()

    def test_cached_symbolic_limits_use_adjacent_fragments_and_document_revision(self):
        header = 'Recommended Operating Conditions\nVDD Supply voltage 1.5 5.5 V\nSignal path input/output voltage'
        db = self.kb.connect()
        try:
            with db:
                db.execute('INSERT INTO documents VALUES (?,?)',('ZX530.pdf','v1'))
                for i,(page,text) in enumerate([(3,header),(4,'0 VDD V'),(5,header),(5,'0 VDD V')]):
                    db.execute('INSERT INTO chunks VALUES (?,?,?,?,?,?,?)',
                               (str(i+1)*24,'ZX530.pdf','ZX530','',page,i,text))
        finally:
            db.close()
        self.assertFalse(cached_passages(self.kb,'ZX530.pdf','v2','signal'))
        rows = cached_passages(self.kb,'ZX530.pdf','v1','signal')
        q = '模拟信号范围 0 至 3.5 V，ZX530 供电 VDD=3.3 V 能覆盖吗？'
        self.assertIsNone(signals(q,{'ZX530':rows[:1]}))
        result = deliver_claims(**signals(q,{'ZX530':rows}))
        self.assertIn('不能覆盖',result)
        self.assertIn('3'*24,result)
        self.assertIn('4'*24,result)
        self.assertNotIn('1'*24,result)
        self.assertIsNone(signals(q.replace('3.3 V','8 V'),{'ZX530':rows}))
        self.assertIsNone(signals(q,{'ZX530':[hit('a',header.replace('Recommended Operating Conditions','Absolute Maximum Ratings')+' 0 VDD V')]}))

    def test_signal_branches_and_supply_conditions(self):
        a = hit('a','SINGLE SUPPLY\nVDD = 9 V, VSS = 0 V\nTable 1. Analog Signal Range 0 V to VDD V')
        b = hit('b','Recommended Operating Conditions\nVDD Supply voltage 1.5 5.5 V\nAnalog Signal Range GND to VDD V')
        q = '模拟开关 ZX530 在 VDD=9 V、VSS=0 V，YX620 在 VDD=3 V，能覆盖 0 至 6 V 吗？'
        result = deliver_claims(**signals(q,{'ZX530':[a],'YX620':[b]}))
        self.assertIn('可覆盖',result.splitlines()[0])
        self.assertIn('不能覆盖',result.splitlines()[-1])
        partial = signals(q.replace('9 V','6 V'),{'ZX530':[a],'YX620':[b]})
        self.assertEqual([g['part'] for g in partial['gaps']],['ZX530'])
        self.assertNotIn('a'*24,deliver_claims(**partial))
        self.assertIn('不能覆盖',deliver_claims(**partial))
        self.assertIsNone(topic_for(q+'另外核算功耗'))

    def test_prose_direction_is_not_inferred_from_quantity_alone(self):
        verify_limit_direction('Output voltage must be at most 3 V.','上限为 3000 mV','max')
        with self.assertRaises(ValueError):
            verify_limit_direction('Load current must be at least 25 mA.','最大值 0.025 A','max')
        with self.assertRaises(ValueError):
            verify_limit_direction('47 nF or greater','不超过 0.047 μF','min')

    def test_effective_capacitance_does_not_use_typicals_or_conditional_limits(self):
        question = '实测有效电容为 750 nF，是否满足输出电容稳定性要求？'
        text = 'The device requires an output capacitance of 0.82 uF or larger for stability.'
        self.assertIn('不满足',capacitance(question,'',[hit('a',text)]))
        self.assertIn('满足这项',capacitance(question.replace('750','950'),'', [hit('a',text)]))
        for prefix in ['If VIN = 5 V, ', 'Example: ', 'Only when enabled, ']:
            self.assertIsNone(capacitance(question,'',[hit('a',prefix+text)]))
        self.assertIsNone(capacitance(question,'',[hit('a',text),hit('b',text.replace('0.82','0.5'))]))
        self.assertIsNone(capacitance(question.replace('实测','典型'),'', [hit('a',text)]))

    def test_adc_headroom_does_not_reask_given_conditions(self):
        q = '沿用前述电路，仅凭共模范围能保证 ADC 线性吗？还缺什么？'
        prior = '分流电阻 50 mΩ，增益 20，参考电平 1.5 V'
        self.assertIsNone(swing(q,prior,[hit('a','Common-mode input range')]))
        answer = swing(q,prior,[hit('a','Verify the output swing for the sense resistor and gain.')])
        self.assertIn('不能',answer)
        missing = answer.split('请补充')[1]
        for field in ('分流电阻','增益档','参考电平'):
            self.assertNotIn(field,missing)
        self.assertIn('正负峰值电流',missing)

    def test_graph_uses_current_source_and_rechecks_on_followup(self):
        row = hit('a','COUT Output capacitor MIN 2.2 uF',spec={
            'section':'Recommended Operating Conditions','parameter':'Output capacitor',
            'limits':{'min':'2.2'},'unit':'uF','conditions':'','footnotes':[],'defaults':''})
        paragraph = hit('b','The device requires an output capacitance of 1.2 uF or larger for stability.',page=12)
        calls = []
        def client(messages,config):
            calls.append(1)
            self.assertEqual(messages[-1]['role'],'user')
            return {'tool_calls':[{'id':'manual','function':{'name':'read_url','arguments':'{}'}}]}
        with patch('eg_rag.agent.conversation_graph.execute_tool',side_effect=[
                {'evidence':[row,paragraph]}, {'evidence':[row]}]), patch.object(self.kb,'read',return_value=paragraph) as read:
            first = run_query(self.kb,'请查 ZX530 手册，标称输出电容 2.2 uF 能保证有效容量满足稳定性要求吗？',
                              session_id='fixture',chat=client)
            self.assertIn('不能保证',first['answer'])
            self.assertIn('1.2',first['answer'])
            second = run_query(self.kb,'沿用刚才的手册，实测有效电容为 830 nF，是否满足稳定性下限？',
                               session_id='fixture',chat=client)
            read.assert_any_call(paragraph['id'])
            self.assertIn('不满足',second['answer'])
            self.assertIn(paragraph['id'],second['answer'])
            self.assertEqual(len(calls),2)
