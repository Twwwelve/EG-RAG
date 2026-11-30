"""Check numerical labels, split isolation, scoring and completion masking without weights."""
import json
import math
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
from eg_rag.circuit_review import calculate
from lora_data import DATA, load_data, messages, read_rows, score, write_rows
from lora_local import supervised_tokens, explicit_prompt
from lora_diagnose import diagnose


class PublicLoraFlow(unittest.TestCase):
    def test_prompt_examples_use_training_rows_and_keep_current_question(self):
        sources, splits = load_data()
        original = messages(splits['eval'][0], sources)
        changed = explicit_prompt(original)
        self.assertEqual(changed[-1], original[-1])
        self.assertEqual([m['role'] for m in changed],
                         ['system', 'user', 'assistant', 'user', 'assistant', 'user', 'assistant', 'user'])
        train_answers = [r['target'] for r in splits['train']]
        self.assertTrue(all(json.loads(m['content']) in train_answers
                            for m in changed if m['role'] == 'assistant'))

    def test_diagnostics_does_not_convert_bad_fields_into_correct_answers(self):
        sources, splits = load_data()
        row = splits['eval'][0]
        invalid = {**row['target'], 'value': {'nested': 5}}
        raw = '```json\n' + json.dumps(invalid) + '\n```'
        prediction = {'id': row['id'], 'answer': None, 'raw': raw}
        result = diagnose([row], [prediction])['counts']
        self.assertEqual(result['json_after_fence_removal'], 1)
        self.assertEqual(result['schema_after_fence_removal'], 0)
        self.assertEqual(result['action_field_correct'], 1)
        self.assertEqual(score([row],[prediction])['total']['correct'], 0)

    def test_frozen_baseline_replays_from_cli(self):
        with TemporaryDirectory() as tmp:
            command = [sys.executable, '-X', 'utf8', str(ROOT/'scripts/lora_data.py')]
            def run(*args):
                output = subprocess.check_output(command + list(args), cwd=tmp, encoding='utf-8')
                return json.loads(output)
            self.assertEqual(run('prepare','--out',tmp), {'train':24,'eval':18})
            blind = read_rows(Path(tmp)/'blind-eval.jsonl')
            self.assertTrue(all(set(r) == {'messages','id'} and r['messages'][-1]['role']=='user' for r in blind))
            report = run('baseline','--out',tmp)
            self.assertEqual(report,json.loads((DATA/'baseline.json').read_text(encoding='utf-8')))
            scored = run('score','--predictions',str(Path(tmp)/'lexical-predictions.jsonl'))
            self.assertEqual(scored['total'],report['total'])

    def test_all_numeric_labels_against_independent_calculations(self):
        _, splits = load_data()
        numeric = {r['id']: r['target']['value'] for rows in splits.values() for r in rows
                   if r['target']['value'] is not None}
        expected = {'train-015': 4*1.1, 'train-016': 5.25*1.05, 'eval-009': 4*235, 'eval-012': 16*1.08}
        for identifier, r, c, tol in [('train-009',4700,90,5),('train-010',3900,60,5),('train-011',6800,120,0)]:
            expected[identifier] = calculate('i2c_pullup', dict(pullup_ohm=r, bus_pf=c, tolerance_pct=tol,
                rise_limit_ns=300, vpull_v=3.3, vol_max_v=.4, iol_ma=3))['result']['worst_rise_ns']
        for identifier, rf, rg in [('train-013',15000,5000), ('train-014',36000,9000)]:
            expected[identifier] = calculate('noninverting_gain', dict(rf_ohm=rf,rg_ohm=rg))['result']['gain_v_per_v']
        for identifier, vin, vout, l, f in [('eval-007',9,3,20,300), ('eval-008',12,6,24,500)]:
            expected[identifier] = calculate('buck_ccm',dict(vin_v=vin,vout_v=vout,l_uh=l,frequency_khz=f))['result']['ripple_pp_a']
        for identifier, r, c in [('eval-010',3300,22),('eval-011',1500,220)]:
            expected[identifier] = calculate('rc_lowpass',dict(r_ohm=r,c_nf=c))['result']['cutoff_hz']
        self.assertEqual(set(expected),set(numeric))
        for identifier, value in expected.items():
            self.assertTrue(math.isclose(value,numeric[identifier],abs_tol=.000001),identifier)

    def test_family_source_and_question_contamination_rejected(self):
        for field in ('family', 'url', 'question'):
            with self.subTest(field=field), TemporaryDirectory() as tmp:
                directory = Path(tmp)/'data'
                shutil.copytree(DATA, directory)
                if field == 'question':
                    rows = read_rows(directory/'eval.jsonl')
                    rows[0][field] = read_rows(directory/'train.jsonl')[0][field]
                    write_rows(directory/'eval.jsonl', rows)
                else:
                    path = directory/'sources.json'
                    sources = json.loads(path.read_text(encoding='utf-8'))
                    sources['ADS111x'][field] = sources['TLV900x'][field]
                    path.write_text(json.dumps(sources),encoding='utf-8')
                with self.assertRaises(ValueError):
                    load_data(directory)

    def test_blind_messages_and_scoring_errors(self):
        sources, splits = load_data()
        rows = splits['eval']
        self.assertEqual([m['role'] for m in messages(rows[0],sources)],['system','user'])
        guesses = [{'id':r['id'],'answer':dict(r['target'])} for r in rows]
        self.assertEqual(score(rows,guesses)['total']['correct'],len(rows))
        guesses[0]['answer']['part'] = 'OTHER'
        guesses[6]['answer']['unit'] = 'mA'
        guesses[7]['answer']['value'] = None
        guesses[8]['answer'] = None
        self.assertEqual(score(rows,guesses)['total']['correct'],len(rows)-4)
        with self.assertRaises(ValueError):
            score(rows, guesses + guesses[:1])
        with self.assertRaises(ValueError):
            score(rows, guesses[1:])

    def test_only_completion_tokens_receive_loss(self):
        class Tokenizer:
            def apply_chat_template(self, msgs, **kwargs):
                return [1,2,3] if len(msgs)==2 else [1,2,3,4,5]
        conversation = [{'role':r} for r in ('system','user','assistant')]
        self.assertEqual(supervised_tokens(Tokenizer(),conversation,5)['labels'], [-100,-100,-100,4,5])
        with self.assertRaises(ValueError):
            supervised_tokens(Tokenizer(),conversation,4)
