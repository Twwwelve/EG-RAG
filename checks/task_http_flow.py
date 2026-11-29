"""Task API persistence, project isolation, usage and chat ownership."""
import json
import tempfile
import threading
import time
import unittest
import urllib.request
import urllib.error
from pathlib import Path

from eg_rag.api.web import AgentHTTPServer


class TaskHTTPFlow(unittest.TestCase):
    def test_goal_ownership_status_and_reopen(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); (root/'vault').mkdir()
            config=root/'config.json';config.write_text(json.dumps({'vault':'vault','database':'runtime/index.db',
                'provider':'deepseek','api_key':'fixture-not-real','api_base':'https://example.invalid','model':'fixture'}))
            server=AgentHTTPServer(('127.0.0.1',0),config)
            with self.assertRaises(OSError):
                AgentHTTPServer(('127.0.0.1',server.server_port),config)
            thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
            base=f'http://127.0.0.1:{server.server_port}'
            entered=threading.Event();release=threading.Event()
            def client(messages,config,*,allow_tools=True):
                if allow_tools:
                    entered.set();release.wait(5);return {'content':'Delivered'}
                data=json.loads(messages[-1]['content'])
                if 'criteria' not in data:
                    value={'steps':['Deliver'],'criteria':[],'deliverable':'text'}
                else:value={'checks':[{'id':c['id'],'passed':True,'evidence':'Actual delivered text'} for c in data['criteria']], 'next_action':'','blocked_reason':''}
                return {'content':json.dumps(value)}
            server.service.tasks.chat=client
            def request(path,body=None):
                req=urllib.request.Request(base+path,data=None if body is None else json.dumps(body).encode(),headers={'Content-Type':'application/json'})
                with opener.open(req,timeout=10) as response:return json.load(response)
            try:
                with opener.open(base+'/tasks.js') as response:self.assertIn(b'/api/tasks',response.read())
                task=request('/api/tasks',{'goal':'Deliver an explanation'})
                self.assertTrue(entered.wait(5))
                with self.assertRaises(urllib.error.HTTPError):request('/api/messages',{'session_id':task['session_id'],'question':'Do not race the task'})
                request('/api/tasks/'+task['task_id'],{'action':'pause'});release.set()
                for _ in range(100):
                    current=request('/api/tasks/'+task['task_id'])
                    if current['status']=='paused':break
                    time.sleep(.02)
                self.assertEqual(current['status'],'paused')
                workspace=root/'project';workspace.mkdir()
                other=request('/api/workspaces',{'name':'Other','directory':str(workspace)})['workspace']['id']
                with self.assertRaises(urllib.error.HTTPError):request('/api/tasks/'+task['task_id']+'?workspace_id='+other)
                tasks=request('/api/tasks?workspace_id=default')['tasks'];self.assertEqual(tasks[0]['task_id'],task['task_id'])
                self.assertNotIn('fixture-not-real',json.dumps(tasks))
                request('/api/tasks/'+task['task_id']+'?workspace_id=default',{'action':'resume','feedback':'Keep it concise'})
                for _ in range(100):
                    current=request('/api/tasks/'+task['task_id']+'?workspace_id=default')
                    if current['status']=='completed':break
                    time.sleep(.02)
                self.assertEqual(current['status'],'completed')
                history=request('/api/sessions/'+task['session_id']+'?workspace_id=default')
                self.assertIn('第 1 轮',history['messages'][0]['content'])
                self.assertNotIn('[task:',history['messages'][0]['content'])
            finally:
                release.set();server.shutdown();thread.join(3);server.server_close()
            from eg_rag.memory.tasks import Tasks
            saved=Tasks(root/'runtime/tasks.sqlite3').get(task['task_id'])
            self.assertEqual(saved['status'],'completed');self.assertEqual(saved['feedback'],['Keep it concise'])


if __name__=='__main__':unittest.main()
