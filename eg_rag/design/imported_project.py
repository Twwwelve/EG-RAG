"""Versioned edits of existing KiCad projects within a bound workspace."""

import hashlib
import json
from pathlib import Path
import subprocess
import xml.etree.ElementTree as ET
from uuid import uuid4
import zipfile

from ..integrations.kicad import KiCad, digest
from ..memory.conversations import session_lock
from ..tools.project_files import ProjectFiles
from .chat import BUILD_LOCK, FILES, ROOT, DesignArtifacts
from .kicad_document import Documents, checked_text, component_ref, parse, sheet_tree
from .kicad_topology import board_route_audit, compare, read_netlist, write_json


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
        project_file = source.stem + '.kicad_pro'
        if project_file not in inputs:
            inputs[project_file] = json.dumps({'meta': {'filename': project_file, 'version': 1}}).encode('utf-8')
        def read_sheet(relative):
            if relative not in inputs:
                child = (source.parent / relative).resolve()
                if not child.is_relative_to(source.parent) or not child.is_file():
                    raise ValueError(f'缺少工程内的层级子页 {relative}。')
                inputs[relative] = bounded_read(child)
            if sum(map(len, inputs.values())) > 18 * 1024 * 1024:
                raise ValueError('工程和自定义库文件总大小最多 18 MiB。')
            return inputs[relative].decode('utf-8-sig')

        sheet_tree(source.name, read_sheet)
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
        root = stem + '.kicad_sch'
        return Documents(inputs[stem + '.kicad_sch'].decode('utf-8-sig'),
                         inputs[stem + '.kicad_pcb'].decode('utf-8-sig'), root_file=root,
                         sheets={path: content.decode('utf-8-sig') for path, content in inputs.items()
                                 if path.endswith('.kicad_sch') and path != root})

    def _revision_inputs(self, record):
        inputs = {}
        for item in record['files']:
            if item['key'] in PROJECT_FILES.values() or item['key'].startswith(('library_', 'sheet_')):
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
            record = self._check(name, source.stem, inputs, [], None, session_id)
            self._publish(name, relative, record, action=None, promote=True)
            return self.public(record)

    def inspect(self, name, query='', sheet=None, wire_offset=0):
        name = checked_text(name).strip()
        if not isinstance(query, str) or len(query) > 200:
            raise ValueError('查询需要是位号或标注关键词。')
        if type(wire_offset) is not int or wire_offset < 0:
            raise ValueError('导线分页位置需要非负整数。')
        if not (head := self._head(name)):
            raise ValueError('当前工作区没有这个已导入工程。')
        record = self.get(head[1])
        documents = self._documents(self._revision_inputs(record), Path(head[0]).stem)
        query = query.strip().casefold()
        scope = documents.root_file if sheet in (None, 'schematic') else checked_text(sheet)
        if scope not in documents.uses:
            raise ValueError('未找到对应的原理图页。')
        inventory = documents.inventory(query, None if query and sheet is None else {scope, 'pcb'})
        # Keep the original root key for tool callers and return child paths as separate scopes.
        if documents.root_file in inventory:
            inventory['schematic'] = inventory.pop(documents.root_file)
        result = {'project': name, 'revision': head[1], 'status': record['status'], 'inventory': inventory,
                  'sheets': documents.uses, 'findings': record.get('findings', [])}
        if sheet is not None:
            result['wires'], result['wire_next_offset'] = documents.wire_inventory(scope, query, wire_offset)
            result['symbols_at'] = [
                {'ref': component_ref(node), 'at': [at.atom(1), at.atom(2)]}
                for node in documents.components[scope] for at in node.groups('at')
                if component_ref(node) and query in component_ref(node).casefold()
            ][:40]
            result['labels'] = [
                {'name': node.atom(1), 'at': [at.atom(1), at.atom(2)]}
                for kind in ('label', 'global_label', 'hierarchical_label')
                for node in documents.roots[scope].groups(kind) for at in node.groups('at')
                if query in (node.atom(1) or '').casefold()
            ][:40]
            if any(item['key'] == 'netlist' for item in record['files']):
                pins = read_netlist(self.file(head[1], 'netlist')[0])['pins']
                result['nets'] = {pin: net for pin, net in list(
                    (pin, net) for pin, net in pins.items() if query in pin.casefold() or query in net.casefold())[:80]}
        return result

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
            for scope in documents.text:
                if edited[scope] != documents.text[scope]:
                    inputs[stem + '.kicad_pcb' if scope == 'pcb' else scope] = edited[scope].encode('utf-8')
            record = self._check(name, stem, inputs, operations, revision, session_id)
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

    def _check(self, name, stem, inputs, operations, parent, session_id):
        identifier = uuid4().hex
        directory = (self.knowledge.config_directory / 'runtime' / 'kicad-revisions' / identifier).resolve()
        reports = directory / 'reports'
        reports.mkdir(parents=True)
        files = {}
        for index, (relative, content) in enumerate(inputs.items()):
            path = directory / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
            key = PROJECT_FILES.get(path.suffix) if relative == stem + path.suffix else None
            prefix = 'sheet' if path.suffix == '.kicad_sch' else 'library'
            files[key or f'{prefix}_{index}'] = path
        record = {'design_id': identifier, 'kind': 'kicad_revision', 'title': f'{name} · {identifier[:8]}',
                  'project': name, 'revision': identifier, 'parent_revision': parent, 'operations': operations,
                  'session_id': session_id, 'directory': str(directory), 'evidence': [], 'status': 'failed',
                  'not_validated': ['功能仿真及实物性能'], 'files': []}
        try:
            with BUILD_LOCK:
                self._validate(files, reports, record, operations, parent)
        except (OSError, ValueError, ET.ParseError, subprocess.SubprocessError) as exc:
            record['error'] = 'KiCad 校验未完成：' + str(exc)
        except (KeyError, TypeError, AttributeError):
            record['error'] = 'KiCad 检查报告格式不完整，需查看原始报告。'
        outputs = {key: files[key] for key in files}
        outputs.update(erc=reports / 'erc.json', drc=reports / 'drc.json')
        outputs.update(netlist=reports / 'netlist.xml', before_netlist=reports / 'netlist-before.xml',
                       comparison=reports / 'netlist-delta.json')
        outputs = {key: path for key, path in outputs.items() if path.is_file()}
        if record['status'] == 'verified':
            bundle = directory / 'kicad-revision.zip'
            with zipfile.ZipFile(bundle, 'w', zipfile.ZIP_DEFLATED) as archive:
                for path in outputs.values():
                    archive.write(path, path.relative_to(directory).as_posix())
            outputs['bundle'] = bundle
        labels = {'project': ('KiCad 工程设置', 'application/json'), 'rules': ('KiCad 自定义规则', 'text/plain'),
                  'before_netlist': ('修改前网表 XML', 'application/xml')}
        for key, path in outputs.items():
            label, mime = FILES[key][1:] if key in FILES else labels.get(key, (path.name, 'application/octet-stream'))
            record['files'].append({'key': key, 'relative': path.relative_to(directory).as_posix(),
                                    'label': label, 'mime': mime, 'sha256': digest(path)})
        return record

    @staticmethod
    def _export_netlist(adapter, schematic, reports, output):
        command = adapter.run(['sch', 'export', 'netlist', '--format', 'kicadxml', '-o', output, schematic],
                              reports, output.stem + '-command')
        if command['exit_code'] or not output.is_file():
            raise ValueError('KiCad 网表导出失败，请查看工程层级和源文件。')
        return read_netlist(output)

    @staticmethod
    def _run_route(adapter, files, reports, plan, after, drc_args):
        board = files['pcb']
        original = bounded_read(board)
        baseline = reports.parent / 'before-routing.kicad_pcb'
        baseline.write_bytes(original)
        request = reports / 'route-plan.json'
        write_json(request, {**plan, 'after_pins': after['pins']})
        python = adapter.home / 'bin/python.exe'
        if not python.is_file():
            raise ValueError('缺少 KiCad 自带的 PCB Python。')
        environment = {**adapter.env, 'PYTHONHOME': str(python.parent), 'PYTHONNOUSERSITE': '1', 'PYTHONPATH': ''}
        attempts = []
        drc = None
        modes = 8 if any('via_diameter_mm' in route for route in plan['routes'].values()) else 4
        for mode in range(modes):
            result = subprocess.run([str(python), str(ROOT/'scripts/kicad_local_route.py'),
                                     str(baseline), str(board), str(request), str(mode)],
                                    cwd=reports.parent, env=environment, capture_output=True, timeout=90)
            if result.returncode == 3:
                attempts.append({'candidate': mode, 'exit_code': None})
                continue
            if result.returncode:
                raise ValueError(result.stderr.decode('utf-8', errors='replace').strip() or '局部布线生成失败。')
            (reports / 'drc.json').unlink(missing_ok=True)
            drc = adapter.run(drc_args, reports, 'drc-command')
            attempts.append({'candidate': mode, 'exit_code': drc['exit_code']})
            if drc['exit_code'] != 5:
                break
        if drc is None:
            raise ValueError('未找到可生成的跨层路径。')
        return drc, attempts, board_route_audit(baseline, board, plan['routes'])

    def _validate(self, files, reports, record, operations, parent):
        adapter = KiCad(ROOT)
        after_path = reports / 'netlist.xml'
        after = self._export_netlist(adapter, files['schematic'], reports, after_path)
        plan = None
        if parent:
            prior = self.get(parent)
            before_path = reports / 'netlist-before.xml'
            if any(item['key'] == 'netlist' for item in prior['files']):
                source, _ = self.file(parent, 'netlist')
                before_path.write_bytes(bounded_read(source))
                before = read_netlist(before_path)
            else:
                before = self._export_netlist(adapter, self.file(parent, 'schematic')[0], reports, before_path)
            plan = compare(before, after, operations)
            write_json(reports / 'netlist-delta.json', plan)
            record['netlist_delta'] = {key: plan[key] for key in ('passed', 'changed_pins', 'unexpected', 'components_match')}
        flags = ['--format', 'json', '--severity-all', '--exit-code-violations']
        erc_path, drc_path = reports / 'erc.json', reports / 'drc.json'
        erc = adapter.run(['sch', 'erc', *flags, '-o', erc_path, files['schematic']], reports, 'erc-command')
        drc_args = ['pcb', 'drc', *flags, '--schematic-parity', '-o', drc_path, files['pcb']]
        routing_ok = True
        if plan and plan['passed'] and plan['routes']:
            drc, record['route_attempts'], record['route_audit'] = self._run_route(adapter, files, reports, plan, after, drc_args)
            routing_ok = record['route_audit']['passed']
            write_json(reports / 'netlist-delta.json', {**plan, 'routing': record['route_audit']})
        else:
            drc = adapter.run(drc_args, reports, 'drc-command')
        if not erc_path.is_file() or not drc_path.is_file():
            raise ValueError(f'缺少检查报告（ERC 退出码 {erc["exit_code"]}，DRC 退出码 {drc["exit_code"]}）。')
        erc_data = json.loads(erc_path.read_text(encoding='utf-8'))
        drc_data = json.loads(drc_path.read_text(encoding='utf-8'))
        violations = [issue for sheet in erc_data['sheets'] for issue in sheet['violations']]
        drc_violations = drc_data['violations']
        unconnected, parity = drc_data['unconnected_items'], drc_data['schematic_parity']
        expected = plan is None or plan['passed']
        passed = routing_ok and expected and erc['exit_code'] == drc['exit_code'] == 0 and not (
            violations or drc_violations or unconnected or parity)
        record['checks'] = {'passed': passed, 'erc_exit_code': erc['exit_code'],
                            'erc_errors': count(violations, 'error'), 'erc_warnings': count(violations, 'warning'),
                            'netlist_passed': expected and not parity, 'erc_ignored_checks': erc_data.get('ignored_checks', [])}
        record['pcb'] = {'passed': routing_ok and drc['exit_code'] == 0 and not (drc_violations or unconnected or parity),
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
        elif not expected:
            record['error'] = '实际网表变更与计划不一致，已阻止发布。'
        elif not routing_ok:
            record['error'] = '局部布线未满足铜层、过孔或保留未选中网络的要求。'
        else:
            record['error'] = 'ERC 或 DRC 未通过。可查看这次修订和检查报告。'


def count(issues, severity):
    return sum(issue.get('severity') == severity for issue in issues)
