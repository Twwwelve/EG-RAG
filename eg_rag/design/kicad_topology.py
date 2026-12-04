"""Semantic netlist comparison for bounded KiCad edits."""

import json
import xml.etree.ElementTree as ET

from .kicad_document import checked_text


def read_netlist(path):
    root = ET.parse(path).getroot()
    if root.tag != 'export' or root.find('nets') is None or root.find('components') is None:
        raise ValueError('KiCad XML 网表缺少元件或网络数据。')
    parts = {}
    pins = {}
    for node in root.findall('components/comp'):
        ref = node.attrib['ref']
        if ref in parts:
            raise ValueError(f'网表含有重复位号 {ref}。')
        parts[ref] = {'value': node.findtext('value'), 'footprint': node.findtext('footprint'),
                      'sheet': (node.find('sheetpath').get('names') if node.find('sheetpath') is not None else None)}
    for net in root.findall('nets/net'):
        for node in net.findall('node'):
            key = node.attrib['ref'] + '.' + node.attrib['pin']
            if key in pins:
                raise ValueError(f'网表端点重复 {key}。')
            pins[key] = net.attrib['name']
    return {'parts': parts, 'pins': pins}


def compare(before, after, operations):
    expected = {**before['pins']}
    parts = {ref: dict(part) for ref, part in before['parts'].items()}
    moves = []
    routes = {}
    for operation in operations:
        if operation['op'] == 'set_value':
            ref = operation['ref']
            if ref not in parts:
                raise ValueError(f'网表找不到位号 {ref}。')
            parts[ref]['value'] = operation['value']
        elif operation['op'] == 'reconnect_wire':
            pin, old, new = (checked_text(operation[k]) for k in ('pin', 'from_net', 'to_net'))
            if old == new or expected.get(pin) != old or new not in before['pins'].values() or any(
                    step['pin'] == pin for step in moves):
                raise ValueError('改线需要已知且不同的源网络、目标网络，每个引脚只移动一次。')
            expected[pin] = new
            moves.append({'pin': pin, 'from_net': old, 'to_net': new})
        elif operation['op'] == 'reroute_net':
            name = checked_text(operation['net'])
            width = operation['width_mm']
            if (name in routes or operation['layer'] not in ('F.Cu', 'B.Cu')
                    or type(width) not in (float, int) or not .1 <= width <= 2):
                raise ValueError('局部布线支持每个网络一次、F.Cu/B.Cu 和 0.1–2 mm 线宽。')
            routes[name] = {'layer': operation['layer'], 'width_mm': width}
    uncovered = {step[key] for step in moves for key in ('from_net', 'to_net')} - routes.keys()
    if uncovered or len(routes) > 3:
        raise ValueError('改线涉及的网络均需指定局部布线，一次最多处理三个网络。')
    changes = [{'pin': pin, 'before': before['pins'].get(pin), 'after': after['pins'].get(pin),
                'expected': expected.get(pin)} for pin in sorted(before['pins'].keys() | after['pins'].keys() | expected.keys())
               if before['pins'].get(pin) != after['pins'].get(pin) or expected.get(pin) != after['pins'].get(pin)]
    unexpected = [change for change in changes if change['expected'] != change['after']]
    components_match = parts == after['parts']
    return {'passed': not unexpected and components_match, 'planned_moves': moves,
            'changed_pins': changes, 'unexpected': unexpected, 'components_match': components_match,
            'routes': routes}


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
