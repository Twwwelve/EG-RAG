"""Online quality scores and human truth labels remain separate."""
import io
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from eg_rag.monitoring.review import OnlineReviewer, review_answer
from eg_rag.monitoring.runs import Monitor
from eg_rag.integrations.llm import api_chat


class QualityFlow(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.monitor=Monitor(Path(self.temp.name)/'monitor.db')
        self.run={'run_id':'a'*32,'status':'completed','question':'器件电压？','events':[
            {'kind':'started','time':'2026-11-25T00:00:00+00:00'},
            {'kind':'completed','time':'2026-11-25T00:00:01+00:00','answer':'电压为3.3V。',
             'evidence':[{'id':'b'*24,'text':'额定电压3.3V'}]}]}
        self.monitor.record_run(self.run)

    def response(self,quote='额定电压3.3V'):
        return {'content':json.dumps({'relevance':1,'reason':'回答了电压问题','claims':[
            {'text':'电压为3.3V','verdict':'supported','evidence_id':'b'*24,'quote':quote,'reason':'参数一致'}]}),
                '_metrics':{'usage':{'total_tokens':42},'model':'fake'}}

    def test_missing_labels_are_unknown_and_human_survives_live_updates(self):
        self.assertIsNone(self.monitor.dashboard()['summary']['human_accuracy'])
        self.monitor.feedback('a'*32,'partial','范围未说明')
        self.monitor.record_run(self.run)
        self.assertEqual(self.monitor.run('a'*32)['human_review']['note'],'范围未说明')
        s=self.monitor.dashboard()['summary']; self.assertEqual(s['human_accuracy'],0)
        self.assertEqual(s['human_review_coverage'],1)
        self.monitor.feedback('a'*32,'unreviewed')
        self.assertIsNone(self.monitor.dashboard()['summary']['human_accuracy'])
        with self.assertRaises(ValueError):self.monitor.feedback('missing','correct')

    def test_fabricated_support_and_no_evidence_do_not_pass(self):
        run=self.monitor.run('a'*32)
        score=review_answer(run,{},chat=lambda *a,**k:self.response('不存在的原文'))
        self.assertEqual(score['faithfulness'],0)
        self.assertEqual(score['claims'][0]['verdict'],'uncertain')
        run['evidence']=[]
        self.assertIsNone(review_answer(run,{},chat=lambda *a,**k:self.response())['faithfulness'])
        run['evidence']=[{'id':'b'*24,'text':'额定电压\n 3.3V'}]
        self.assertEqual(review_answer(run,{},chat=lambda *a,**k:self.response('额定电压 3.3V'))['faithfulness'],1)

    def test_bad_judge_output_preserves_usage_and_reruns_accumulate(self):
        run=self.monitor.run('a'*32)
        failed=review_answer(run,{},chat=lambda *a,**k:{'content':'bad','_metrics':{'usage':{'total_tokens':9}}})
        self.assertEqual(failed['status'],'failed')
        self.monitor.automatic('a'*32,failed)
        self.monitor.automatic('a'*32,review_answer(run,{},chat=lambda *a,**k:self.response()))
        s=self.monitor.dashboard()['summary']
        self.assertEqual(s['review_tokens'],51); self.assertEqual(s['automatic_reviewed'],1)
        self.assertIsNone(s['human_accuracy'])

    def test_background_review_and_sampling(self):
        reviewer=OnlineReviewer(self.monitor); self.addCleanup(reviewer.close)
        self.assertEqual(reviewer.submit('a'*32,{'online_review_sample_rate':0})['status'],'not_sampled')
        result=review_answer(self.monitor.run('a'*32),{},chat=lambda *a,**k:self.response())
        with patch('eg_rag.monitoring.review.review_answer',return_value=result):
            reviewer.submit('a'*32,{'online_review_enabled':True,'online_review_sample_rate':1})
            for _ in range(100):
                if self.monitor.run('a'*32)['automatic_review']['status']=='completed':break
                time.sleep(.01)
        self.assertEqual(self.monitor.run('a'*32)['automatic_review']['status'],'completed')

    def test_risk_bypasses_sampling_and_review_usage_is_separate(self):
        self.run['events'][-1]['answer'] = '结论 [' + 'c'*24 + ']'
        self.monitor.record_run(self.run)
        reviewer = OnlineReviewer(self.monitor)
        self.addCleanup(reviewer.close)
        reply = review_answer(self.monitor.run('a'*32), {}, chat=lambda *a,**k:self.response())
        with patch('eg_rag.monitoring.review.review_answer', return_value=reply):
            self.assertEqual(reviewer.submit('a'*32, {'online_review_enabled':True,
                                                       'online_review_sample_rate':0})['status'], 'queued')
            for _ in range(100):
                stages = self.monitor.run('a'*32)['stage_usage']
                if 'background_review' in stages:
                    break
                time.sleep(.01)
        self.assertEqual(stages['background_review']['total_tokens'], 42)

    def test_judge_transport_has_no_tools(self):
        response={'choices':[{'message':{'role':'assistant','content':'{}'}}]}
        with patch('eg_rag.integrations.llm.urllib.request.urlopen',return_value=io.BytesIO(json.dumps(response).encode())) as send:
            api_chat([],{'api_base':'https://example.org','api_key':'fake','model':'fake'},allow_tools=False)
        self.assertNotIn('tools',json.loads(send.call_args.args[0].data))

if __name__=='__main__':unittest.main()
