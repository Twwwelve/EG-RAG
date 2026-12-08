"""Actual two-page KiCad files, native PCB processing and cross-session release."""

import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from uuid import NAMESPACE_URL, uuid5

from eg_rag.agent import run_query
from eg_rag.design.chat import ROOT
from eg_rag.design.imported_project import ImportedProjects
from eg_rag.design.kicad_document import parse, sheet_tree
from eg_rag.design.kicad_topology import board_route_audit, compare, routing_options
from eg_rag.integrations.kicad import KiCad, digest
from eg_rag.tools.knowledge import Knowledge


FOOTPRINT = 'PinHeader_1x01_P2.54mm_Vertical'
LIBRARY = 'Connector_PinHeader_2.54mm'
PCB_FIXTURE = r"""
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
import pcbnew as p

root, directory = map(Path, sys.argv[1:3])
cross = sys.argv[3] == 'cross'
data = ET.parse(directory/'initial.xml')
board = p.BOARD()
board.SetCopperLayerCount(2)
def point(x, y):
    return p.VECTOR2I(p.FromMM(x), p.FromMM(y))

positions = {'TP1':(57,60),'TP2':(62,60),'TP3':(67,60),'TP4':(72,60),'TP5':(77,60),
             'TP6':(57,68),'TP7':(62,68)}
pads = {}
fp_id = 'Connector_PinHeader_2.54mm:PinHeader_1x01_P2.54mm_Vertical'
lib, name = fp_id.split(':')
for comp in data.findall('./components/comp'):
    ref = comp.get('ref')
    fp = p.FootprintLoad(str(root/'tools/kicad/10.0/share/kicad/footprints'/(lib+'.pretty')), name)
    fp.SetReference(ref)
    fp.SetValue(comp.findtext('value'))
    fp.SetFPIDAsString(fp_id)
    path = p.KIID_PATH()
    for part in comp.find('sheetpath').get('tstamps').strip('/').split('/'):
        if part:
            path.push_back(p.KIID(part))
    path.push_back(p.KIID(comp.findtext('tstamps')))
    fp.SetPath(path)
    board.Add(fp)
    fp.SetPosition(point(*positions[ref]))
    fp.Reference().SetPosition(point(positions[ref][0], positions[ref][1]-2.3))
    fp.Value().SetVisible(False)
    pads[ref] = next(iter(fp.Pads()))
for index, net in enumerate(data.findall('./nets/net'), 1):
    info = p.NETINFO_ITEM(board, net.get('name'), index)
    board.Add(info)
    connected = sorted((node.get('ref') for node in net.findall('node')), key=positions.get)
    for ref in connected:
        pads[ref].SetNet(info)
    def segment(first, last, layer):
        track = p.PCB_TRACK(board)
        track.SetStart(first)
        track.SetEnd(last)
        track.SetNet(info)
        track.SetWidth(p.FromMM(.25))
        track.SetLayer(layer)
        board.Add(track)
    for first, last in zip(connected, connected[1:]):
        if cross and net.get('name') in ('/C', '/Signals/B'):
            x = (positions[first][0] + positions[last][0]) / 2
            center = point(x, positions[first][1])
            segment(pads[first].GetPosition(), center, p.F_Cu)
            segment(center, pads[last].GetPosition(), p.B_Cu)
            via = p.PCB_VIA(board)
            via.SetViaType(p.VIATYPE_THROUGH)
            via.SetLayerPair(p.F_Cu, p.B_Cu)
            via.SetPosition(center)
            via.SetWidth(p.FromMM(.6))
            via.SetDrill(p.FromMM(.3))
            via.SetNet(info)
            board.Add(via)
        else:
            segment(pads[first].GetPosition(), pads[last].GetPosition(), p.F_Cu)
outline = [(50,50),(85,50),(85,76),(50,76)]
for first, last in zip(outline, outline[1:]+outline[:1]):
    edge = p.PCB_SHAPE()
    edge.SetShape(p.SHAPE_T_SEGMENT)
    edge.SetStart(point(*first))
    edge.SetEnd(point(*last))
    edge.SetLayer(p.Edge_Cuts)
    edge.SetWidth(p.FromMM(.05))
    board.Add(edge)
p.SaveBoard(str(directory/'panel.kicad_pcb'), board)
"""


def uid(name):
    return str(uuid5(NAMESPACE_URL, 'eg-rag/kicad-hierarchy/' + name))


def tracks(path, net, kind='segment'):
    text = path.read_text(encoding='utf-8')
    board = parse(text, 'kicad_pcb')
    return [text[item.start:item.end] for item in board.groups(kind)
            if any(field.atom(1) == net for field in item.groups('net'))]


def circuit_fixture(directory, cross=False):
    adapter = KiCad(ROOT)
    font = '(effects (font (size 1.27 1.27)))'
    stock = (adapter.symbols/'Connector.kicad_sym').read_text(encoding='utf-8')
    symbol = next(node for node in parse(stock, 'kicad_symbol_lib').groups('symbol') if node.atom(1) == 'TestPoint')
    identifier = symbol.get(1)
    embedded = stock[symbol.start:identifier.start] + '"Connector:TestPoint"' + stock[identifier.end:symbol.end]
    root = uid('root')
    sheet = uid('sheet')
    page = f"""(sheet (at 40 40) (size 30 20)
      (stroke (width 0.1524) (type default)) (fill (color 0 0 0 0)) (uuid "{sheet}")
      (property "Sheetname" "Signals" (at 40 39 0) {font})
      (property "Sheetfile" "sheets/signals.kicad_sch" (at 40 60 0) {font})
      (instances (project "panel" (path "/{root}" (page "2")))))"""
    (directory/'sheets').mkdir()
    pieces, main_pieces = [], []
    def props(ref, x, y):
        result = []
        for field, value in [('Reference', ref), ('Value', 'TestPoint'), ('Footprint', f'{LIBRARY}:{FOOTPRINT}')]:
            result.append(f'(property "{field}" "{value}" (at {x + 2.54} {y} 0) {font})')
        return ' '.join(result)

    for index, (x, y, end_x, end_y, label) in enumerate([
        (50.8, 63.5, 50.8, 50.8, 'A'), (38.1, 50.8, 38.1, 63.5, 'A'),
        (63.5, 50.8, 50.8, 50.8, None), (76.2, 63.5, 76.2, 50.8, 'B'),
        (88.9, 50.8, 88.9, 63.5, 'B'), (38.1, 81.28, 38.1, 88.9, 'C'),
        (50.8, 81.28, 50.8, 88.9, 'C'),
    ], 1):
        ref = f'TP{index}'
        current = main_pieces if index > 5 else pieces
        instance_path = f'/{root}' if index > 5 else f'/{root}/{sheet}'
        current.append(f'''(symbol (lib_id "Connector:TestPoint") (at {x} {y} 0) (unit 1)
          (in_bom yes) (on_board yes) (dnp no) (uuid "{uid(ref)}") {props(ref, x, y)}
          (pin "1" (uuid "{uid(ref+'.1')}"))
          (instances (project "panel" (path "{instance_path}" (reference "{ref}") (unit 1)))))''')
        current.append(f'(wire (pts (xy {x} {y}) (xy {end_x} {end_y})) (stroke (width 0) (type default)) (uuid "{uid(ref+"wire")}"))')
        if label:
            current.append(f'(label "{label}" (at {end_x} {end_y} 0) {font} (uuid "{uid(ref+"label")}"))')
    main = f"""(kicad_sch (version 20250114) (generator "eg_fixture") (uuid "{root}") (paper "A4")
      (lib_symbols {embedded}) {page} {' '.join(main_pieces)} (sheet_instances (path "/" (page "1"))))"""
    (directory/'panel.kicad_sch').write_text(main, encoding='utf-8')
    child = f'(kicad_sch (version 20250114) (generator "eg_fixture") (uuid "{uid("child")}") (paper "A4") (lib_symbols {embedded})'
    (directory/'sheets/signals.kicad_sch').write_text(child + '\n' + '\n'.join(pieces) + ')', encoding='utf-8')
    (directory/'sym-lib-table').write_text(f'(sym_lib_table (version 7) (lib (name "Connector")(type "KiCad")(uri "{(adapter.symbols/"Connector.kicad_sym").as_posix()}")(options "")(descr "")))', encoding='utf-8')
    (directory/'fp-lib-table').write_text(f'(fp_lib_table (version 7) (lib (name "{LIBRARY}")(type "KiCad")(uri "{(adapter.footprints/(LIBRARY+".pretty")).as_posix()}")(options "")(descr "")))', encoding='utf-8')
    exported = adapter.run(['sch', 'export', 'netlist', '--format', 'kicadxml', '-o', directory/'initial.xml',
                            directory/'panel.kicad_sch'], directory, 'fixture-netlist')
    if exported['exit_code']:
        raise AssertionError(exported['stderr'])
    python = adapter.home/'bin/python.exe'
    subprocess.run([str(python), '-c', PCB_FIXTURE, str(ROOT), str(directory), 'cross' if cross else 'flat'],
                   check=True, capture_output=True,
                   env={**adapter.env, 'PYTHONHOME': str(python.parent), 'PYTHONPATH': '', 'PYTHONNOUSERSITE': '1'})


class HierarchicalKiCadFlow(unittest.TestCase):
    def test_hierarchy_rejects_escaping_paths_and_cycles(self):
        with self.assertRaisesRegex(ValueError, '范围'):
            sheet_tree('root.kicad_sch', lambda _: '(kicad_sch (sheet (property "Sheetfile" "../outside.kicad_sch")))')
        with self.assertRaisesRegex(ValueError, '循环'):
            sheet_tree('root.kicad_sch', lambda _: '(kicad_sch (sheet (property "Sheetfile" "root.kicad_sch")))')

    def test_unexpected_pin_change_blocks_release(self):
        baseline = {'pins': {'TP1.1': '/A', 'TP2.1': '/B'}, 'parts': {}}
        changed = {'pins': {'TP1.1': '/B', 'TP2.1': '/B'}, 'parts': {}}
        result = compare(baseline, changed, [])
        self.assertFalse(result['passed'])
        self.assertEqual(result['unexpected'][0]['pin'], 'TP1.1')

    def test_copper_audit_detects_mutation_of_a_protected_via(self):
        with tempfile.TemporaryDirectory() as temp:
            board = Path(temp)/'board.kicad_pcb'
            changed = Path(temp)/'changed.kicad_pcb'
            board.write_text('(kicad_pcb (via (at 20 30) (drill 0.3) (net "/C")))')
            changed.write_text('(kicad_pcb (via (at 20 31) (drill 0.3) (net "/C")))')
            self.assertFalse(board_route_audit(board, changed, {'/A': {}})['passed'])
            self.assertTrue(board_route_audit(board, changed, {'/C': {}})['selected']['/C']['geometry_changed'])
            changed.write_text('(kicad_pcb (via (uuid "new") (at 20.0 30) (drill 0.30) (net "/C")))')
            self.assertFalse(board_route_audit(board, changed, {'/C': {}})['selected']['/C']['geometry_changed'])
        with self.assertRaisesRegex(ValueError, '钻孔'):
            routing_options({'layer': 'F.Cu', 'width_mm': .2, 'via_diameter_mm': .6, 'via_drill_mm': .6})

    @unittest.skipUnless((ROOT/'tools/kicad/10.0/bin/python.exe').is_file(), 'Requires native KiCad')
    def test_real_hierarchy_edit_reroutes_and_verifies(self):
        self._exercise_hierarchy(cross=False)

    @unittest.skipUnless((ROOT/'tools/kicad/10.0/bin/python.exe').is_file(), 'Requires native KiCad')
    def test_real_hierarchy_cross_layer_reroute_keeps_unselected_via(self):
        self._exercise_hierarchy(cross=True)

    def _exercise_hierarchy(self, cross):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            source = directory/'source'
            source.mkdir()
            circuit_fixture(source, cross)
            config = directory/'fixture.json'
            config.write_text(json.dumps({'vault': 'vault', 'database': 'index.db'}), encoding='utf-8')
            knowledge = Knowledge(config, overrides={'project_id': 'hierarchy', 'project_directory': str(source)})
            store = ImportedProjects(knowledge)
            original = {path: digest(path) for path in source.rglob('*.kicad_*')}

            def call(name, arguments):
                return {'tool_calls': [{'id': name, 'function': {'name': name, 'arguments': json.dumps(arguments)}}]}

            def importer(messages, _):
                if messages[-1]['role'] == 'tool':
                    outcome = json.loads(messages[-1]['content'])
                    self.assertIn('design_id', outcome, json.dumps(outcome, ensure_ascii=True))
                    return {'content': '已完成检查。'}
                return call('import_kicad_project', {'name': '接线板', 'path': 'panel.kicad_sch'})

            first = run_query(knowledge, '把 panel.kicad_sch 导入为 KiCad 工程接线板。',
                              session_id='first', chat=importer)['designs'][0]
            self.assertEqual(first['status'], 'verified', json.dumps(first.get('findings')))

            def editor(messages, config):
                self.assertTrue(config['_kicad_project'])
                if messages[-1]['role'] != 'tool':
                    return call('inspect_kicad_project', {'name': '接线板', 'sheet': 'sheets/signals.kicad_sch'})
                observed = json.loads(messages[-1]['content'])
                if 'wires' not in observed:
                    self.assertIn('design_id', observed, json.dumps(observed, ensure_ascii=True))
                    return {'content': '已完成检查。'}
                old, new = (observed['nets'][ref] for ref in ('TP3.1', 'TP4.1'))
                self.assertIn(uid('TP3wire'), {wire['id'] for wire in observed['wires']})
                operations = [{'op': 'reconnect_wire', 'file': 'sheets/signals.kicad_sch', 'wire_id': uid('TP3wire'),
                               'end': 1, 'x_mm': 76.2, 'y_mm': 50.8, 'pin': 'TP3.1', 'from_net': old, 'to_net': new}]
                operations.extend({'op': 'reroute_net', 'net': net, 'layer': 'F.Cu', 'width_mm': .25} for net in (old, new))
                if cross:
                    operations[-1].update(via_diameter_mm=.6, via_drill_mm=.3)
                return call('edit_kicad_project', {'name': '接线板', 'revision': observed['revision'], 'operations': operations})

            request = '续做 KiCad 工程接线板，把 TP3 从 A 改到 B，并对这两个网络局部重布线。'
            if cross:
                request += 'B 使用跨层布线，过孔外径 0.6 mm，孔径 0.3 mm。'
            second = run_query(knowledge, request,
                               session_id='second', chat=editor)['designs'][0]
            self.assertEqual(second['status'], 'verified', json.dumps({key: second.get(key) for key in ('error','findings','netlist_delta')}, ensure_ascii=True))
            self.assertEqual(second['checks']['erc_exit_code'], 0)
            self.assertEqual(second['pcb']['drc_exit_code'], 0)
            self.assertEqual(second['pcb']['unconnected_count'], 0)
            delta = second['netlist_delta']['changed_pins']
            self.assertEqual([(change['pin'], change['before'], change['after']) for change in delta],
                             [('TP3.1', '/Signals/A', '/Signals/B')])
            self.assertEqual(store.inspect('接线板')['revision'], second['revision'])
            self.assertEqual({path: digest(path) for path in original}, original)
            self.assertTrue(store.file(second['revision'], 'comparison')[0].is_file())
            original_board = store.file(first['revision'], 'pcb')[0]
            routed_board = store.file(second['revision'], 'pcb')[0]
            unchanged = tracks(original_board, '/C')
            self.assertTrue(unchanged)
            self.assertEqual(tracks(routed_board, '/C'), unchanged)
            self.assertTrue(second['route_audit']['unchanged_copper'])
            report = json.loads(store.file(second['revision'], 'comparison')[0].read_text(encoding='utf-8'))
            self.assertEqual(report['changed_pins'], delta)
            self.assertTrue(report['routing']['selected']['/Signals/B']['geometry_changed'])
            if cross:
                vias = tracks(original_board, '/C', 'via')
                self.assertTrue(vias)
                self.assertEqual(tracks(routed_board, '/C', 'via'), vias)
                selected = second['route_audit']['selected']['/Signals/B']
                self.assertEqual(selected['before']['vias'], 1)
                self.assertEqual(selected['after']['vias'], 2)
                self.assertEqual(selected['after']['layers'], ['B.Cu', 'F.Cu'])
                self.assertTrue(all('(size 0.6)' in via and '(drill 0.3)' in via
                                    for via in tracks(routed_board, '/Signals/B', 'via')))

            incorrect = [{'op': 'reconnect_wire', 'file': 'sheets/signals.kicad_sch', 'wire_id': uid('TP3wire'),
                          'end': 1, 'x_mm': 50.8, 'y_mm': 50.8, 'pin': 'TP5.1',
                          'from_net': '/Signals/B', 'to_net': '/Signals/A'}]
            incorrect.extend({'op': 'reroute_net', 'net': net, 'layer': 'F.Cu', 'width_mm': .25}
                             for net in ('/Signals/A', '/Signals/B'))
            rejected = store.edit('接线板', second['revision'], incorrect)
            self.assertEqual(rejected['status'], 'failed')
            self.assertEqual({issue['pin'] for issue in rejected['netlist_delta']['unexpected']}, {'TP3.1', 'TP5.1'})
            self.assertNotIn('route_attempts', rejected)
            self.assertEqual(store.inspect('接线板')['revision'], second['revision'])
