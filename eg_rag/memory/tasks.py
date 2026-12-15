"""Durable goal, iteration and feedback records; conversation state stays in LangGraph."""
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

ACTIVE = {'queued', 'running', 'pause_requested'}


class TaskYield(RuntimeError):
    agent_control = True


def now():
    return datetime.now(timezone.utc).isoformat()


def limits(values):
    result = {}
    for key in ('max_iterations', 'max_tokens'):
        value = values.get(key, 0)
        if type(value) is not int or not 0 <= value <= 100000000:
            raise ValueError('任务限额必须是非负整数，0 表示不限。')
        result[key] = value
    return result


class Tasks:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect():
            pass

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        try:
            db.execute('CREATE TABLE IF NOT EXISTS goal_tasks (id TEXT PRIMARY KEY, workspace TEXT, data TEXT)')
            db.execute('CREATE INDEX IF NOT EXISTS goal_workspace ON goal_tasks(workspace)')
            with db:
                yield db
        finally:
            db.close()

    def create(self, workspace, values):
        goal = values.get('goal', '')
        acceptance = values.get('acceptance', '')
        kind = values.get('deliverable', 'auto')
        if not isinstance(goal, str) or not goal.strip() or len(goal) > 12000:
            raise ValueError('请输入目标，最多 12000 字符。')
        if not isinstance(acceptance, str) or len(acceptance) > 12000:
            raise ValueError('验收条件最多 12000 字符。')
        if not isinstance(kind, str) or kind not in {'auto', 'text', 'tmp117_schematic', 'tmp117_pcb', 'topology_pcb', 'kicad_revision', 'project_files'}:
            raise ValueError('不支持的任务交付类型。')
        task = {'task_id': uuid4().hex, 'session_id': 'task_' + uuid4().hex,
                'workspace_id': workspace, 'goal': goal.strip(), 'acceptance': acceptance.strip(),
                'deliverable': kind, 'limits': limits(values), 'status': 'queued', 'phase': '准备目标',
                'created_at': now(), 'updated_at': now(), 'plan': None, 'rounds': [], 'feedback': [],
                'usage': {'total_tokens': 0, 'calls': 0, 'unknown_calls': 0}, 'error_count': 0,
                'stagnation': 0, 'summary': '', 'gate': None}
        with self.connect() as db:
            db.execute('INSERT INTO goal_tasks VALUES (?,?,?)',
                       (task['task_id'], workspace, json.dumps(task, ensure_ascii=False)))
        return task

    def get(self, identifier, workspace=None):
        with self.connect() as db:
            row = db.execute('SELECT workspace,data FROM goal_tasks WHERE id=?', (identifier,)).fetchone()
        if not row or (workspace is not None and row[0] != workspace):
            raise ValueError('未找到当前项目的任务。')
        return json.loads(row[1])

    def update(self, identifier, change):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT data FROM goal_tasks WHERE id=?', (identifier,)).fetchone()
            if not row:
                raise ValueError('任务不存在。')
            task = json.loads(row[0])
            change(task)
            task['updated_at'] = now()
            db.execute('UPDATE goal_tasks SET data=? WHERE id=?', (json.dumps(task, ensure_ascii=False), identifier))
        return task

    def list(self, workspace=None):
        with self.connect() as db:
            rows = db.execute('SELECT data FROM goal_tasks' + (' WHERE workspace=?' if workspace else ''),
                              (workspace,) if workspace else ()).fetchall()
        return sorted((json.loads(row[0]) for row in rows), key=lambda t: t['created_at'], reverse=True)

    def summaries(self, workspace):
        return [{k: v for k, v in t.items() if k not in {'rounds', 'plan'}} |
                {'iteration': len(t['rounds'])} for t in self.list(workspace)]
