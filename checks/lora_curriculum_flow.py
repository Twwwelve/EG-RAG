"""Credential-free boundary, provenance, split and evaluation regression."""
import copy
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
import lora_curriculum as data
from eg_rag.circuit_review import calculate,compare_numeric,select_candidates
from train_lora_trajectories import stratified_subset


class CurriculumFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.splits={s:data.read_rows(data.DATA/f'{s}.jsonl') for s in ('train','dev','eval')}

    def test_frozen_source_groups_and_contracts(self):
        data.validate_frozen();data.validate_splits(self.splits,data.sources())
        self.assertEqual({k:len(v) for k,v in self.splits.items()},dict(train=1080,dev=120,eval=120))

    def test_boundaries_and_missing_priority(self):
        quote='候选JSON：'+json.dumps([dict(part='X',limits=dict(supply_v=[2.7,16],channels=[2,2]))])
        for v,action in [(2.69,'reject'),(2.7,'candidate'),(16,'candidate'),(16.01,'reject')]:
            self.assertEqual(select_candidates(quote,dict(supply_v=v,channels=2))['action'],action)
        self.assertEqual(select_candidates(quote,dict(supply_v=16.01,channels=None))['action'],'reject')
        self.assertEqual(select_candidates(quote,dict(supply_v=3.3,channels=None))['action'],'need_info')
        for req in [dict(supply_v=True,channels=2),dict(supply_v=3.3),dict(supply_v=float('nan'),channels=2)]:
            with self.assertRaises(ValueError):select_candidates(quote,req)

    def test_numeric_verdict_is_separate_from_correct_calculation(self):
        calc=calculate('noninverting_gain',dict(rf_ohm=1000,rg_ohm=1000))
        for value,action in [(2,'accept'),(2.01,'accept'),(2.02,'accept'),(2.0200001,'reject'),(2.03,'reject')]:
            self.assertEqual(compare_numeric(calc,dict(field='gain_v_per_v',reference=value,unit='V/V',tolerance_pct=1))['action'],action)
        for claim in [dict(field='gain_v_per_v',reference=2,unit='V',tolerance_pct=1),
                      dict(field='within_limits',reference=1,unit='V/V',tolerance_pct=1),
                      dict(field='gain_v_per_v',reference=True,unit='V/V',tolerance_pct=1)]:
            with self.assertRaises(ValueError):compare_numeric(calc,claim)
        large={'result':{'gain_v_per_v':1e308}}
        self.assertEqual(compare_numeric(large,dict(field='gain_v_per_v',reference=0,unit='V/V',tolerance_pct=10))['action'],'reject')
        with self.assertRaises(ValueError):
            compare_numeric(large,dict(field='gain_v_per_v',reference=-1e308,unit='V/V',tolerance_pct=10))

    def test_balanced_tools_and_no_positive_failed_actions(self):
        from collections import Counter
        for split,rows in self.splits.items():
            caps=[r for r in rows if r['category']=='capability']
            counts=Counter(r['target']['action'] for r in caps)
            self.assertEqual(counts['inspect'],counts['unavailable'])
            self.assertGreaterEqual(len({r['source'] for r in rows if r['category']=='selection'}),3)
        broken=copy.deepcopy(self.splits)
        next(m for r in broken['train'] for m in r['messages'] if m.get('loss_weight')==0)['loss_weight']=1
        with self.assertRaises(ValueError):data.validate_splits(broken,data.sources())

    def test_all_trajectories_replay_actual_tools(self):
        with TemporaryDirectory() as tmp:
            kb=data.create_knowledge(Path(tmp))
            for rows in self.splits.values():
                for row in rows:data.replay(kb,row)

    def test_subset_reproducible_balanced_and_nonmutating(self):
        rows=self.splits['train'];ids=[r['id'] for r in rows]
        a=stratified_subset(rows,256);b=stratified_subset(rows,256)
        self.assertEqual([r['id'] for r in a],[r['id'] for r in b])
        self.assertEqual(ids,[r['id'] for r in rows])
        from collections import Counter
        self.assertLessEqual(max(Counter(r['category'] for r in a).values())-min(Counter(r['category'] for r in a).values()),1)

    def test_scores_do_not_repair_model_answers(self):
        row=next(r for r in self.splits['eval'] if r['numeric_claim'] and r['target']['action']=='reject')
        calls=[]
        for a,b in zip(row['messages'],row['messages'][1:]):
            if a.get('tool_calls'):
                f=a['tool_calls'][0]['function'];calls.append(dict(name=f['name'],arguments=f['arguments'],result=json.loads(b['content'])))
        prediction=dict(id=row['id'],answer={**row['target'],'action':'accept'},calls=calls,seconds=1)
        result=data.summarize([row],[prediction])
        self.assertEqual(result['decision_checks']['strict_correct'],0)
        self.assertEqual(prediction['answer']['action'],'accept')

    def test_resume_rejects_incomplete_or_wrong_rank(self):
        from run_lora_curriculum import validate_completed
        report=dict(data_sha256=data.data_hashes(),dataset_version='v4',seed=42,max_length=6144,
                    base_frozen=True,rank=8,alpha=16,learning_rate=.0001,train_rows=256,steps=64,epochs=1)
        extra=['--epochs','1','--train-limit','256','--rank','8']
        with TemporaryDirectory() as tmp:
            path=Path(tmp)
            with self.assertRaises(ValueError):validate_completed('train',path,report,extra)
            (path/'adapter_model.safetensors').write_bytes(b'fixture-not-a-model')
            validate_completed('train',path,report,extra)
            for field,value in [('rank',16),('steps',63),('train_rows',1080),('base_frozen',False),('alpha',32),('learning_rate',.001)]:
                with self.assertRaises(ValueError):validate_completed('train',path,{**report,field:value},extra)

    def test_report_is_idempotent_but_never_overwrites_different_results(self):
        from run_lora_curriculum import publish_report
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/'report.json'
            publish_report(path,dict(date='2026-12-02',score=1))
            original=path.read_bytes()
            publish_report(path,dict(date='2026-12-03',score=1))
            self.assertEqual(path.read_bytes(),original)
            with self.assertRaises(ValueError):publish_report(path,dict(date='2026-12-02',score=2))

    def test_evaluation_partition_count_is_not_adapter_training_count(self):
        from run_lora_curriculum import normalize_report
        report=dict(pilots={'8':dict(training=dict(train_rows=256),dev=dict(train_rows=1080))},
                    evaluation={'old':dict(train_rows=1080,total=dict(correct=1))})
        normalized=normalize_report(report)
        self.assertEqual(normalized['pilots']['8']['training']['train_rows'],256)
        self.assertEqual(normalized['evaluation']['old']['dataset_train_partition_rows'],1080)
        self.assertNotIn('train_rows',normalized['evaluation']['old'])
        self.assertEqual(normalized['evaluation']['old']['total'],report['evaluation']['old']['total'])
        self.assertIn('train_rows',report['evaluation']['old'])


if __name__=='__main__':unittest.main()
