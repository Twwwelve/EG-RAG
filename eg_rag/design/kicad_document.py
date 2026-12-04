"""Read and patch selected KiCad fields while preserving all other source spans."""

from dataclasses import dataclass, field
import json
import math
import posixpath
from pathlib import PurePosixPath, PureWindowsPath
import re


TOKEN = re.compile(r'\s+|[()]|"(?:[^"\\]|\\.)*"|[^\s()"]+')
ROUTE_FIELDS = {'op', 'net', 'layer', 'width_mm'}
VIA_FIELDS = {'via_diameter_mm', 'via_drill_mm'}


@dataclass(slots=True)
class Atom:
    start: int
    end: int
    value: str


@dataclass(slots=True)
class Group:
    parts: list = field(default_factory=list)
    start: int = 0
    end: int = 0

    def groups(self, kind):
        return [part for part in self.parts[1:] if isinstance(part, Group) and part.atom(0) == kind]

    def get(self, index):
        part = self.parts[index] if index < len(self.parts) else None
        return part if isinstance(part, Atom) else None

    def atom(self, index):
        part = self.get(index)
        return part.value if part else None


def parse(text, expected):
    """Parse one complete expression. Matched spans allow lossless field edits."""
    root = None
    stack = []
    end = 0
    for token in TOKEN.finditer(text):
        if token.start() != end:
            raise ValueError('KiCad 文件包含无效字符串。')
        end = token.end()
        value = token[0]
        if value.isspace():
            continue
        if value == '(':
            node = Group(start=token.start())
            if stack:
                stack[-1].parts.append(node)
            elif root is None:
                root = node
            else:
                raise ValueError('KiCad 文件需要一个根表达式。')
            stack.append(node)
            if len(stack) > 128:
                raise ValueError('KiCad 文件结构过深。')
        elif value == ')' and stack:
            stack.pop().end = end
        elif stack and value != ')':
            decoded = json.loads(value) if value.startswith('"') else value
            stack[-1].parts.append(Atom(token.start(), end, decoded))
        else:
            raise ValueError('KiCad 文件包含无效表达式。')
    if stack or end != len(text) or root is None or root.atom(0) != expected:
        raise ValueError(f'KiCad 文件格式不完整，预期 {expected}。')
    return root


def property_atom(node, name):
    modern = [prop.get(2) for prop in node.groups('property') if prop.atom(1) == name]
    legacy = [prop.get(2) for prop in node.groups('fp_text') if prop.atom(1) == name.lower()]
    matches = modern or legacy
    return matches[0] if len(matches) == 1 else None


def sheet_paths(text, parent):
    for node in parse(text, 'kicad_sch').groups('sheet'):
        names = [prop.atom(2) for prop in node.groups('property')
                 if (prop.atom(1) or '').replace(' ', '').casefold() == 'sheetfile']
        if len(names) != 1 or not names[0]:
            raise ValueError('层级子页缺少唯一的 Sheetfile。')
        path = names[0].replace('\\', '/')
        if PurePosixPath(path).is_absolute() or PureWindowsPath(path).drive or '${' in path:
            raise ValueError('层级子页需要工程内的相对路径。')
        relative = posixpath.normpath(posixpath.join(posixpath.dirname(parent), path))
        if relative.startswith('../') or PurePosixPath(relative).suffix != '.kicad_sch':
            raise ValueError('层级子页路径超出工程范围或格式不受支持。')
        yield relative


def sheet_tree(root, read):
    texts, uses = {}, {}

    def visit(path, ancestors):
        if path in ancestors or len(ancestors) >= 32:
            raise ValueError('层级子页存在循环或嵌套过深。')
        uses[path] = uses.get(path, 0) + 1
        if sum(uses.values()) > 128:
            raise ValueError('层级工程最多处理 128 个页实例。')
        if path not in texts:
            texts[path] = read(path)
        for child in sheet_paths(texts[path], path):
            visit(child, (*ancestors, path))

    visit(root, ())
    return texts, uses


def component_ref(node):
    references = {path.atom(1) for instance in node.groups('instances')
                  for project in instance.groups('project') for instance_path in project.groups('path')
                  for path in instance_path.groups('reference') if path.atom(1)}
    ref = property_atom(node, 'Reference')
    return next(iter(references)) if len(references) == 1 else (ref.value if ref and not references else None)


def mm_atom(value):
    if type(value) not in (float, int) or not -10000 <= value <= 10000 or not math.isfinite(value):
        raise ValueError('坐标必须为有限的毫米数值。')
    return format(value, '.9f').rstrip('0').rstrip('.')


class Documents:
    def __init__(self, schematic, board, *, root_file=None, sheets=None):
        self.root_file = root_file or 'schematic'
        available = {self.root_file: schematic, **(sheets or {})}

        def read(path):
            if path not in available:
                raise ValueError(f'缺少层级子页 {path}。')
            return available[path]

        self.text, self.uses = sheet_tree(self.root_file, read)
        self.roots = {path: parse(text, 'kicad_sch') for path, text in self.text.items()}
        self.text['pcb'] = board
        self.roots['pcb'] = parse(board, 'kicad_pcb')
        self.components = {path: root.groups('footprint' if path == 'pcb' else 'symbol')
                           for path, root in self.roots.items()}

    def wire_inventory(self, scope, query, offset=0):
        wires = []
        for node in self.roots[scope].groups('wire'):
            uid = node.groups('uuid')
            points = node.groups('pts')
            if uid and points and (not query or query in (uid[0].atom(1) or '').casefold()):
                wires.append({'id': uid[0].atom(1), 'points': [[p.atom(1), p.atom(2)] for p in points[0].groups('xy')]})
        page = wires[offset:offset + 40]
        return page, offset + len(page) if offset + len(page) < len(wires) else None

    def inventory(self, query, scopes=None):
        results = {}
        for scope, components in self.components.items():
            if scopes is not None and scope not in scopes:
                continue
            rows = []
            for node in components:
                ref = component_ref(node) if scope != 'pcb' else node_ref(node)
                value = property_atom(node, 'Value')
                if ref and query in ref.casefold():
                    rows.append({'ref': ref, 'value': value.value[:200] if value else None})
            results[scope] = {'components': rows[:40], 'matches': len(rows),
                              'text': [node.atom(1)[:200] for node in self.roots[scope].groups('gr_text' if scope == 'pcb' else 'text')
                                       if node.atom(1) is not None and query in node.atom(1).casefold()][:20]}
        return results

    def component(self, scope, reference):
        lookup = node_ref if scope == 'pcb' else component_ref
        matches = [node for node in self.components[scope] if lookup(node) == reference]
        if len(matches) != 1:
            raise ValueError(f'{scope} 找不到唯一的 {reference}。')
        return matches[0]

    def edited(self, operations):
        patches = {scope: {} for scope in self.roots}

        def replace(scope, atom, replacement):
            if self.uses.get(scope, 1) > 1:
                raise ValueError('多个实例共用此子页，当前需先拆为独立页再编辑。')
            if atom is None or atom.start in patches[scope]:
                raise ValueError('字段缺失或同一批次重复修改了该字段。')
            patches[scope][atom.start] = (atom.end, replacement)

        for operation in operations:
            if not isinstance(operation, dict):
                raise ValueError('每项修改必须是对象。')
            kind = operation.get('op')
            if kind == 'set_value' and set(operation) == {'op', 'ref', 'value'}:
                ref = checked_text(operation['ref'])
                value = json.dumps(checked_text(operation['value']), ensure_ascii=False)
                # Both design documents must agree on the component value.
                matches = [(scope, node) for scope, nodes in self.components.items() if scope != 'pcb'
                           for node in nodes if component_ref(node) == ref]
                if len(matches) != 1:
                    raise ValueError(f'原理图无法确定唯一的 {ref}。')
                scope, node = matches[0]
                replace(scope, property_atom(node, 'Value'), value)
                replace('pcb', property_atom(self.component('pcb', ref), 'Value'), value)
            elif kind == 'replace_text' and set(operation) == {'op', 'file', 'old', 'text'}:
                scope = operation['file']
                scope = self.root_file if scope == 'schematic' else scope
                if not isinstance(scope, str) or scope not in self.roots:
                    raise ValueError('标注范围必须是 pcb 或已导入的原理图页。')
                old = checked_text(operation['old'])
                matches = [node.get(1) for node in self.roots[scope].groups('gr_text' if scope == 'pcb' else 'text')
                           if node.atom(1) == old]
                if len(matches) != 1:
                    raise ValueError('标注必须准确匹配一项，请先查看工程。')
                replace(scope, matches[0], json.dumps(checked_text(operation['text']), ensure_ascii=False))
            elif kind == 'move_footprint' and set(operation) == {'op', 'ref', 'x_mm', 'y_mm'}:
                node = self.component('pcb', checked_text(operation['ref']))
                if (any(group.atom(1) != 'no' for group in node.groups('locked'))
                        or any(isinstance(part, Atom) and part.value == 'locked' for part in node.parts)):
                    raise ValueError('封装已锁定，移动前需在工程中解锁。')
                position = node.groups('at')
                if len(position) != 1:
                    raise ValueError('封装缺少唯一的坐标。')
                for index, key in enumerate(('x_mm', 'y_mm'), 1):
                    replace('pcb', position[0].get(index), mm_atom(operation[key]))
            elif kind == 'reconnect_wire' and set(operation) == {'op', 'file', 'wire_id', 'end', 'x_mm', 'y_mm', 'pin', 'from_net', 'to_net'}:
                scope = self.root_file if operation['file'] == 'schematic' else checked_text(operation['file'])
                if scope not in self.uses or type(operation['end']) is not int or operation['end'] not in (0, 1):
                    raise ValueError('请指定原理图页和线段端点 0 或 1。')
                wires = [wire for wire in self.roots[scope].groups('wire')
                         if any(uid.atom(1) == operation['wire_id'] for uid in wire.groups('uuid'))]
                if len(wires) != 1 or len(wires[0].groups('pts')) != 1:
                    raise ValueError('请从指定页的导线清单中选择唯一 UUID。')
                points = wires[0].groups('pts')[0].groups('xy')
                if len(points) != 2:
                    raise ValueError('仅支持两个端点的导线。')
                new = [mm_atom(operation['x_mm']), mm_atom(operation['y_mm'])]
                fixed = [points[1 - operation['end']].atom(i) for i in (1, 2)]
                if [float(v) for v in new] == [float(v) for v in fixed] or not any(
                        float(a) == float(b) for a, b in zip(new, fixed)):
                    raise ValueError('原理图导线需要一段非零长度的横线或竖线。')
                for index, coordinate in enumerate(new, 1):
                    replace(scope, points[operation['end']].get(index), coordinate)
            elif kind == 'reroute_net':
                if set(operation) not in (ROUTE_FIELDS, ROUTE_FIELDS | VIA_FIELDS):
                    raise ValueError('跨层布线需同时指定过孔外径和钻孔直径。')
            else:
                raise ValueError('不支持的 KiCad 修改或参数。')
        result = dict(self.text)
        for scope, changes in patches.items():
            for start, (end, replacement) in sorted(changes.items(), reverse=True):
                result[scope] = result[scope][:start] + replacement + result[scope][end:]
        return result


def checked_text(value):
    if (not isinstance(value, str) or not 1 <= len(value.strip()) <= 200
            or re.search(r'[\x00-\x1f\x7f]', value)):
        raise ValueError('名称、位号和标注需要是有效的单行文本。')
    return value


def node_ref(node):
    ref = property_atom(node, 'Reference')
    return ref.value if ref else None
