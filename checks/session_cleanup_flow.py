"""Deletion/clear semantics on temporary databases, never user conversations."""
from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from eg_rag.tools.knowledge import Knowledge
from eg_rag.agent import run_query,conversation_history
from eg_rag.memory.conversations import Conversations
from eg_rag.api.service import AgentService


class SessionCleanupFlow(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        root=Path(self.temp.name);(root/'vault').mkdir()
        (root/'vault/fixture.md').write_text('# Fixture\nOriginal knowledge')
        self.config=root/'fixture.json'
        self.config.write_text(json.dumps({'vault':'vault','database':'index.db','online_review_enabled':False}))
        self.kb=Knowledge(self.config);self.kb.index()

    def seed(self,identifier):
        run_query(self.kb,'original condition',session_id=identifier,chat=lambda m,c:{'content':'old reply'})

    def test_delete_removes_checkpoints_and_blocks_stale_recreation(self):
        self.seed('remove');self.seed('keep')
        store=Conversations(self.kb);store.remove('remove')
        self.assertEqual([r['session_id'] for r in store.list()],['keep'])
        with closing(store.connect()) as db:
            for table in ('checkpoints','writes'):
                self.assertEqual(db.execute(f'SELECT count(*) FROM {table} WHERE thread_id=?',('remove',)).fetchone()[0],0)
        with self.assertRaisesRegex(ValueError,'已删除'):
            run_query(self.kb,'stale tab',session_id='remove',chat=lambda m,c:{'content':'never'})
        self.assertTrue(self.kb.search('Original'))
        self.assertEqual(len(conversation_history(self.kb,'keep')['messages']),2)

    def test_clear_keeps_thread_but_removes_context(self):
        self.seed('clear');Conversations(self.kb).remove('clear',clear=True)
        self.assertEqual(conversation_history(self.kb,'clear')['messages'],[])
        def clean(messages,config):
            self.assertNotIn('old reply',str(messages))
            self.assertNotIn('original condition',str(messages))
            return {'content':'fresh'}
        run_query(self.kb,'new condition',session_id='clear',chat=clean)
        self.assertEqual(len(conversation_history(self.kb,'clear')['messages']),2)

    def test_writer_lease_prevents_delete_and_vault_boundary_is_enforced(self):
        self.seed('locked');store=Conversations(self.kb)
        with store.open('locked'):
            with self.assertRaisesRegex(ValueError,'另一个进程'):store.remove('locked')
        other=Knowledge(self.config,overrides={'vault':'other'})
        with self.assertRaisesRegex(ValueError,'未找到'):Conversations(other).remove('locked')
        self.assertEqual(len(store.list()),1)

    def test_service_protects_running_and_task_sessions_and_project_scope(self):
        service=AgentService(self.config)
        self.addCleanup(service.tasks.close);self.addCleanup(service.reviewer.close)
        self.addCleanup(lambda:service.executor.shutdown(wait=True,cancel_futures=True))
        self.seed('ordinary');self.seed('running');self.seed('task')
        service.jobs['fixture']={'session_id':'running','workspace_id':'default','status':'running'}
        original=service.tasks.store.list
        service.tasks.store.list=lambda workspace=None:[{'session_id':'task'}]
        result=service.clean_sessions('cleanup',workspace_id='default')
        self.assertEqual(result['changed'],['ordinary'])
        self.assertEqual(set(result['skipped']),{'running','task'})
        with self.assertRaisesRegex(ValueError,'不能'):service.clean_sessions('delete','task','default')
        with self.assertRaisesRegex(ValueError,'已删除'):service.submit('stale','ordinary',workspace_id='default')
        service.tasks.store.list=original
        project_folder=Path(self.temp.name)/'project';project_folder.mkdir()
        project=service.workspaces.create('isolated',str(project_folder))
        kb=service.knowledge(project['id']);run_query(kb,'project context',session_id='project',chat=lambda m,c:{'content':'project reply'})
        service.clean_sessions('cleanup',workspace_id=project['id'])
        self.assertEqual(Conversations(kb).list(),[])
        self.assertEqual(len(Conversations(self.kb).list()),2)


if __name__=='__main__':unittest.main()
