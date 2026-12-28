"""Fixed TMP117 schematic build, actual netlist comparison and ERC gate."""
import csv
import json
import xml.etree.ElementTree as ET
from pathlib import Path

from ..integrations.kicad import KiCad, digest


def write_json(path,value):
    Path(path).write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8')


def validate_spec(spec):
    if spec.get('schema_version')!=1: raise ValueError('Unsupported circuit schema')
    parts={p['ref']:p for p in spec['components']}
    if len(parts)!=len(spec['components']): raise ValueError('Duplicate reference')
    seen=set()
    for name,endpoints in spec['nets'].items():
        if not name or len(endpoints)<2: raise ValueError('Every net needs named endpoints')
        for endpoint in endpoints:
            ref,pin=endpoint.split('.')
            if ref not in parts or pin not in parts[ref]['pins']: raise ValueError('Unknown endpoint '+endpoint)
            if endpoint in seen: raise ValueError('Endpoint on multiple nets '+endpoint)
            seen.add(endpoint)
    for endpoint in spec['no_connect']:
        ref,pin=endpoint.split('.')
        if ref not in parts or pin not in parts[ref]['pins'] or endpoint in seen: raise ValueError('Invalid NC '+endpoint)
        seen.add(endpoint)
    if seen!={p['ref']+'.'+pin for p in parts.values() for pin in p['pins']}: raise ValueError('Unclassified pins')
    if not set(spec['external_power_nets']).issubset(spec['nets']): raise ValueError('Unknown external power net')
    return parts


def compare_netlist(spec,path):
    """Compare actual CAD connectivity, independent of label/wire generation."""
    tree=ET.parse(path).getroot();findings=[]
    actual={}
    for net in tree.findall('./nets/net'):
        endpoints={n.attrib['ref']+'.'+n.attrib['pin'] for n in net.findall('node') if not n.attrib['ref'].startswith('#')}
        if endpoints: actual[net.attrib['name'].removeprefix('/')]=endpoints
    for name,endpoints in spec['nets'].items():
        expected=set(endpoints);observed=actual.pop(name,set())
        if observed!=expected:findings.append({'rule':'NET_MISMATCH','net':name,'missing':sorted(expected-observed),'extra':sorted(observed-expected)})
    for name,endpoints in actual.items():
        # KiCad exports intentional no-connects as separate unconnected nets.
        if endpoints-set(spec['no_connect']):findings.append({'rule':'UNEXPECTED_NET','net':name,'endpoints':sorted(endpoints)})
    components={c.attrib['ref']:c for c in tree.findall('./components/comp') if not c.attrib['ref'].startswith('#')}
    if set(components)!={p['ref'] for p in spec['components']}:findings.append({'rule':'COMPONENT_SET_MISMATCH'})
    for part in spec['components']:
        c=components.get(part['ref'])
        if c is None:continue
        for field in ('value','footprint'):
            if c.findtext(field)!=part[field]:findings.append({'rule':'COMPONENT_ATTRIBUTE','ref':part['ref'],'field':field,'expected':part[field],'actual':c.findtext(field)})
        lib=c.find('libsource')
        if lib is None or lib.attrib.get('lib','')+':'+lib.attrib.get('part','')!=part['symbol']:
            findings.append({'rule':'SYMBOL_BINDING','ref':part['ref']})
    return {'passed':not findings,'findings':findings,'actual_nets':{n.attrib['name']:[dict(x.attrib) for x in n.findall('node')] for n in tree.findall('./nets/net')}}


def generate(spec,kicad,out):
    import kicad_sch_api as ksa
    import sexpdata
    from kicad_sch_api.library.cache import SymbolLibraryCache,set_symbol_cache
    cache=SymbolLibraryCache(kicad.root/'runtime/eda-symbol-cache');cache.discover_libraries();set_symbol_cache(cache)
    sch=ksa.create_schematic(spec['name']);components={};bindings=[]
    def pin_position(component, number):
        # kicad-sch-api 0.5.6 adds library Y directly; KiCad schematic Y
        # points down. This M0 fixture deliberately supports rotation=0 only.
        point=component.get_pin_position(number)
        return (round(point.x,4),round(2*component.position.y-point.y,4))
    for part in spec['components']:
        c=sch.components.add(part['symbol'],part['ref'],part['value'],position=tuple(part['position']),footprint=part['footprint'])
        x,y=part['position']
        if part['ref'].startswith('U'):field_positions=((x+5.08,y-15.24),(x+5.08,y-12.7))
        elif part['ref']=='J1':field_positions=((x+2.54,y-7.62),(x+2.54,y-5.08))
        else:field_positions=((x+2.54,y-1.27),(x+2.54,y+1.27))
        for field,position in zip(('Reference','Value'),field_positions):
            c.set_property_effects(field,{'position':position,'rotation':0,'justify_h':'left'})
        components[part['ref']]=c
        pins={p['number']:p['name'] for p in c.list_pins()}
        if pins!=part['pins']:raise ValueError(f"Library pin map differs from frozen source mapping: {part['ref']}: {pins}")
        lib,fp=part['footprint'].split(':');fp_path=kicad.footprints/(lib+'.pretty')/(fp+'.kicad_mod')
        if not fp_path.is_file():raise ValueError('Missing footprint '+str(fp_path))
        footprint=sexpdata.loads(fp_path.read_text(encoding='utf-8'))
        pads=sorted({str(e[1]) for e in footprint if isinstance(e,list) and e and str(e[0])=='pad' and str(e[1])})
        if not set(pins).issubset(pads):raise ValueError('Symbol pins missing footprint pads: '+part['ref'])
        symbol_path=kicad.symbols/(part['symbol'].split(':')[0]+'.kicad_sym')
        bindings.append({'ref':part['ref'],'symbol':part['symbol'],'pins':pins,'symbol_library_sha256':digest(symbol_path),
                         'footprint':part['footprint'],'footprint_sha256':digest(fp_path),'pad_numbers':pads,
                         'pads_without_symbol_pin':sorted(set(pads)-set(pins))})
    for name,endpoints in spec['nets'].items():
        for endpoint in endpoints:
            ref,pin=endpoint.split('.');c=components[ref];px,py=pin_position(c,pin)
            if ref in spec.get('port_sides',{}):side=spec['port_sides'][ref][pin]
            elif ref=='U1' and 'pin_sides' in spec:side=spec['pin_sides'][pin]
            elif ref=='U1':side={'1':'left','2':'down','3':'right','4':'left','5':'up','6':'left'}[pin]
            elif ref=='J1':side='left'
            else:side='up' if pin=='1' else 'down'
            dx,dy={'left':(-7.62,0),'right':(7.62,0),'up':(0,-7.62),'down':(0,7.62)}[side]
            end=(round(px+dx,4),round(py+dy,4))
            sch.add_wire(start=(px,py),end=end)
            sch.add_label(name,position=end)
    for endpoint in spec['no_connect']:
        ref,pin=endpoint.split('.');sch.no_connects.add(pin_position(components[ref],pin))
    for i,net in enumerate(spec['external_power_nets'],1):
        c=sch.components.add('power:PWR_FLAG',f'#FLG0{i}','PWR_FLAG',position=(22.86,40.64+i*15.24))
        px,py=pin_position(c,'1');end=(px+7.62,py)
        sch.add_wire(start=(px,py),end=end);sch.add_label(net,position=end)
    sch.add_text(spec.get('drawing_title','TMP117 / WSON-6 DRV - M0 fixed connectivity fixture'),position=(101.6,22.86),size=2,bold=True)
    sch.add_text(spec.get('drawing_notes','3.3 V external supply and open-drain host; 100 kHz / assumed 100 pF bus\nR1/R2: 5k pullups; C1: 100nF ceramic; ADD0=GND; ALERT unused\nThermal pad unsoldered for accuracy. No PCB or functional simulation in M0.\nSource: TI SNOSD82D Rev. D, pp.4,6,17,33,35.'),position=(101.6,30.48) if spec.get("ports") else (101.6,134.62),size=1.27)
    sch.save(out/(spec['name']+'.kicad_sch'))
    write_json(out/'parts.lock.json',bindings)
    return bindings


def build(root,spec_path,out,home=None,regenerate=True):
    root=Path(root).resolve();spec_path=Path(spec_path).resolve();out=Path(out).resolve()
    out.mkdir(parents=True,exist_ok=True);reports=out/'reports';reports.mkdir(exist_ok=True)
    # A failed rerun must not expose an earlier success as the latest result.
    for stale in (out/'manifest.json',reports/'validation-summary.json',reports/'erc.json'):
        stale.unlink(missing_ok=True)
    spec=json.loads(spec_path.read_text(encoding='utf-8'));validate_spec(spec)
    sources=[]
    for source in spec['sources']:
        snapshot=root/source['local_snapshot']
        if not snapshot.is_file():raise ValueError('Source snapshot missing')
        sources.append({**source,'sha256':digest(snapshot)})
    kicad=KiCad(root,home)
    import os
    os.environ.update({k:v for k,v in kicad.env.items() if k.startswith('KICAD')})
    environment=kicad.inspect(reports);write_json(reports/'environment.json',environment)
    write_json(out/'circuit.json',spec);write_json(out/'requirements.json',spec['requirements'])
    write_json(out/(spec['name']+'.kicad_pro'),{'meta':{'version':1,'filename':spec['name']+'.kicad_pro'},
        'erc':{'erc_exclusions':[],'rule_severities':{'single_global_label':'warning','four_way_junction':'warning','footprint_filter':'error'}}})
    symbol_libraries={p['symbol'].split(':')[0] for p in spec['components']}|{'power'}
    footprint_libraries={p['footprint'].split(':')[0] for p in spec['components']}
    def table(kind,names,base,suffix):
        entries=['('+kind+'_lib_table','  (version 7)']
        entries += [f'  (lib (name "{n}")(type "KiCad")(uri "{(base/(n+suffix)).as_posix()}")(options "")(descr ""))' for n in sorted(names)]
        return '\n'.join(entries+[')'])
    (out/'sym-lib-table').write_text(table('sym',symbol_libraries,kicad.symbols,'.kicad_sym'),encoding='utf-8')
    (out/'fp-lib-table').write_text(table('fp',footprint_libraries,kicad.footprints,'.pretty'),encoding='utf-8')
    if regenerate:generate(spec,kicad,out)
    sch=out/(spec['name']+'.kicad_sch');netlist=out/'netlist.xml'
    result=kicad.run(['sch','export','netlist','--format','kicadxml','-o',netlist,sch],reports,'export-netlist')
    if result['exit_code']:raise RuntimeError('KiCad netlist export failed; see reports/export-netlist.json')
    comparison=compare_netlist(spec,netlist);write_json(reports/'netlist-comparison.json',comparison)
    erc=kicad.run(['sch','erc','--format','json','--severity-all','--exit-code-violations','-o',reports/'erc.json',sch],reports,'erc-command')
    erc_data=json.loads((reports/'erc.json').read_text(encoding='utf-8')) if (reports/'erc.json').exists() else {}
    violations=[v for sheet in erc_data.get('sheets',[]) for v in sheet.get('violations',[])]
    for fmt in ('svg','pdf'):
        destination=out/'schematic.pdf' if fmt=='pdf' else str(out/'rendered-svg')+'/'
        result=kicad.run(['sch','export',fmt,'-o',destination,sch],reports,'export-'+fmt)
        if result['exit_code']:raise RuntimeError('KiCad rendering failed: '+fmt)
    with (out/'bom.csv').open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.writer(f);writer.writerow(['Reference','Value','Symbol','Footprint'])
        for p in spec['components']:writer.writerow([p['ref'],p['value'],p['symbol'],p['footprint']])
    checks={'scope':'M0 fixed fixture: library binding, netlist and ERC only','netlist_passed':comparison['passed'],
            'erc_exit_code':erc['exit_code'],'erc_violations':violations,'passed':comparison['passed'] and erc['exit_code']==0 and not violations,
            'erc_ignored_checks':erc_data.get('ignored_checks',[]),'erc_exclusions':[],
            'not_validated':['PCB layout/routing','functional simulation','physical sensor performance','manufacturing readiness']}
    write_json(reports/'validation-summary.json',checks)
    write_json(out/'manifest.json',{'environment':environment,'sources':sources,'input_sha256':digest(spec_path),
               'artifacts':{p.relative_to(out).as_posix():digest(p) for p in sorted(out.rglob('*')) if p.is_file() and p.name!='manifest.json'}})
    return checks
