"""Cross-session condition checks with temporary SQLite and scripted models."""

from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from eg_rag.agent import conversation_history, run_query
from eg_rag.integrations.local_qwen import project_history
from eg_rag.knowledge import Knowledge
from eg_rag.memory.conditions import Conditions, explicit_conditions
from eg_rag.memory.conversations import Conversations


class DesignConditionsFlow(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / 'vault').mkdir()
        self.path = self.root / 'fixture.json'
        self.path.write_text(json.dumps({'vault': 'vault', 'database': 'knowledge.db'}), encoding='utf-8')

    def knowledge(self, project='board', **settings):
        return Knowledge(self.path, overrides={'project_id': project, 'conversation_database': f'{project}.sqlite3',
                                               'project_directory': str(self.root) if project != 'default' else None,
                                               **settings})

    def run_turn(self, kb, session, question, chat=None):
        return run_query(kb, question, session_id=session, chat=chat or (lambda *_: {'content': '收到。'}))

    def test_design_survives_long_thread_restart_and_model_switch(self):
        kb = self.knowledge()
        self.run_turn(kb, 'first', '这块采集板的输入是 12 V，输出 3.3 V，最大负载 500 mA。',
                      lambda *_: {'content': 'history ' + 'x' * 27000})

        def receives_conditions(messages, config):
            self.assertEqual(config['model'], 'local-fixture')
            prefix = project_history(messages)[1]['content']
            for field in ('input_v', 'output_v', 'load_ma', '采集板'):
                self.assertIn(field, prefix)
            self.assertIn('"值": 300', prefix)
            self.assertNotIn('"值": 500', prefix)
            return {'content': '收到修订。'}

        reloaded = self.knowledge(provider='local', model='local-fixture')
        self.run_turn(reloaded, 'first', '把负载改成 300 mA，重新核算。', receives_conditions)
        self.run_turn(reloaded, 'second', '重新核算。', receives_conditions)
        rows = {r['field']: r for r in Conditions(reloaded).entries('second')}
        self.assertEqual((rows['input_v']['value'], rows['output_v']['value'], rows['load_ma']['value']), (12, 3.3, 300))
        self.assertEqual(rows['load_ma']['version'], 2)
        self.assertEqual(rows['load_ma']['source_session'], 'first')

        def receives_no_conditions(messages, _):
            self.assertNotIn('input_v', str(messages))
            return {'content': 'list.sort() 会就地排序。'}

        self.run_turn(self.knowledge('other'), 'new', 'Python 列表怎么排序？', receives_no_conditions)
        self.run_turn(reloaded, 'python', 'Python 列表怎么排序？', receives_no_conditions)

    def test_hypothetical_scope_ambiguity_and_no_chat_memory_commands(self):
        kb = self.knowledge()
        self.run_turn(kb, 'a', '设计「电源板」，输出 3.3 V，最大负载 500 mA。')
        self.run_turn(kb, 'a', '先假设最大负载为 700 mA，算一下。')
        self.run_turn(kb, 'a', '另一块板，最大负载 800 mA。')
        self.run_turn(kb, 'b', '设计「放大器」，带宽 10 kHz。')
        self.run_turn(kb, 'c', '把负载改成 900 mA。')
        self.assertEqual({item['value'] for item in Conditions(kb).entries('a')}, {3.3, 500, 10000})
        # Chat accepts ordinary design requirements rather than acting as a memory editor.
        self.run_turn(kb, 'a', '忘记最大负载。')
        self.assertEqual({item['value'] for item in Conditions(kb).entries('a')}, {3.3, 500, 10000})
        self.assertEqual(explicit_conditions('最大负载 3–5 A。')[0], [])
        self.assertEqual(explicit_conditions('供电不超过 5 V。')[0], [])

    def test_upgraded_database_still_honors_previously_forgotten_conditions(self):
        kb = self.knowledge()
        self.run_turn(kb, 'a', '设计「电源板」，输出 3.3 V，最大负载 500 mA。')
        with closing(Conversations(kb).connect()) as db, db:
            db.execute("""UPDATE design_conditions SET forgotten=1,data='{}',updated_at='9999-01-01'
                WHERE field='load_ma'""")

        def verify(messages, _):
            self.assertNotIn('500 mA', str(messages))
            self.assertIn('output_v', messages[1]['content'])
            return {'content': '收到。'}

        self.run_turn(kb, 'a', '设计「电源板」，重新核算。', verify)
        self.assertIn('500 mA', str(conversation_history(kb, 'a')['messages']))

    def test_ordinary_revision_and_cleanup(self):
        kb = self.knowledge()
        self.run_turn(kb, 'a', '总线电容 100 pF。')
        store = Conditions(kb)
        Conversations(kb).remove('a')
        self.assertEqual(store.entries('b')[0]['value'], 100)
        self.run_turn(kb, 'b', '总线电容 80 pF。')
        Conversations(kb).remove('b', clear=True)
        self.assertEqual(store.entries('b')[0]['value'], 80)
        self.assertEqual(store.entries('b')[0]['version'], 2)

        standalone = self.knowledge('default')
        self.run_turn(standalone, 'a', '最大负载 600 mA。')
        self.assertFalse(Conditions(standalone).entries('b'))
        Conversations(standalone).remove('a', clear=True)
        self.assertFalse(Conditions(standalone).entries('a'))

    def test_cad_checks_and_carries_conditions_and_marks_stale_output(self):
        kb = self.knowledge()
        self.run_turn(kb, 'a', '设计「温度板」，供电 3.3 V，I²C 速率 400 kHz。')

        def call(identifier, args):
            return {'tool_calls': [{'id': identifier, 'function': {
                'name': 'build_tmp117_schematic', 'arguments': json.dumps(args)}}]}

        model_outputs = iter([call('wrong', {'supply_v': 5}), call('fixed', {}), {'content': '原理图已生成。'}])
        inputs = []

        def scripted(messages, _):
            inputs.append(messages)
            return next(model_outputs)

        with patch('eg_rag.conversation_graph.execute_tool', return_value={'design_id': 'fixture'}) as tool:
            self.run_turn(kb, 'b', '设计「温度板」，生成 TMP117 原理图。', scripted)
        self.assertIn('supply_v', inputs[1][-1]['content'])
        tool.assert_called_once()
        self.assertEqual(tool.call_args.args[2], {'supply_v': 3.3, 'i2c_speed_hz': 400000})
        self.assertFalse(conversation_history(kb, 'b')['messages'][-1]['designs'][0]['conditions_need_review'])
        self.run_turn(kb, 'c', '设计「温度板」，供电改成 5 V。')
        self.assertTrue(conversation_history(kb, 'b')['messages'][-1]['designs'][0]['conditions_need_review'])
