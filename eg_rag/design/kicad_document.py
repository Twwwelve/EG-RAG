"""Read and patch selected KiCad fields while preserving all other source spans."""

from dataclasses import dataclass, field
import json
import math
import re


TOKEN = re.compile(r'\s+|[()]|"(?:[^"\\]|\\.)*"|[^\s()"]+')


@dataclass(slots=True)
class Atom:
    start: int
    end: int
    value: str


@dataclass(slots=True)
class Group:
    parts: list = field(default_factory=list)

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
            node = Group()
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
            stack.pop()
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


class Documents:
    def __init__(self, schematic, board):
        self.text = {'schematic': schematic, 'pcb': board}
        self.roots = {'schematic': parse(schematic, 'kicad_sch'), 'pcb': parse(board, 'kicad_pcb')}
        if self.roots['schematic'].groups('sheet'):
            raise ValueError('当前编辑支持独立单页原理图，检测到层级子页。')
        self.components = {'schematic': self.roots['schematic'].groups('symbol'),
                           'pcb': self.roots['pcb'].groups('footprint')}

    def inventory(self, query):
        results = {}
        for scope, components in self.components.items():
            rows = []
            for node in components:
                ref = property_atom(node, 'Reference')
                value = property_atom(node, 'Value')
                if ref and query in ref.value.casefold():
                    rows.append({'ref': ref.value, 'value': value.value[:200] if value else None})
            results[scope] = {'components': rows[:40], 'matches': len(rows),
                              'text': [node.atom(1)[:200] for node in self.roots[scope].groups('text' if scope == 'schematic' else 'gr_text')
                                       if node.atom(1) is not None and query in node.atom(1).casefold()][:20]}
        return results

    def component(self, scope, reference):
        matches = [node for node in self.components[scope]
                   if (ref := property_atom(node, 'Reference')) and ref.value == reference]
        if len(matches) != 1:
            raise ValueError(f'{scope} 找不到唯一的 {reference}。')
        return matches[0]

    def edited(self, operations):
        patches = {'schematic': {}, 'pcb': {}}

        def replace(scope, atom, replacement):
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
                for scope in self.roots:
                    replace(scope, property_atom(self.component(scope, ref), 'Value'), value)
            elif kind == 'replace_text' and set(operation) == {'op', 'file', 'old', 'text'}:
                scope = operation['file']
                if scope not in ('schematic', 'pcb'):
                    raise ValueError('标注范围必须是 schematic 或 pcb。')
                old = checked_text(operation['old'])
                matches = [node.get(1) for node in self.roots[scope].groups('text' if scope == 'schematic' else 'gr_text')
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
                    coordinate = operation[key]
                    if type(coordinate) not in (float, int) or not -10000 <= coordinate <= 10000 or not math.isfinite(coordinate):
                        raise ValueError('封装坐标必须为有限的毫米数值。')
                    replace('pcb', position[0].get(index), format(coordinate, '.9f').rstrip('0').rstrip('.'))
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
