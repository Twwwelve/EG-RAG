"""Semantic netlist comparison for bounded KiCad edits."""

import json
import xml.etree.ElementTree as ET
from collections import Counter
from decimal import Decimal

from .kicad_document import Group, VIA_FIELDS, checked_text, parse, property_atom


def routing_options(operation):
    width = operation['width_mm']
    if operation['layer'] not in ('F.Cu', 'B.Cu') or type(width) not in (float, int) or not .1 <= width <= 2:
        raise ValueError('局部布线支持 F.Cu/B.Cu 和 0.1–2 mm 线宽。')
    options = {'layer': operation['layer'], 'width_mm': width}
    if VIA_FIELDS & operation.keys():
        if not VIA_FIELDS <= operation.keys():
            raise ValueError('跨层布线需同时指定过孔外径和钻孔直径。')
        diameter, drill = operation['via_diameter_mm'], operation['via_drill_mm']
        if (type(diameter) not in (float, int) or type(drill) not in (float, int)
                or not .3 <= diameter <= 3 or not .15 <= drill < diameter):
            raise ValueError('通孔外径需为 0.3–3 mm，钻孔需至少 0.15 mm 且小于外径。')
        options.update(via_diameter_mm=diameter, via_drill_mm=drill)
    return options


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
            if name in routes:
                raise ValueError('每个网络只能指定一次局部布线。')
            routes[name] = routing_options(operation)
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


def board_route_audit(before, after, routes):
    """Read the saved board independently and match protected tracks, arcs and vias."""
    def summarize(path):
        board = parse(path.read_text(encoding='utf-8-sig'), 'kicad_pcb')
        net_ids = {node.atom(1): node.atom(2) for node in board.groups('net') if node.atom(2)}
        untouched = Counter()
        selected = {net: {'segments': 0, 'vias': 0, 'layers': set(), 'via_dimensions': set()} for net in routes}
        geometry = {net: Counter() for net in routes}

        def net_name(item):
            field = item.groups('net')
            key = field[0].atom(1) if field else None
            return net_ids.get(key, key)

        def structure(item, *, omit_net=False, numeric=False):
            if not isinstance(item, Group):
                if numeric and item.value.lstrip('+-').replace('.', '', 1).isdigit():
                    return Decimal(item.value)
                return item.value
            return tuple(structure(part, numeric=numeric) for part in item.parts
                         if not (omit_net and isinstance(part, Group) and part.atom(0) == 'net'))

        for kind in ('segment', 'arc', 'via'):
            for item in board.groups(kind):
                name = net_name(item)
                if name not in selected:
                    untouched[(name, structure(item, omit_net=True))] += 1
                    continue
                entry = selected[name]
                endpoints = tuple(sorted(structure(field, numeric=True)[1:] for tag in ('start', 'end') for field in item.groups(tag)))
                features = tuple(structure(field, numeric=True) for tag in ('at','mid','width','size','drill','layer','layers')
                                 for field in item.groups(tag))
                geometry[name][kind, endpoints, features] += 1
                if kind == 'via':
                    entry['vias'] += 1
                    size = item.groups('size')
                    drill = item.groups('drill')
                    layers = item.groups('layers')
                    entry['via_dimensions'].add((size[0].atom(1) if size else '', drill[0].atom(1) if drill else '',
                                                 layers[0].atom(1) if layers else '', layers[0].atom(2) if layers else ''))
                else:
                    entry['segments'] += 1
                    entry['layers'].update(layer.atom(1) for layer in item.groups('layer') if layer.atom(1))
        for entry in selected.values():
            entry['layers'] = sorted(entry['layers'])
            entry['via_dimensions'] = sorted(entry['via_dimensions'])
        for zone in board.groups('zone'):
            untouched[(net_name(zone), structure(zone, omit_net=True))] += 1
        for footprint in board.groups('footprint'):
            ref = property_atom(footprint, 'Reference')
            for pad in footprint.groups('pad'):
                name = net_name(pad)
                if name and name not in routes:
                    untouched[('pad', ref.value if ref else '', name, structure(pad, omit_net=True))] += 1
        return untouched, selected, geometry

    protected_before, selected_before, geometry_before = summarize(before)
    protected_after, selected_after, geometry_after = summarize(after)
    differences = {
        net: {'before': selected_before[net], 'after': selected_after[net],
              'geometry_changed': geometry_before[net] != geometry_after[net]}
        for net in routes
    }
    across_layers = True
    for net, options in routes.items():
        if 'via_diameter_mm' not in options:
            continue
        entry = selected_after[net]
        dimensions = entry['via_dimensions']
        valid_dimensions = (
            len(dimensions) == 1
            and dimensions[0][2:] == ('F.Cu', 'B.Cu')
            and all(actual and abs(float(actual) - options[key]) <= 1e-6
                    for actual, key in zip(dimensions[0][:2], ('via_diameter_mm', 'via_drill_mm')))
        )
        across_layers &= bool(entry['vias'] and entry['layers'] == ['B.Cu', 'F.Cu'] and valid_dimensions)
    return {'passed': protected_before == protected_after and across_layers,
            'unchanged_copper': protected_before == protected_after,
            'protected_objects': sum(protected_before.values()), 'selected': differences}


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
