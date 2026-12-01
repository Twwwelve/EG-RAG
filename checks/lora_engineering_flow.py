"""Check diverse engineering labels and selective recovery supervision, offline."""
import copy
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
import lora_engineering_data as data
import lora_trajectories as old
from train_lora_trajectories import supervised


class EngineeringDataFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.splits={s:data.read_rows(data.DATA/f'{s}.jsonl') for s in ('train','dev','eval')}

    def test_frozen_splits_and_new_final_sources(self):
        data.validate_frozen();data.validate_splits(self.splits,data.sources())
        self.assertEqual({s:len(r) for s,r in self.splits.items()},dict(train=256,dev=60,eval=60))
        older={v['url'] for v in old.sources().values()}
        self.assertFalse(older & {v['url'] for v in data.sources().values() if v['split']=='eval'})

    def test_every_formula_is_present_in_training_and_evaluation(self):
        from collections import Counter
        for split,rows in self.splits.items():
            counts=Counter(r['calculation']['calculation'] for r in rows if r['category']=='conflict')
            self.assertEqual(set(counts),set(data.METHODS))
            self.assertEqual(set(counts.values()),{32 if split=='train' else 6})

    def test_all_tools_replay(self):
        with TemporaryDirectory() as tmp:
            kb=data.create_knowledge(Path(tmp))
            for rows in self.splits.values():
                for row in rows:old.replay(kb,row)

    def test_invalid_call_never_receives_positive_supervision(self):
        bad=copy.deepcopy(self.splits)
        row=next(r for r in bad['train'] if r['messages'][2].get('loss_weight')==0)
        row['messages'][2]['loss_weight']=1
        with self.assertRaises(ValueError):data.validate_splits(bad,data.sources())

    def test_mask_keeps_bad_call_in_context_without_learning_it(self):
        class Tokens:
            def apply_chat_template(self,messages,**kwargs):
                text=''.join(m['role']+':'+m['content']+'\n' for m in messages)
                return list((text+('assistant:' if kwargs.get('add_generation_prompt') else '')).encode())
        messages=[dict(role='system',content='rules'),dict(role='user',content='question'),
                  dict(role='assistant',content='wrong-call',loss_weight=0),dict(role='tool',content='failed'),
                  dict(role='assistant',content='corrected-call'),dict(role='tool',content='evidence'),
                  dict(role='assistant',content='final')]
        result=supervised(Tokens(),messages,1000)
        self.assertIn(b'wrong-call',bytes(result['input_ids']))
        self.assertEqual(bytes(x for x in result['labels'] if x!=-100),b'corrected-call\nfinal\n')

    def test_numeric_labels_obey_independent_equations(self):
        for rows in self.splits.values():
            for row in rows:
                spec=row['calculation'];v=row['target']['value']
                if not spec or v is None:continue
                p=spec['inputs'];m=spec['calculation']
                if m=='voltage_divider':
                    self.assertAlmostEqual((p['vin_v']-v)/p['r_top_ohm'],v/p['r_bottom_ohm']+v/p['load_ohm'],places=8)
                elif m=='noninverting_gain':self.assertAlmostEqual((v-1)*p['rg_ohm'],p['rf_ohm'],delta=.1)
                elif m=='buck_ccm':self.assertAlmostEqual(v*p['l_uh']*p['frequency_khz']*.001,(p['vin_v']-p['vout_v'])*p['vout_v']/p['vin_v'],delta=.001)

    def test_selection_oracle_checks_each_constraint(self):
        catalog=data.sources()
        for rows in self.splits.values():
            for row in rows:
                if row['category']!='selection' or row['target']['action']!='candidate':continue
                part=row['target']['part'];s=catalog[row['source']]
                channels=dict(s['parts'])[part]
                self.assertIn(f'恰好{channels}路',row['question'])
                self.assertIn(part,row['target']['reason'])


if __name__=='__main__':unittest.main()
