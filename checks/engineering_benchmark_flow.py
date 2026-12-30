"""Offline integrity and scoring checks. No model imports or project configuration."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import sqlite3

from scripts import engineering_benchmark as bench
from scripts.engineering_score import assess, receipts, summary


class EngineeringBenchmarkFlow(unittest.TestCase):
    def test_freeze_and_split(self):
        groups, rules, _ = bench.suite()
        self.assertEqual(len(groups), 14)
        self.assertEqual(len(rules), 24)
        self.assertEqual(sum(len(g['turns'])-1 for g in groups), 10)
        self.assertEqual(sum(r['retrieval'] for r in rules.values()), 5)
        self.assertTrue(all(set(g)=={'id','name','category','turns'} for g in groups))

    def test_normalized_leak_and_duplicate(self):
        group = {'id':'S01','turns':['ＲＣ 低通？']}
        rule = {'S01-1':dict(points=['a'],retrieval=False,basis='b')}
        with self.assertRaises(ValueError):
            bench.validate([group],rule,{bench.normalize('RC 低通。')})
        with self.assertRaises(ValueError):
            bench.validate([group,group],rule,set())
        with self.assertRaises(ValueError):
            bench.validate([group],{},set())

    def test_prefix_integrity_and_first_visible(self):
        self.assertEqual(bench.stream_metrics([], 'x', 3),
                         dict(first=3, updates=0, stable=True))
        self.assertEqual(bench.stream_metrics([[1,'a'],[2,'ab']], 'abc', 3),
                         dict(first=1, updates=2, stable=True))
        self.assertFalse(bench.stream_metrics([[1,'a'],[2,'']], 'abc', 3)['stable'])
        self.assertFalse(bench.stream_metrics([[1,'ab']], 'ax', 3)['stable'])

    def test_coverage_and_overreach_can_overlap(self):
        rule = {'points':['a','b'],'retrieval':True}
        rating = dict(points='+?', over=True, extra_error=False, note='synthetic')
        row = dict(id='S01-1',status='completed',local=1,sources=[],missing_refs=0)
        outcome = assess(row,rule,rating)
        self.assertTrue(outcome['omitted'] and outcome['over'])
        self.assertFalse(outcome['correct'])
        rating.update(points='++',over=False)
        self.assertFalse(assess(row,rule,rating)['correct'])
        row['sources']=['doc']
        self.assertTrue(assess(row,rule,rating)['correct'])
        rating.update(points='-+')
        self.assertFalse(assess(row,rule,rating)['omitted'])
        rating.update(points='..')
        with self.assertRaises(ValueError):
            assess(row,rule,rating)

    def test_failures_stay_in_denominator(self):
        outcome = assess(dict(id='S01-1',status='blocked'),dict(points=['a'],retrieval=False),
                         dict(points='?',over=False,extra_error=False,note='blocked'))
        stats = summary([outcome])
        self.assertEqual((stats['n'],stats['completed'],stats['omitted'],stats['correct']), (1,0,1,0))
        self.assertEqual(stats['first'],{})

    def test_reconcile_receipts_and_truncation(self):
        row = dict(id='S01-1',run_id='dummy',status='completed',tokens=12,calls=1,answer='abc')
        event = dict(kind='model_response',metrics=dict(model=bench.MODEL,stage='generation',
                     usage=dict(total_tokens=12),finish_reason='length'))
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder/'runtime/runs').mkdir(parents=True)
            bench.save(folder/'runtime/runs/dummy.json',dict(events=[event,dict(kind='end',answer='abc')]))
            audit = receipts(folder,[row])
            self.assertEqual(audit['truncated'],[['S01-1','generation']])
            self.assertEqual(audit['stage_tokens'],{'generation':12})
            with self.assertRaisesRegex(ValueError,'receipt mismatch'):
                receipts(folder,[dict(row,tokens=11)])

    def test_monitor_intersection_is_rejected(self):
        with TemporaryDirectory() as tmp, patch.object(bench,'ROOT',Path(tmp)):
            run = Path(tmp)/'isolated'
            for folder in [Path(tmp),run]:
                (folder/'runtime').mkdir(parents=True)
                db = sqlite3.connect(folder/'runtime/observability.sqlite3')
                try:
                    db.execute('create table runs(id text)')
                    db.execute("insert into runs values ('sample')")
                    db.commit()
                finally:
                    db.close()
            with self.assertRaisesRegex(ValueError,'overlap'):
                bench.isolation(run,[{'run_id':'sample'}])
