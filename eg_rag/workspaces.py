"""Projects bind operation folders while every session shares one knowledge base."""

import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


class Workspaces:
    def __init__(self, settings):
        self.settings = settings
        self.root = settings.path.parent
        self.path = self.root / 'runtime' / 'workspaces.json'
        self.lock = threading.RLock()

    def _read(self):
        if not self.path.exists():
            return {'version': 2, 'active_workspace': 'default', 'workspaces': []}
        with self.lock:
            registry = json.loads(self.path.read_text(encoding='utf-8'))
            if registry.get('version', 1) == 1:
                for project in registry['workspaces']:
                    previous = {key: project[key] for key in ('vault', 'database') if key in project}
                    directory = self.root / 'workspaces' / project['id'] / 'project'
                    directory.mkdir(parents=True, exist_ok=True)
                    project['directory'] = str(directory)
                    project['legacy_knowledge'] = previous
                    project.pop('vault', None)
                    project.pop('database', None)
                registry['version'] = 2
                self._write(registry)
            return registry

    def _write(self, registry):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(uuid4().hex + '.tmp')
        try:
            temporary.write_text(json.dumps(registry, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            os.replace(temporary, self.path)
        finally:
            temporary.unlink(missing_ok=True)

    def _default(self):
        config = self.settings.read()
        database = (self.root / config['database']).resolve()
        conversations = config.get('conversation_database')
        return {'id': 'default', 'name': '独立会话', 'directory': None,
                'conversation_database': str((self.root / conversations).resolve() if conversations else database.parent / 'conversations.sqlite3')}

    def list(self):
        return [self._default(), *self._read()['workspaces']]

    def get(self, workspace_id=None):
        workspace_id = workspace_id or self._read()['active_workspace']
        for project in self.list():
            if project['id'] == workspace_id:
                return project
        raise ValueError('项目不存在，请重新选择。')

    def select(self, workspace_id):
        if not isinstance(workspace_id, str) or not workspace_id:
            raise ValueError('请选择项目。')
        project = self.get(workspace_id)
        with self.lock:
            registry = self._read()
            registry['active_workspace'] = project['id']
            self._write(registry)
        return project

    def create(self, name, directory):
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 60:
            raise ValueError('项目名称需要 1 到 60 个字符。')
        if not isinstance(directory, str) or not directory.strip():
            raise ValueError('请填写项目操作文件夹的绝对路径。')
        folder = Path(directory.strip()).expanduser()
        if not folder.is_absolute() or not folder.is_dir():
            raise ValueError('项目文件夹需要是已经存在的绝对路径。')
        folder = folder.resolve()
        with self.lock:
            if any(item.get('directory') and Path(item['directory']).resolve() == folder for item in self.list()):
                raise ValueError('这个文件夹已绑定到项目。')
            project_id = uuid4().hex
            project = {'id': project_id, 'name': name.strip(), 'directory': str(folder),
                       'conversation_database': str(self.root / 'workspaces' / project_id / 'runtime' / 'conversations.sqlite3'),
                       'created_at': datetime.now(timezone.utc).isoformat()}
            registry = self._read()
            registry['workspaces'].append(project)
            registry['active_workspace'] = project_id
            self._write(registry)
        return project

    def overrides(self, project):
        overrides = {'conversation_database': project['conversation_database'],
                     'project_directory': project.get('directory'), 'project_id': project['id']}
        if project['id'] != 'default':
            overrides['run_directory'] = str(self.root / 'workspaces' / project['id'] / 'runtime' / 'runs')
        if project.get('legacy_knowledge', {}).get('vault'):
            overrides['legacy_vault'] = project['legacy_knowledge']['vault']
        return overrides
