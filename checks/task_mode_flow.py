"""Goal-loop behavior through real LangGraph checkpoints and isolated model clients."""
import json
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from pathlib import Path

from eg_rag.agent import run_query
from eg_rag.tools.knowledge import Knowledge
from eg_rag.memory.conversations import Conversations
from eg_rag.agent.task_agent import TaskAgent


class TaskModeFlow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name); (self.root/'vault').mkdir()
        (self.root/'vault/note.md').write_text('# Note\nUseful evidence.',encoding='utf-8')
        self.config = self.root/'config.json'
        self.config.write_text(json.dumps({'vault':'vault','database':'runtime/knowledge.sqlite3','provider':'deepseek',
            'api_base':'https://api.example.invalid','api_key':'isolated-placeholder','model':'fixture'}))
        self.kb = Knowledge(self.config,overrides={'project_id':'default'}); self.kb.index()
        self.agent = TaskAgent(self.root,lambda workspace:self.kb)
        self.addCleanup(self.agent.close)
        self.addCleanup(self.wait_idle)
        self.executions=0; self.reviews=0; self.prompts=[]

    def wait_idle(self):
        for _ in range(200):
            if not self.agent.pending: return
            time.sleep(.01)

    def wait(self, identifier, statuses=None):
        statuses=statuses or {'completed','waiting_user','limit_reached','paused','cancelled'}
        for _ in range(500):
            task=self.agent.store.get(identifier)
            if task['status'] in statuses: return task
            time.sleep(.01)
        self.fail('Task did not settle: '+str(task))

    def client(self, messages, config, *, allow_tools=True):
        if not allow_tools:
            data=json.loads(messages[-1]['content'])
            if 'criteria' not in data:
                value={'steps':['Execute','Verify'],'criteria':[],'deliverable':'text'}
            else:
                self.reviews+=1
                value={'checks':[{'id':c['id'],'passed':self.reviews>1,'evidence':'round '+str(self.reviews)} for c in data['criteria']],
                       'next_action':'Revise using feedback','blocked_reason':''}
        else:
            self.executions+=1;self.prompts.append(messages[-1]['content'])
            return {'content':'Actual round '+str(self.executions),'_metrics':{'usage':{'total_tokens':12}}}
        return {'content':json.dumps(value),'_metrics':{'usage':{'total_tokens':10}}}

    def start(self, **values):
        self.agent.chat=self.client
        return self.agent.create('default',{'goal':'Write a bounded explanation','acceptance':'Explain the result',**values})['task_id']

    def test_feedback_iteration_and_durable_history(self):
        identifier=self.start(); task=self.wait(identifier)
        self.assertEqual(task['status'],'completed');self.assertEqual(len(task['rounds']),2)
        self.assertIn('Revise using feedback',self.prompts[1])
        self.assertEqual(task['usage']['total_tokens'],54)
        from eg_rag.task_agent import TaskAgent as LegacyTaskAgent
        self.assertIs(LegacyTaskAgent, TaskAgent)
        from eg_rag.memory.tasks import Tasks
        self.assertEqual(Tasks(self.agent.store.path).get(identifier)['status'],'completed')
        from eg_rag.agent import conversation_history
        self.assertEqual(len(conversation_history(self.kb,task['session_id'])['messages']),4)

    def test_limit_resume_reuses_result_and_accepts_feedback(self):
        identifier=self.start(max_iterations=1); task=self.wait(identifier)
        self.assertEqual(task['status'],'limit_reached');self.wait_idle()
        self.agent.action(identifier,'default',{'action':'resume','max_iterations':2,'feedback':'Keep the accepted conditions'})
        task=self.wait(identifier);self.assertEqual(task['status'],'completed')
        self.assertIn('Keep the accepted conditions',self.prompts[1])

    def test_pause_after_inflight_call_does_not_repeat_execution(self):
        entered=threading.Event();release=threading.Event();original=self.client
        def client(*args,**kwargs):
            if kwargs.get('allow_tools',True):
                entered.set();release.wait(5)
            return original(*args,**kwargs)
        self.agent.chat=client
        identifier=self.agent.create('default',{'goal':'explain'})['task_id']
        try:
            self.assertTrue(entered.wait(5))
            self.agent.action(identifier,'default',{'action':'pause'})
        finally:release.set()
        task=self.wait(identifier);self.assertEqual(task['status'],'paused');self.wait_idle()
        self.assertEqual(self.executions,1)
        self.reviews=1
        self.agent.action(identifier,'default',{'action':'resume'})
        task=self.wait(identifier);self.assertEqual(task['status'],'completed');self.assertEqual(self.executions,1)

    def test_cancel_racing_review_cannot_commit_completion(self):
        entered=threading.Event();release=threading.Event();original=self.client
        def client(messages,config,**kwargs):
            if not kwargs.get('allow_tools',True) and 'criteria' in json.loads(messages[-1]['content']):
                entered.set();release.wait(5)
            return original(messages,config,**kwargs)
        self.agent.chat=client; self.reviews=1
        identifier=self.agent.create('default',{'goal':'explain'})['task_id']
        try:
            self.assertTrue(entered.wait(5));self.agent.action(identifier,'default',{'action':'cancel'})
        finally:release.set()
        self.wait_idle();self.assertEqual(self.agent.store.get(identifier)['status'],'cancelled')

    def test_no_progress_and_repeated_provider_failure_settle(self):
        original=self.client
        def stagnant(*args,**kwargs):
            self.reviews=0;return original(*args,**kwargs)
        self.agent.chat=stagnant
        identifier=self.agent.create('default',{'goal':'explain'})['task_id']
        task=self.wait(identifier);self.assertEqual(task['status'],'waiting_user');self.assertEqual(len(task['rounds']),4)
        self.wait_idle()
        def broken(*args,**kwargs):raise ValueError('provider unavailable')
        self.agent.chat=broken
        identifier=self.agent.create('default',{'goal':'explain'})['task_id']
        task=self.wait(identifier);self.assertEqual(task['error_count'],3);self.assertEqual(task['status'],'waiting_user')

    def test_token_budget_and_workspace_boundary(self):
        identifier=self.start(max_tokens=5);task=self.wait(identifier)
        self.assertEqual(task['status'],'limit_reached');self.assertEqual(self.executions,0)
        with self.assertRaises(ValueError):self.agent.store.get(identifier,'other-workspace')
        with self.assertRaises(ValueError):self.agent.action(identifier,'other-workspace',{'action':'resume'})

    def test_pending_covers_final_database_access(self):
        entered=threading.Event();release=threading.Event()
        original=self.agent.store.get
        reads=0
        def get(identifier,*args,**kwargs):
            nonlocal reads
            if threading.current_thread().name.startswith('goal'):
                reads+=1
                if reads==2:
                    entered.set();release.wait(5)
            return original(identifier,*args,**kwargs)
        self.agent.store.get=get
        self.agent._loop=lambda identifier:self.agent._set(identifier,status='completed')
        task=self.agent.store.create('default',{'goal':'close the worker'})
        self.agent.launch(task['task_id'])
        try:
            self.assertTrue(entered.wait(5))
            self.assertIn(task['task_id'],self.agent.pending)
        finally:
            release.set()
        self.wait_idle()

    def test_completed_checkpoint_is_recovered_without_reexecution(self):
        task=self.agent.store.create('default',{'goal':'explain'})
        with Conversations(self.kb).open(task['session_id'],create=True,title='goal'):pass
        turn={'number':1,'prompt':'Unique task iteration marker','tools':[],'result':None,'review':None}
        self.agent.store.update(task['task_id'],lambda t:t['rounds'].append(turn))
        run_query(self.kb,turn['prompt'],session_id=task['session_id'],chat=lambda m,c:{'content':'Already saved'})
        self.agent.chat=lambda *a,**k:self.fail('Must not call provider again')
        result=self.agent.execute(task,turn,self.kb)
        self.assertTrue(result['recovered']);self.assertEqual(result['answer'],'Already saved')

    def test_cad_goal_cannot_be_completed_with_text_only(self):
        identifier=self.start(goal='生成 TMP117 PCB 并运行 DRC',max_iterations=2)
        task=self.wait(identifier);self.assertEqual(task['status'],'limit_reached')
        self.assertFalse(task['gate']['passed']);self.assertEqual(task['plan']['deliverable'],'tmp117_pcb')

    def test_pause_between_two_tools_does_not_repeat_first_tool(self):
        original=self.client
        def client(messages,config,*,allow_tools=True):
            if not allow_tools:return original(messages,config,allow_tools=False)
            if messages[-1]['role']=='user':
                return {'tool_calls':[{'id':name,'function':{'name':name,'arguments':'{}'}} for name in ('first','second')]}
            return {'content':'Both operations saved'}
        self.agent.chat=client;self.reviews=1
        original_record=self.agent.record
        def record(identifier,number,kind,**details):
            original_record(identifier,number,kind,**details)
            if kind=='tool_result' and details.get('name')=='first':
                self.agent.action(identifier,'default',{'action':'pause'})
        self.agent.record=record
        with patch('eg_rag.agent.conversation_graph.execute_tool',return_value={'saved':True}) as tool:
            identifier=self.agent.create('default',{'goal':'Execute both operations'})['task_id']
            task=self.wait(identifier);self.assertEqual(task['status'],'paused');self.wait_idle()
            self.assertEqual(tool.call_count,1)
            self.agent.action(identifier,'default',{'action':'resume'})
            task=self.wait(identifier);self.assertEqual(task['status'],'completed')
            self.assertEqual([call.args[1] for call in tool.call_args_list],['first','second'])

    def test_model_call_limit_hands_progress_to_next_iteration(self):
        self.kb.config['max_model_calls']=1
        original=self.client
        def client(messages,config,*,allow_tools=True):
            if not allow_tools:return original(messages,config,allow_tools=False)
            return {'tool_calls':[{'id':'step','function':{'name':'read_evidence','arguments':'{"chunk_id":"fixture"}'}}]}
        self.agent.chat=client
        with patch('eg_rag.agent.conversation_graph.execute_tool',return_value={'id':'fixture','text':'evidence'}):
            identifier=self.agent.create('default',{'goal':'Explain evidence','max_iterations':2})['task_id']
            task=self.wait(identifier)
            self.assertEqual(task['status'],'limit_reached')
            self.assertFalse(task['gate']['passed'])
            self.assertEqual(len(task['rounds']),2)
            self.assertIn('下一轮继续',task['rounds'][0]['result']['answer'])
            self.wait_idle()
            self.agent.chat = original
            self.agent.action(identifier, 'default', {'action':'resume','max_iterations':3})
            task = self.wait(identifier)
            self.assertEqual(task['status'],'completed')
            self.assertIn('Actual round', task['rounds'][-1]['result']['answer'])


if __name__=='__main__':unittest.main()
