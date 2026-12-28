"""Local PCB toolchain: constrained placement, offline autoroute, parity and DRC."""
import json
import math
import os
import subprocess
import time
import xml.etree.ElementTree as ET
from pathlib import Path

from ..integrations.kicad import KiCad, digest
from .m0 import write_json


def preview_bytes(content):
    """Adapt pale KiCad silk/edge colors for the UI's white canvas only."""
    tree = ET.fromstring(content)
    colors = {'#F2EDA1': '#485945', '#D0D2CD': '#68766C'}
    for node in tree.iter():
        for name in ('style', 'fill', 'stroke'):
            value = node.get(name)
            if value:
                for original, readable in colors.items():
                    value = value.replace(original, readable)
                node.set(name, value)
    return ET.tostring(tree, encoding='utf-8', xml_declaration=True)


def board_options(options):
    if not isinstance(options,dict) or set(options)-{'width_mm','height_mm'}:raise ValueError('当前支持双层矩形 PCB，只接受宽度和高度。')
    result={'width_mm':32,'height_mm':24,**options}
    for name,minimum in [('width_mm',28),('height_mm',24)]:
        value=result[name]
        if type(value) not in (int,float) or not math.isfinite(value) or not minimum<=value<=60:
            raise ValueError(f'{name} 必须为 {minimum}–60 mm 的有限数值。')
    return result


def compare_board(netlist, inventory):
    """Independent comparison of *actual* board pads against KiCad XML export."""
    tree=ET.parse(netlist).getroot();findings=[];expected={};nc={}
    for net in tree.findall('./nets/net'):
        name=net.attrib['name']
        for node in net.findall('node'):
            if node.attrib['ref'].startswith('#'):continue
            endpoint=node.attrib['ref']+'.'+node.attrib['pin']
            if name.startswith('unconnected-'):nc[endpoint]=name.replace('/','{slash}')
            else:expected[endpoint]=name
    actual={};parts={c['ref']:c for c in inventory['components']}
    reference_parts={c.attrib['ref']:c for c in tree.findall('./components/comp') if not c.attrib['ref'].startswith('#')}
    if set(parts)!=set(reference_parts):findings.append({'rule':'PCB_COMPONENT_SET'})
    for ref,part in parts.items():
        baseline=reference_parts.get(ref)
        if baseline is not None:
            for field in ('value','footprint'):
                if part[field]!=baseline.findtext(field):findings.append({'rule':'PCB_COMPONENT_ATTRIBUTE','ref':ref,'field':field})
        for pad in part['pads']:
            endpoint=ref+'.'+pad['number']
            if endpoint in actual:findings.append({'rule':'DUPLICATE_PAD','endpoint':endpoint})
            actual[endpoint]=pad['net']
    for endpoint,net in expected.items():
        if actual.get(endpoint)!=net:findings.append({'rule':'PCB_PAD_NET','endpoint':endpoint,'expected':net,'actual':actual.get(endpoint)})
    for endpoint,net in actual.items():
        if endpoint not in expected and endpoint not in nc and net:findings.append({'rule':'UNEXPECTED_PAD_NET','endpoint':endpoint,'net':net})
    for endpoint,net in nc.items():
        if actual.get(endpoint)!=net:findings.append({'rule':'NC_PAD_NET','endpoint':endpoint,'expected':net,'actual':actual.get(endpoint)})
    if inventory.get('copper_layers')!=2:findings.append({'rule':'PCB_LAYER_COUNT'})
    if inventory.get('thickness_mm',1.6)!=1.6:findings.append({'rule':'PCB_THICKNESS'})
    if parts.get('U1',{}).get('paste_only_pad_count',0):findings.append({'rule':'THERMAL_EP_PASTE'})
    return {'passed':not findings,'findings':findings,'component_count':len(parts),'connected_pad_count':len(expected)}


def build_board(root,directory,options):
    root=Path(root).resolve();directory=Path(directory).resolve();reports=directory/'reports';reports.mkdir(exist_ok=True)
    options=board_options(options);write_json(directory/'pcb-options.json',options)
    for stale in ['reports/drc.json','reports/pcb-validation.json','reports/pcb-netlist-comparison.json','pcb-top.svg','pcb-bottom.svg','routing.ses']:
        (directory/stale).unlink(missing_ok=True)
    started=time.monotonic();adapter=KiCad(root)
    lock=json.loads((root/'tools/pcb-toolchain.json').read_text())
    python=root/lock['python'];router=root/lock['router']
    if not python.is_file() or not router.is_file():raise ValueError('缺少 PCB 工具链，请先准备本机 KiCad Python 与 Freerouting。')
    if digest(router)!=lock['router_sha256']:raise ValueError('布线器与已核验的版本哈希不一致。')
    env={**adapter.env,'PYTHONHOME':str(python.parent),'PYTHONPATH':'','PYTHONNOUSERSITE':'1'}
    def run(command,name,environment=None,timeout=180):
        result=subprocess.run(list(map(str,command)),cwd=directory,env=environment or adapter.env,capture_output=True,timeout=timeout)
        record={'command':list(map(str,command)),'exit_code':result.returncode,
            'stdout':result.stdout.decode('utf-8',errors='replace'),'stderr':result.stderr.decode('utf-8',errors='replace')}
        write_json(reports/(name+'.json'),record)
        if result.returncode:
            stage = {'pcb-placement-command':'KiCad 布局与 DSN 导出',
                     'autorouter-command':'自动布线', 'pcb-import-command':'KiCad 布线回读'}[name]
            raise ValueError(f'{stage}失败，退出码 {result.returncode}。详见 reports/{name}.json。')
        return record
    worker=root/'scripts/pcb_worker.py'
    project_path=next(directory.glob('*.kicad_pro'));project=json.loads(project_path.read_text(encoding='utf-8'))
    board=project.setdefault('board',{}).setdefault('design_settings',{})
    board['rules']={**board.get('rules',{}),'min_clearance':.2,'min_track_width':.2,'min_via_diameter':.6,
                    'min_through_hole_diameter':.3,'min_copper_edge_clearance':.5,'min_hole_clearance':.25}
    circuit=json.loads((directory/'circuit.json').read_text(encoding='utf8'))
    from .device_library import board_clearance
    if board_clearance(circuit['components'])==.15:
        board['rules']['min_clearance']=.15
        project.setdefault('net_settings',{})['classes']=[{'name':'Default','clearance':.15,'track_width':.2,'via_diameter':.6,'via_drill':.3}]
    board['drc_exclusions']=[]
    write_json(project_path,project)
    run([python,worker,'place','--root',root,'--directory',directory],'pcb-placement-command',env)
    user_data=root/'runtime/pcb-router-state'/directory.name;user_data.mkdir(parents=True,exist_ok=True)
    run([router,'-de',str(directory/'routing.dsn')+'+'+str(project_path),'-do',directory/'routing.ses',
        '-mp','20','-mt','2','-l','en','--gui.enabled=false','--api_server.enabled=false',
        '--usage_and_diagnostic_data.disable_analytics=true','--router.optimizer.enabled=false',
        '--router.neck_width_um=200','--user_data_path='+str(user_data)],'autorouter-command')
    session=directory/'routing.ses'
    if not session.is_file() or session.stat().st_size==0:raise ValueError('布线器未生成有效 SES，不能宣称布线完成。')
    run([python,worker,'import','--root',root,'--directory',directory],'pcb-import-command',env)
    inventory=json.loads((reports/'pcb-inventory.json').read_text(encoding='utf-8'))
    parity=compare_board(directory/'netlist.xml',inventory);write_json(reports/'pcb-netlist-comparison.json',parity)
    pcb_file=project_path.with_suffix('.kicad_pcb')
    drc=adapter.run(['pcb','drc','--format','json','--severity-all','--exit-code-violations','--schematic-parity',
                     '-o',reports/'drc.json',pcb_file],reports,'drc-command')
    raw=json.loads((reports/'drc.json').read_text(encoding='utf-8'))
    violations=raw.get('violations',[]);unconnected=raw.get('unconnected_items',[]);schematic=raw.get('schematic_parity',[])
    placement=json.loads((reports/'placement.json').read_text(encoding='utf-8'))
    passed=parity['passed'] and placement['passed'] and drc['exit_code']==0 and not (violations or unconnected or schematic)
    summary={'passed':passed,'placement_passed':placement['passed'],'pad_netlist_passed':parity['passed'],
        'drc_exit_code':drc['exit_code'],'drc_errors':sum(v.get('severity')=='error' for v in violations),
        'drc_warnings':sum(v.get('severity')=='warning' for v in violations),'unconnected_count':len(unconnected),
        'schematic_parity_count':len(schematic),'violations':violations,'ignored_checks':raw.get('ignored_checks',[]),
        'drc_exclusions':[],'board':{'width_mm':options['width_mm'],'height_mm':options['height_mm'],'layers':2,'thickness_mm':inventory['thickness_mm']},
        'tracks':inventory['tracks'],'vias':inventory['vias'],'elapsed_seconds':round(time.monotonic()-started,2),
        'bypass_pad_distance_mm':placement['bypass_pad_distance_mm'],
        'toolchain':{**lock,'python_sha256':digest(python)},
        'not_validated':['EMC / thermal performance','Manufacturing and assembly acceptance','Hardware functional verification']}
    write_json(reports/'pcb-validation.json',summary)
    for side,layers in [('top','F.Cu,F.SilkS,Edge.Cuts'),('bottom','B.Cu,B.SilkS,Edge.Cuts')]:
        command=['pcb','export','svg','--mode-single','--layers',layers,'--fit-page-to-board','--page-size-mode','2',
                 '--exclude-drawing-sheet','-o',directory/('pcb-'+side+'.svg')]
        if side=='bottom':command.append('--mirror')
        result=adapter.run([*command,pcb_file],reports,'pcb-preview-'+side)
        if result['exit_code']:raise ValueError('PCB 预览导出失败：'+side)
    return summary
