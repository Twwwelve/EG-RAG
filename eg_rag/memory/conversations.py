"""SQLite LangGraph checkpoints, session discovery, and cross-process locking."""

import os
import re
import sqlite3
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone

from langgraph.checkpoint.sqlite import SqliteSaver


def validate_session_id(session_id):
    if not isinstance(session_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", session_id):
        raise ValueError("会话 ID 需要 1–80 个英文字母、数字、下划线或短横线，并以字母或数字开头。")


@contextmanager
def session_lock(directory, session_id):
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / (session_id + ".lock")).open("a+b") as handle:
        handle.seek(0, 2)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ValueError("该会话正在另一个进程运行，请等待当前请求完成。") from None
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


class Conversations:
    def __init__(self, knowledge):
        configured = knowledge.config.get("conversation_database")
        self.path = knowledge.database.parent / "conversations.sqlite3"
        if configured:
            self.path = (knowledge.config_directory / configured).resolve()
        if self.path == knowledge.database:
            raise ValueError("conversation_database 需要与知识索引 database 使用不同文件。")
        self.vault = str(knowledge.vault)
        self.workspace = knowledge.config.get('project_id') or 'default'
        self.legacy_vault = knowledge.config.get("legacy_vault")
        if self.legacy_vault:
            self.legacy_path = str((knowledge.config_directory / self.legacy_vault).resolve())

    def connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("""CREATE TABLE IF NOT EXISTS agent_sessions (
            id TEXT PRIMARY KEY, vault TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        )""")
        connection.execute('CREATE TABLE IF NOT EXISTS deleted_sessions (id TEXT PRIMARY KEY,vault TEXT NOT NULL,deleted_at TEXT NOT NULL)')
        connection.execute("""CREATE TABLE IF NOT EXISTS design_conditions (
            workspace TEXT NOT NULL, owner TEXT NOT NULL, design TEXT NOT NULL, field TEXT NOT NULL,
            data TEXT NOT NULL, source_session TEXT, version INTEGER NOT NULL, forgotten INTEGER NOT NULL,
            updated_at TEXT NOT NULL, PRIMARY KEY(workspace, owner, design, field))""")
        connection.execute("""CREATE TABLE IF NOT EXISTS condition_turns (
            workspace TEXT NOT NULL, owner TEXT NOT NULL, turn_id TEXT NOT NULL,
            session_id TEXT NOT NULL, PRIMARY KEY(workspace, owner, turn_id))""")
        columns = {row[1] for row in connection.execute("PRAGMA table_info(agent_sessions)")}
        if "title" not in columns:
            try:
                connection.execute("ALTER TABLE agent_sessions ADD COLUMN title TEXT NOT NULL DEFAULT ''")
            except sqlite3.OperationalError as exc:
                if "duplicate column" not in str(exc).lower():
                    raise
        if self.legacy_vault:
            connection.execute("UPDATE agent_sessions SET vault=? WHERE vault IN (?,?)",
                               (self.vault, self.legacy_vault, self.legacy_path))
        connection.commit()
        return connection

    @contextmanager
    def open(self, session_id, create=False, title=None, read_only=False):
        validate_session_id(session_id)
        lock = nullcontext() if read_only else session_lock(self.path.parent / (self.path.stem + "_locks"), session_id)
        with lock:
            connection = self.connect()
            try:
                row = connection.execute("SELECT vault FROM agent_sessions WHERE id=?", (session_id,)).fetchone()
                if row and row[0] != self.vault:
                    raise ValueError("该会话属于另一个 vault，请使用独立会话 ID。")
                if not row:
                    if connection.execute('SELECT 1 FROM deleted_sessions WHERE id=?',(session_id,)).fetchone():
                        raise ValueError('该会话已删除，请新建会话。')
                    if not create:
                        raise ValueError("会话不存在。请先用 ask 或 chat 创建会话。")
                    now = datetime.now(timezone.utc).isoformat()
                    connection.execute("INSERT INTO agent_sessions (id,vault,created_at,updated_at,title) VALUES (?,?,?,?,?)",
                                       (session_id, self.vault, now, now, (title or "")[:80]))
                    connection.commit()
                elif title:
                    connection.execute("UPDATE agent_sessions SET title=? WHERE id=? AND title=''", (title[:80], session_id))
                    connection.commit()
                saver = SqliteSaver(connection)
                saver.setup()
                yield saver
            finally:
                if title is not None:
                    connection.execute("UPDATE agent_sessions SET updated_at=? WHERE id=? AND vault=?",
                                       (datetime.now(timezone.utc).isoformat(), session_id, self.vault))
                    connection.commit()
                connection.close()

    def list(self):
        connection = self.connect()
        try:
            rows = connection.execute("SELECT id,created_at,updated_at,title FROM agent_sessions WHERE vault=? ORDER BY updated_at DESC",
                                      (self.vault,)).fetchall()
            return [{"session_id": row[0], "created_at": row[1], "updated_at": row[2], "title": row[3] or row[0]} for row in rows]
        finally:
            connection.close()

    def remove(self, session_id, *, clear=False, forget_conditions=False):
        """Delete checkpoint data under the same writer lease as the chat runner."""
        validate_session_id(session_id)
        with session_lock(self.path.parent/(self.path.stem+'_locks'),session_id):
            connection=self.connect()
            try:
                with connection:
                    row=connection.execute('SELECT vault FROM agent_sessions WHERE id=?',(session_id,)).fetchone()
                    if not row or row[0]!=self.vault:raise ValueError('当前项目中未找到该会话。')
                    workspace = self.workspace
                    connection.execute('DELETE FROM design_conditions WHERE workspace=? AND owner=?', (workspace, session_id))
                    connection.execute('DELETE FROM condition_turns WHERE workspace=? AND session_id=?', (workspace, session_id))
                    if forget_conditions:
                        connection.execute("""UPDATE design_conditions SET data='{}',forgotten=1,version=version+1,updated_at=?
                            WHERE workspace=? AND owner='' AND source_session=? AND forgotten=0""",
                            (datetime.now(timezone.utc).isoformat(), workspace, session_id))
                    tables={r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    for table in ('checkpoints','writes'):
                        if table in tables:connection.execute(f'DELETE FROM {table} WHERE thread_id=?',(session_id,))
                    if clear:
                        connection.execute('UPDATE agent_sessions SET updated_at=? WHERE id=?',
                                           (datetime.now(timezone.utc).isoformat(),session_id))
                    else:
                        connection.execute('INSERT OR REPLACE INTO deleted_sessions VALUES (?,?,?)',
                                           (session_id,self.vault,datetime.now(timezone.utc).isoformat()))
                        connection.execute('DELETE FROM agent_sessions WHERE id=? AND vault=?',(session_id,self.vault))
            finally:connection.close()
