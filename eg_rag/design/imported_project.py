"""Versioned edits of existing KiCad projects within a bound workspace."""

import hashlib
import json
from pathlib import Path
import subprocess
from uuid import uuid4
import zipfile

from ..integrations.kicad import KiCad, digest
from ..memory.conversations import session_lock
from ..project_files import ProjectFiles
from .chat import BUILD_LOCK, FILES, ROOT, DesignArtifacts
from .kicad_document import Documents, checked_text, parse


MAX_BYTES = 12 * 1024 * 1024
PROJECT_FILES = {'.kicad_sch': 'schematic', '.kicad_pcb': 'pcb',
                 '.kicad_pro': 'project', '.kicad_dru': 'rules'}
STOCK_LIBRARIES = ROOT / 'tools/kicad/10.0/share/kicad'


def bounded_read(path):
    with path.open('rb') as stream:
        content = stream.read(MAX_BYTES + 1)
    if len(content) > MAX_BYTES:
        raise ValueError('单个 KiCad 文件最多 12 MiB。')
    return content


class ImportedProjects(DesignArtifacts):
    def __init__(self, knowledge):
        self.project = ProjectFiles(knowledge)
        super().__init__(knowledge)

    @staticmethod
    def _tables(db):
        db.execute("""CREATE TABLE IF NOT EXISTS imported_kicad_projects (
            workspace TEXT NOT NULL, name TEXT NOT NULL, source TEXT NOT NULL, revision TEXT NOT NULL,
            PRIMARY KEY (workspace, name))""")
        db.execute("""CREATE TABLE IF NOT EXISTS imported_kicad_actions (
            workspace TEXT NOT NULL, name TEXT NOT NULL, action TEXT NOT NULL, revision TEXT NOT NULL,
            PRIMARY KEY (workspace, name, action))""")

    def _head(self, name):
        with self.connect() as db:
            self._tables(db)
            return db.execute('SELECT source,revision FROM imported_kicad_projects WHERE workspace=? AND name=?',
                              (self.workspace, name)).fetchone()

    def _lock(self, name):
        identifier = hashlib.sha256(json.dumps([self.workspace, name]).encode()).hexdigest()
        return session_lock(self.database.parent / 'kicad-edit-locks', identifier)

    def _source(self, path):
        source = self.project.resolve(path)
        if source.suffix != '.kicad_sch' or not source.is_file():
            raise ValueError('请指定绑定文件夹内的 .kicad_sch 相对路径。')
        inputs = {}
        for suffix, key in PROJECT_FILES.items():
            peer = source.with_suffix(suffix)
            if peer.is_file():
                resolved = peer.resolve()
                if resolved.parent != source.parent:
                    raise ValueError('KiCad 配套文件应位于原理图所在文件夹。')
                inputs[peer.name] = bounded_read(resolved)
            elif key in ('schematic', 'pcb'):
                raise ValueError('原理图和 PCB 必须同目录、同文件名。')
        self._libraries(source.parent, inputs)
        if sum(map(len, inputs.values())) > 18 * 1024 * 1024:
            raise ValueError('工程和自定义库文件总大小最多 18 MiB。')
        return source, inputs

    @staticmethod
    def _libraries(directory, inputs):
        for table, root, folder, suffix, variable in (
            ('sym-lib-table', 'sym_lib_table', 'symbols', '.kicad_sym', 'SYMBOL_DIR'),
            ('fp-lib-table', 'fp_lib_table', 'footprints', '.pretty', 'FOOTPRINT_DIR'),
        ):
            source = directory / table
            if not source.is_file():
                continue
            if source.resolve().parent != directory:
                raise ValueError('KiCad 库表必须位于源工程目录。')
            text = bounded_read(source).decode('utf-8-sig')
            edits = []
            stock = (STOCK_LIBRARIES / folder).resolve()
            for library in parse(text, root).groups('lib'):
                uri = library.groups('uri')
                if len(uri) != 1 or not (entry := uri[0].get(1)):
                    raise ValueError('KiCad 库条目缺少路径。')
                spelling = entry.value.replace('\\', '/')
                stock_variables = [f'${{KICAD{version}_{variable}}}/' for version in ('', '7', '8', '9', '10')]
                prefix = next((value for value in stock_variables if spelling.startswith(value)), '')
                local = spelling.removeprefix('${KIPRJMOD}/')
                if prefix:
                    resolved = (stock / spelling.removeprefix(prefix)).resolve()
                    allowed = stock
                elif '${' in local or '://' in local:
                    raise ValueError('工程依赖无法在当前工作区解析的 KiCad 库路径。')
                else:
                    resolved = (directory / local).resolve()
                    allowed = stock if resolved.is_relative_to(stock) else directory
                if not resolved.is_relative_to(allowed) or resolved.suffix != suffix:
                    raise ValueError('KiCad 库须位于工程目录或本机标准库。')
                if allowed == stock:
                    edits.append((entry, f'${{KICAD10_{variable}}}/' + resolved.relative_to(stock).as_posix()))
                    continue
                relative = resolved.relative_to(directory).as_posix()
                edits.append((entry, '${KIPRJMOD}/' + relative))
                assets = [resolved] if suffix == '.kicad_sym' else sorted(resolved.glob('*.kicad_mod'))
                if not assets:
                    raise ValueError('工程自定义封装库为空或不存在。')
                for item in assets:
                    target = item.resolve()
                    if not target.is_file() or not target.is_relative_to(directory):
                        raise ValueError('自定义库文件不在工程目录内。')
                    inputs[item.relative_to(directory).as_posix()] = bounded_read(target)
                    if len(inputs) > 1000 or sum(map(len, inputs.values())) > 18 * 1024 * 1024:
                        raise ValueError('工程和自定义库文件总大小最多 18 MiB、1000 个文件。')
            for entry, replacement in sorted(edits, key=lambda edit: edit[0].start, reverse=True):
                text = text[:entry.start] + json.dumps(replacement, ensure_ascii=False) + text[entry.end:]
            inputs[table] = text.encode('utf-8')

    @staticmethod
    def _documents(inputs, stem):
        return Documents(inputs[stem + '.kicad_sch'].decode('utf-8-sig'),
                         inputs[stem + '.kicad_pcb'].decode('utf-8-sig'))

    def _revision_inputs(self, record):
        inputs = {}
        for item in record['files']:
            if item['key'] in PROJECT_FILES.values() or item['key'].startswith('library_'):
                path, _ = self.file(record['design_id'], item['key'])
                content = bounded_read(path)
                if hashlib.sha256(content).hexdigest() != item['sha256']:
                    raise ValueError('修订文件在读取期间发生变化，请重新检查工程。')
                inputs[item['relative']] = content
        return inputs

    def import_project(self, name, path, session_id=None):
        name = checked_text(name).strip()
        with self._lock(name):
            source, inputs = self._source(path)
            relative = source.relative_to(self.project.root).as_posix()
            head = self._head(name)
            if head:
                if head[0] == relative:
                    return self.public(self.get(head[1]))
                raise ValueError('该工程名已绑定其他源文件，请为这次导入使用另一个名称。')
            self._documents(inputs, source.stem)
            record = self._check(name, inputs, [], None, session_id)
            self._publish(name, relative, record, action=None, promote=True)
            return self.public(record)

    def inspect(self, name, query=''):
        name = checked_text(name).strip()
        if not isinstance(query, str) or len(query) > 200:
            raise ValueError('查询需要是位号或标注关键词。')
        if not (head := self._head(name)):
            raise ValueError('当前工作区没有这个已导入工程。')
        record = self.get(head[1])
        inventory = self._documents(self._revision_inputs(record), Path(head[0]).stem).inventory(query.strip().casefold())
        return {'project': name, 'revision': head[1], 'status': record['status'], 'inventory': inventory,
                'findings': record.get('findings', [])}

    def edit(self, name, revision, operations, session_id=None, action_id=None):
        name = checked_text(name).strip()
        if not isinstance(operations, list) or len(operations) > 30 or not isinstance(revision, str):
            raise ValueError('需要当前修订 ID 和最多 30 项修改。空列表会重新运行校验。')
        action = hashlib.sha256(json.dumps([action_id, revision, operations], sort_keys=True).encode()).hexdigest()
        with self._lock(name):
            with self.connect() as db:
                self._tables(db)
                cached = db.execute("""SELECT revision FROM imported_kicad_actions
                    WHERE workspace=? AND name=? AND action=?""", (self.workspace, name, action)).fetchone()
            if cached:
                return self.public(self.get(cached[0]))
            head = self._head(name)
            if not head or head[1] != revision:
                raise ValueError('工程不存在或修订已经更新，请重新查看后再提交修改。')
            prior = self.get(revision)
            inputs = self._revision_inputs(prior)
            stem = Path(head[0]).stem
            documents = self._documents(inputs, stem)
            edited = documents.edited(operations)
            for suffix, scope in (('.kicad_sch', 'schematic'), ('.kicad_pcb', 'pcb')):
                if edited[scope] != documents.text[scope]:
                    inputs[stem + suffix] = edited[scope].encode('utf-8')
            record = self._check(name, inputs, operations, revision, session_id)
            self._publish(name, head[0], record, action, promote=record['status'] == 'verified')
            return self.public(record)

    def _publish(self, name, source, record, action, promote):
        identifier = record['design_id']
        with self.connect() as db:
            self._tables(db)
            db.execute('INSERT INTO designs VALUES (?,?,?)',
                       (identifier, self.workspace, json.dumps(record, ensure_ascii=False)))
            if promote:
                db.execute("""INSERT INTO imported_kicad_projects VALUES (?,?,?,?)
                    ON CONFLICT(workspace,name) DO UPDATE SET revision=excluded.revision""",
                    (self.workspace, name, source, identifier))
            if action:
                db.execute('INSERT INTO imported_kicad_actions VALUES (?,?,?,?)',
                           (self.workspace, name, action, identifier))

    def _check(self, name, inputs, operations, parent, session_id):
        identifier = uuid4().hex
        directory = (self.knowledge.config_directory / 'runtime' / 'kicad-revisions' / identifier).resolve()
        reports = directory / 'reports'
        reports.mkdir(parents=True)
        files = {}
        for index, (relative, content) in enumerate(inputs.items()):
            path = directory / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
            key = PROJECT_FILES.get(path.suffix) if path.parent == directory else None
            files[key or f'library_{index}'] = path
        record = {'design_id': identifier, 'kind': 'kicad_revision', 'title': f'{name} · {identifier[:8]}',
                  'revision': identifier, 'parent_revision': parent, 'operations': operations,
                  'session_id': session_id, 'directory': str(directory), 'evidence': [], 'status': 'failed',
                  'not_validated': ['功能仿真及实物性能'], 'files': []}
        try:
            with BUILD_LOCK:
                self._validate(files, reports, record)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            record['error'] = 'KiCad 校验未完成：' + str(exc)
        except (KeyError, TypeError, AttributeError):
            record['error'] = 'KiCad 检查报告格式不完整，需查看原始报告。'
        outputs = {key: files[key] for key in files}
        outputs.update(erc=reports / 'erc.json', drc=reports / 'drc.json')
        if record['status'] == 'verified':
            bundle = directory / 'kicad-revision.zip'
            with zipfile.ZipFile(bundle, 'w', zipfile.ZIP_DEFLATED) as archive:
                for path in outputs.values():
                    archive.write(path, path.relative_to(directory).as_posix())
            outputs['bundle'] = bundle
        labels = {'project': ('KiCad 工程设置', 'application/json'), 'rules': ('KiCad 自定义规则', 'text/plain')}
        for key, path in outputs.items():
            if path.is_file():
                label, mime = FILES[key][1:] if key in FILES else labels.get(key, ('工程库文件', 'application/octet-stream'))
                record['files'].append({'key': key, 'relative': path.relative_to(directory).as_posix(),
                                        'label': label, 'mime': mime, 'sha256': digest(path)})
        return record

    @staticmethod
    def _validate(files, reports, record):
        adapter = KiCad(ROOT)
        flags = ['--format', 'json', '--severity-all', '--exit-code-violations']
        erc_path, drc_path = reports / 'erc.json', reports / 'drc.json'
        erc = adapter.run(['sch', 'erc', *flags, '-o', erc_path, files['schematic']], reports, 'erc-command')
        drc = adapter.run(['pcb', 'drc', *flags, '--schematic-parity', '-o', drc_path, files['pcb']],
                          reports, 'drc-command')
        if not erc_path.is_file() or not drc_path.is_file():
            raise ValueError(f'缺少检查报告（ERC 退出码 {erc["exit_code"]}，DRC 退出码 {drc["exit_code"]}）。')
        erc_data = json.loads(erc_path.read_text(encoding='utf-8'))
        drc_data = json.loads(drc_path.read_text(encoding='utf-8'))
        violations = [issue for sheet in erc_data['sheets'] for issue in sheet['violations']]
        drc_violations = drc_data['violations']
        unconnected, parity = drc_data['unconnected_items'], drc_data['schematic_parity']
        passed = erc['exit_code'] == drc['exit_code'] == 0 and not (violations or drc_violations or unconnected or parity)
        record['checks'] = {'passed': passed, 'erc_exit_code': erc['exit_code'],
                            'erc_errors': count(violations, 'error'), 'erc_warnings': count(violations, 'warning'),
                            'netlist_passed': not parity, 'erc_ignored_checks': erc_data.get('ignored_checks', [])}
        record['pcb'] = {'passed': drc['exit_code'] == 0 and not (drc_violations or unconnected or parity),
                         'drc_exit_code': drc['exit_code'], 'drc_errors': count(drc_violations, 'error'),
                         'drc_warnings': count(drc_violations, 'warning'), 'unconnected_count': len(unconnected),
                         'schematic_parity_count': len(parity), 'ignored_checks': drc_data.get('ignored_checks', [])}
        record['findings'] = [
            {'check': check, 'type': issue.get('type'), 'description': str(issue.get('description') or '')[:400]}
            for check, group in (('ERC', violations), ('DRC', drc_violations),
                                 ('未连接', unconnected), ('原理图/PCB 一致性', parity))
            for issue in group[:6]
        ]
        if passed:
            record['status'] = 'verified'
        else:
            record['error'] = 'ERC 或 DRC 未通过。可查看这次修订和检查报告。'


def count(issues, severity):
    return sum(issue.get('severity') == severity for issue in issues)
