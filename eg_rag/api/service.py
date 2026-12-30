"""Application services shared by local web routes."""

import copy
import logging
import threading
import time
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from uuid import uuid4

from ..agent.conversation import conversation_history, resume_query, run_query
from ..config.settings import Configuration
from ..integrations.llm import api_chat
from ..tools.knowledge import Knowledge
from ..memory.conversations import Conversations, validate_session_id
from ..memory.workspaces import Workspaces
from ..monitoring.runs import Monitor
from ..monitoring.review import OnlineReviewer
from ..agent.task_agent import TaskAgent
from ..tools.registry import tool_failed


class AgentService:
    def __init__(self, config_path):
        self.settings = Configuration(config_path)
        self.workspaces = Workspaces(self.settings)
        self.jobs = {}
        self.lock = threading.Lock()
        self.job_changed = threading.Condition(self.lock)
        self.executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="agent")
        self.monitor = Monitor(self.settings.path.parent / 'runtime/observability.sqlite3')
        self.reviewer = OnlineReviewer(self.monitor)
        self.reviewer.start(self.settings.read)
        self.tasks = TaskAgent(self.settings.path.parent, self.knowledge)

    def knowledge(self, workspace_id=None):
        workspace = self.workspaces.get(workspace_id)
        overrides = self.workspaces.overrides(workspace)
        return Knowledge(self.settings.path, overrides=overrides)

    def bootstrap(self, workspace_id=None):
        workspace = self.workspaces.get(workspace_id)
        knowledge = self.knowledge(workspace["id"])
        db = knowledge.connect()
        try:
            stats = {"documents": db.execute("SELECT count(*) FROM documents").fetchone()[0],
                     "chunks": db.execute("SELECT count(*) FROM chunks").fetchone()[0]}
        finally:
            db.close()
        with self.lock:
            active = [{"job_id": key, "session_id": value["session_id"], "workspace_id": value["workspace_id"]}
                      for key, value in self.jobs.items()
                      if value["workspace_id"] == workspace["id"] and value["status"] in {"queued", "running"}]
        return {"settings": self.settings.public(), "sessions": Conversations(knowledge).list(),'session_management':True,
                "knowledge": {**stats, "vault": str(knowledge.vault)}, "active_jobs": active,
                "workspace": workspace, "workspaces": self.workspaces.list(),
                "tasks": self.tasks.store.summaries(workspace['id'])}

    def history(self, session_id, workspace_id=None):
        workspace = self.workspaces.get(workspace_id)
        history = conversation_history(self.knowledge(workspace['id']), session_id)
        task = next((t for t in self.tasks.store.list(workspace['id']) if t['session_id'] == session_id), None)
        if task:
            prompts = {r['prompt']: r for r in task['rounds']}
            for message in history['messages']:
                if message['role'] == 'user' and message['content'] in prompts:
                    turn = prompts[message['content']]
                    message['content'] = f"目标任务 · 第 {turn['number']} 轮\n{task['goal']}"
                    message['task_iteration'] = turn['number']
        return history

    def submit(self, question, session_id=None, resume=False, workspace_id=None):
        workspace = self.workspaces.get(workspace_id)
        knowledge = self.knowledge(workspace["id"])
        session_id = session_id or uuid4().hex
        validate_session_id(session_id)
        if self.tasks.busy(workspace['id'], session_id):
            raise ValueError('该会话用于目标任务，请通过任务的暂停、反馈与继续入口操作。')
        if not isinstance(question, str) or (not resume and not question.strip()) or len(question) > 50000:
            raise ValueError("请输入问题，单次消息最多 50000 个字符。")
        job_id = uuid4().hex
        with self.lock:
            # A stale tab must not recreate a deleted thread after cleanup.
            with closing(Conversations(knowledge).connect()) as db:
                if db.execute('SELECT 1 FROM deleted_sessions WHERE id=?',(session_id,)).fetchone():
                    raise ValueError('该会话已删除，请新建会话。')
            if any(job["session_id"] == session_id and job["workspace_id"] == workspace["id"]
                   and job["status"] in {"queued", "running"} for job in self.jobs.values()):
                raise ValueError("当前会话正在处理上一条消息。")
            self.jobs[job_id] = {"session_id": session_id, "workspace_id": workspace["id"],
                                 "status": "queued", "phase": "等待执行", "events": [], "preview": ""}
        self.executor.submit(self._work, job_id, question, resume, knowledge)
        return {"job_id": job_id, "session_id": session_id, "workspace_id": workspace["id"]}

    def clean_sessions(self, action, session_id=None, workspace_id=None):
        if action not in {'delete','clear','cleanup'}:raise ValueError('未知会话清理操作。')
        workspace=self.workspaces.get(workspace_id)
        store=Conversations(self.knowledge(workspace['id']))
        with self.lock:
            protected={j['session_id'] for j in self.jobs.values() if j['workspace_id']==workspace['id'] and j['status'] in {'queued','running'}}
            protected.update(t['session_id'] for t in self.tasks.store.list(workspace['id']))
            targets=[r['session_id'] for r in store.list()] if action=='cleanup' else [session_id]
            if action!='cleanup':
                validate_session_id(session_id)
                if session_id in protected:raise ValueError('运行中或任务关联会话不能在这里清理。')
            changed=[];skipped=[]
            for identifier in targets:
                if identifier in protected:skipped.append(identifier);continue
                try:store.remove(identifier,clear=action=='clear')
                except ValueError:
                    if action!='cleanup':raise
                    skipped.append(identifier);continue
                changed.append(identifier)
            for key,job in list(self.jobs.items()):
                if job['workspace_id']==workspace['id'] and job['session_id'] in changed:del self.jobs[key]
        return {'changed':changed,'skipped':skipped,'sessions':store.list(),'workspace_id':workspace['id']}

    def _work(self, job_id, question, resume, knowledge):
        with self.lock:
            job = self.jobs[job_id]
            job.update(status="running", phase="正在思考")
            self.job_changed.notify_all()
            session_id = job["session_id"]

        stable = ''
        buffer = ''

        def record(kind, **details):
            nonlocal stable, buffer
            phases = {"prepared": "正在思考", "retrieval": "正在分析资料", "model_response": "正在整理答复", "tool_result": "正在处理工具结果"}
            with self.lock:
                job["phase"] = phases.get(kind, job["phase"])
                if kind == 'verified_preview':
                    stable = job['preview'] = details['text']
                if kind == 'model_started' or (kind == 'model_response' and details.get('tool_calls')):
                    buffer = ''
                    job['preview'] = stable
                if kind == 'model_started' and details.get('purpose') == 'claim_support':
                    job['phase'] = '正在核对结论和适用条件'
                if kind == 'claim_support' and details.get('stage') in ('manual','draft'):
                    if not details.get('error') and details.get('retained'):
                        stable = job['preview']
                    else:
                        job['preview'] = stable
                if kind == 'tool_started' and details.get('name') in {'search_knowledge', 'read_evidence', 'read_url'}:
                    job['phase'] = '正在查找依据'
                if kind=='tool_started' and details.get('name')=='build_tmp117_schematic':
                    job['phase']='正在生成原理图并运行网表核验 / ERC'
                if kind=='tool_started' and details.get('name')=='build_tmp117_pcb':
                    job['phase']='正在生成原理图和 PCB，执行自动布局 / 布线 / DRC'
                if kind=='tool_started' and details.get('name') in {'import_kicad_project', 'edit_kicad_project'}:
                    job['phase']='正在检查 KiCad 原理图和 PCB'
                if kind=='tool_started' and details.get('name')=='build_topology_project':
                    job['phase']='正在核对器件、生成工程并检查布线'
                if kind == "tool_result":
                    job["events"].append({"tool": details.get("name"), "failed": tool_failed(details.get('result'))})
                self.job_changed.notify_all()

        def publish(fragment):
            nonlocal buffer
            with self.lock:
                buffer = buffer + fragment if fragment is not None else ''
                job['preview'] = buffer if buffer.startswith(stable) else stable
                self.job_changed.notify_all()

        chat = partial(api_chat, on_delta=publish)
        try:
            if resume:
                result = resume_query(knowledge, session_id, chat=chat, record=record)
            else:
                result = run_query(knowledge, question, chat=chat, session_id=session_id, record=record)
        except Exception as exc:
            with self.lock:
                job.update(status="failed", phase="请求未完成", error=str(exc), preview="")
                self.job_changed.notify_all()
            return
        with self.lock:
            if job['preview'] != result.get('answer'):
                job['preview'] = ''
            job.update(status="completed", phase="已完成", result=result)
            self.job_changed.notify_all()
        # Review runs after delivery. Its failures cannot roll back committed history.
        if run_id := result.get('run_id'):
            try:
                self.reviewer.submit(run_id, knowledge.config)
            except Exception:
                try:
                    self.monitor.automatic(run_id, {'status': 'failed', 'error': '未能安排自动评审，可手动重试。'})
                except Exception:
                    logging.getLogger(__name__).warning('Unable to record review failure for run %s', run_id)

    def stream_job(self, job_id, workspace_id):
        previous = None
        while True:
            with self.job_changed:
                job = self.jobs.get(job_id)
                if not job or job['workspace_id'] != workspace_id:
                    return
                current = {key: job[key] for key in ('status', 'phase', 'preview', 'error') if key in job}
                if current == previous:
                    if self.job_changed.wait(timeout=12):
                        continue
                    current = None
            yield current
            if current:
                previous = current
                if current['status'] in {'completed', 'failed'}:
                    return

    def job(self, job_id, workspace_id=None):
        with self.lock:
            if job_id not in self.jobs:
                raise ValueError("运行记录已过期，请重新打开会话查看状态。")
            if workspace_id is not None and self.jobs[job_id]['workspace_id'] != workspace_id:
                raise ValueError('未找到当前项目的运行记录。')
            return copy.deepcopy(self.jobs[job_id])

    def connection(self):
        started = time.monotonic()
        message = api_chat([{"role": "user", "content": "接口联通测试，请只回复：连接成功。"}],
                           self.settings.read(), allow_tools=False)
        if message.get("tool_calls") or not message.get("content"):
            raise ValueError("接口已响应，但未返回预期的文字答复。")
        return {"connected": True, "reply": message["content"], "elapsed_seconds": round(time.monotonic() - started, 2)}
