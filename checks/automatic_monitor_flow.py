"""Automatic production monitoring gates, coverage and recovery."""
import json
import time
from unittest.mock import patch
import unittest
import quality_flow
from eg_rag.monitoring.alerts import assess,report
from eg_rag.monitoring.review import OnlineReviewer


class AutomaticMonitorFlow(unittest.TestCase):
    setUp = quality_flow.QualityFlow.setUp
    def test_code_anomalies_without_a_judge_are_not_quality_passes(self):
        run=self.monitor.run('a'*32)
        run.update(citations=1,valid_citations=0,latency_ms=31000)
        quality=assess(run)
        self.assertEqual(quality['state'],'unassessed')
        self.assertEqual({a['kind'] for a in quality['alerts']},{'citation','latency'})

    def test_no_evidence_and_conditions_conflict(self):
        run=self.monitor.run('a'*32)
        run['automatic_review']={'status':'completed','needs_evidence':True,'relevance':1,'faithfulness':None,'conditions':'unknown','claims':[]}
        self.assertEqual(assess(run)['state'],'warning')
        run['automatic_review'].update(faithfulness=1,conditions='conflict')
        self.assertEqual(assess(run)['state'],'fail')
        run['automatic_review'].update(needs_evidence=False,conditions='not_applicable')
        self.assertEqual(assess(run)['state'],'pass')

    def test_summary_excludes_missing_evaluations(self):
        a=self.monitor.run('a'*32);b=dict(a,run_id='b'*32)
        a['automatic_review']={'status':'completed','relevance':1,'claims':[]}
        summary,alerts,trends=report([a,b])
        self.assertEqual(summary['assessment_coverage'],.5)
        self.assertEqual(summary['auto_pass_rate'],1)
        self.assertEqual(trends[0]['assessed'],1)

    def test_dispatch_recovers_without_manual_input_and_stops_at_retry_limit(self):
        self.monitor.automatic('a'*32,{'status':'failed','attempt':2,'retry_after':0})
        reviewer=OnlineReviewer(self.monitor);self.addCleanup(reviewer.close)
        with patch('eg_rag.monitoring.review.review_answer',return_value={'status':'failed','usage':None}):
            reviewer.pump({'online_review_enabled':True})
            for _ in range(100):
                if self.monitor.run('a'*32)['automatic_review']['status']=='failed':break
                time.sleep(.01)
        auto=self.monitor.run('a'*32)['automatic_review'];self.assertEqual(auto['attempt'],3)
        reviewer.pump({'online_review_enabled':True})
        self.assertEqual(self.monitor.run('a'*32)['automatic_review'],auto)
