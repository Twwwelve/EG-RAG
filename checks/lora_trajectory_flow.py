"""Exercise public tool trajectories, isolation and strict closed-loop contracts."""
import copy
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
from lora_trajectories import DATA, ToolSession, create_knowledge, read_rows, replay, sources, validate_splits
from train_lora_trajectories import blind_messages, parse_completion, supervised, summarize
from lora_trajectory_report import aggregate
from lora_trajectories import digest, write_rows
from eg_rag.circuit_review import calculate, missing_review


class TrajectoryFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.splits={s:read_rows(DATA/f'{s}.jsonl') for s in ('train','dev','eval')}

    def test_sizes_categories_and_source_isolation(self):
        validate_splits(self.splits,sources())
        self.assertEqual({s:len(rows) for s,rows in self.splits.items()},dict(train=300,dev=60,eval=60))
        for rows in self.splits.values():
            self.assertEqual({r['category'] for r in rows},{'selection','conflict','capability'})
        bad=copy.deepcopy(self.splits)
        bad['eval'][0]['family']=bad['train'][0]['family']
        with self.assertRaises(ValueError):
            validate_splits(bad,sources())

    def test_all_tool_results_replay_and_tampering_fails(self):
        with TemporaryDirectory() as tmp:
            kb=create_knowledge(Path(tmp))
            for rows in self.splits.values():
                for row in rows:
                    replay(kb,row)
            bad=copy.deepcopy(self.splits['train'][0])
            bad['messages'][3]['content']='{}'
            with self.assertRaises(ValueError):
                replay(kb,bad)
            bad=copy.deepcopy(self.splits['train'][0])
            del bad['messages'][3]
            with self.assertRaises(ValueError):
                replay(kb,bad)

    def test_missing_inputs_and_capability_errors_are_real(self):
        with TemporaryDirectory() as tmp:
            session=ToolSession(create_knowledge(Path(tmp)))
            self.assertIn('error',session.execute('read_evidence',{'chunk_id':'expired-evidence'}))
            self.assertIn('error',session.execute('build_any_pcb',{}))
            self.assertIn('error',session.execute('search_knowledge',[]))

    def test_loaded_divider_against_kirchhoff(self):
        values=dict(vin_v=5,r_top_ohm=10000,r_bottom_ohm=10000,load_ohm=10000)
        actual=calculate('voltage_divider',values)['result']['loaded_v']
        self.assertAlmostEqual(actual,5/3)
        # KCL: upper current equals two parallel lower currents.
        self.assertAlmostEqual((5-actual)/10000,2*actual/10000)
        self.assertIn('vin_v',missing_review('分压器计算 5 V', [{'calculation':{}}]))
        for invalid in (0,-1,True,float('nan')):
            with self.assertRaises(ValueError):
                calculate('voltage_divider',{**values,'load_ohm':invalid})

    def test_strict_native_parser_and_blind_input(self):
        calls,final=parse_completion('<tool_call>{"name":"search_knowledge","arguments":{"query":"OPA197"}}</tool_call>')
        self.assertEqual(calls[0]['name'],'search_knowledge')
        self.assertIsNone(final)
        calls,_=parse_completion('先查阅资料。<tool_call>{"name":"search_knowledge","arguments":{"query":"OPA197"}}</tool_call>')
        self.assertEqual(calls[0]['name'],'search_knowledge')
        for bad in ('```json\n{}\n```','<tool_call>{"name":"x","arguments":"{}"}</tool_call>',
                    '<tool_call>{"name":"x","arguments":{}}</tool_call><tool_call>'):
            with self.assertRaises(ValueError):
                parse_completion(bad)
        row=self.splits['eval'][0]
        msgs=blind_messages(row['question'])
        self.assertEqual([m['role'] for m in msgs],['system','user'])
        self.assertEqual(msgs[1]['content'],row['question'])
        self.assertNotIn(row['source_url'],str(msgs))

    def test_multi_turn_masks_preserve_every_assistant_completion(self):
        class CharacterTemplate:
            def apply_chat_template(self,messages,**kwargs):
                text=''.join(m['role']+':'+m['content']+'\n' for m in messages)
                if kwargs.get('add_generation_prompt'):
                    text+='assistant:'
                return list(text.encode())
        messages=[{'role':'system','content':'instructions'},{'role':'user','content':'question'},
                  {'role':'assistant','content':'call'},{'role':'tool','content':'evidence'},
                  {'role':'assistant','content':'final'}]
        result=supervised(CharacterTemplate(),messages,1000)
        learned=bytes(t for t in result['labels'] if t!=-100).decode()
        self.assertEqual(learned,'call\nfinal\n')
        with self.assertRaises(ValueError):
            supervised(CharacterTemplate(),messages,10)

    def test_aggregate_rescores_runs_and_rejects_tampered_predictions(self):
        rows=self.splits['eval']
        predictions=[]
        for row in rows:
            calls=[]
            for before,after in zip(row['messages'],row['messages'][1:]):
                if before.get('tool_calls'):
                    calls.append({**before['tool_calls'][0]['function'],'result':json.loads(after['content'])})
            predictions.append(dict(id=row['id'],answer=row['target'],calls=calls,seconds=1))
        expected=summarize(rows,predictions)
        self.assertEqual(expected['tools']['end_to_end_verified_correct'],60)
        self.assertEqual(summarize(rows,list(reversed(predictions))),expected)
        hashes={name:digest((DATA/name).read_bytes().replace(b'\r\n',b'\n'))
                for name in ('sources.json','train.jsonl','dev.jsonl','eval.jsonl')}
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/'run.json').write_text(json.dumps({'data_sha256':hashes,'steps':150}),encoding='utf-8')
            for name in ('model.safetensors','adapter_model.safetensors'):
                (root/name).write_bytes(b'synthetic file for metadata validation only')
            for name in ('base','adapted'):
                write_rows(root/f'{name}.jsonl',predictions)
                metadata={**expected,'data_sha256':hashes,'split':'eval','adapter':'None' if name=='base' else str(root)}
                metadata.update({k:1 for k in ('seed','max_length','batch_size','new_tokens','turns','packages')})
                (root/f'{name}.metrics.json').write_text(json.dumps(metadata),encoding='utf-8')
            report=aggregate(root/'base.jsonl',root/'adapted.jsonl',root,root)
            self.assertEqual(report['strict_accuracy_change_pp'],0)
            self.assertEqual({s:v['rows'] for s,v in report['dataset_summary'].items()},dict(train=300,dev=60,eval=60))
            changed=copy.deepcopy(predictions)
            changed[0]['answer']=None
            write_rows(root/'adapted.jsonl',changed)
            with self.assertRaises(ValueError):
                aggregate(root/'base.jsonl',root/'adapted.jsonl',root,root)


if __name__=='__main__':
    unittest.main()
