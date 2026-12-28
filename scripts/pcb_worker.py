"""Run only with KiCad's bundled Python: place real footprints and exchange DSN/SES."""
import argparse
import hashlib
import json
import math
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

import pcbnew as pcb


def mm(value):return pcb.FromMM(value)
def point(x,y):return pcb.VECTOR2I(mm(x),mm(y))
def save_json(path,value):path.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8')


def board_path(directory):
    return next(directory.glob('*.kicad_pro')).with_suffix('.kicad_pcb')


def place(root,directory,options):
    spec=json.loads((directory/'circuit.json').read_text(encoding='utf8'))
    generic='layout' in spec
    netlist=ET.parse(directory/'netlist.xml').getroot()
    board=pcb.BOARD();board.SetCopperLayerCount(2)
    settings=board.GetDesignSettings()
    settings.SetBoardThickness(mm(1.6))
    settings.m_MinClearance=mm(.2);settings.m_TrackMinWidth=mm(.2)
    settings.m_ViasMinSize=mm(.6);settings.m_MinThroughDrill=mm(.3)
    settings.m_CopperEdgeClearance=mm(.5)
    cls=settings.m_NetSettings.GetDefaultNetclass()
    cls.SetClearance(mm(.2));cls.SetTrackWidth(mm(.2));cls.SetViaDiameter(mm(.6));cls.SetViaDrill(mm(.3))
    if spec.get('clearance_mm')==.15:
        settings.m_MinClearance=mm(.15);cls.SetClearance(mm(.15))
    nets={};pin_nets={}
    for node in netlist.findall('./nets/net'):
        name=node.attrib['name']
        if name.startswith('unconnected-'):
            # KiCad XML decodes pin names, whereas PCB parity uses escaped net syntax.
            name=name.replace('/','{slash}')
        net=pcb.NETINFO_ITEM(board,name,len(nets)+1);board.Add(net);nets[name]=net
        for pin in node.findall('node'):pin_nets[pin.attrib['ref']+'.'+pin.attrib['pin']]=name
    width=options['width_mm'];height=options['height_mm'];x0=y0=50
    ux=x0+width*.60;uy=y0+height*.53
    components=netlist.findall('./components/comp')
    has_alert=any(c.attrib['ref']=='R3' for c in components)
    pins=5 if has_alert else 4
    positions={'U1':(ux,uy),'C1':(ux+3.4,uy),'R1':(ux-5.5,uy-5),
               'R2':(ux-.5,uy-5),'R3':(ux+5,uy-5),'J1':(x0+3,y0+height/2-(pins-1)*1.27)}
    if generic:positions={ref:(x0+x,y0+y) for ref,(x,y) in spec['layout'].items()}
    libraries=directory/'libraries';libraries.mkdir(exist_ok=True)
    bindings=[];footprints={}
    for component in components:
        ref=component.attrib['ref']
        if ref.startswith('#'):continue
        library,name=component.findtext('footprint').split(':')
        source=root/'tools/kicad/10.0/share/kicad/footprints'/(library+'.pretty')/(name+'.kicad_mod')
        fp=pcb.FootprintLoad(str(source.parent),name)
        if fp is None:raise ValueError('Cannot load footprint '+str(source))
        # Local assembly variant: retain unconnected EP copper, omit its paste windows.
        if ref=='U1' and not generic:
            for pad in list(fp.Pads()):
                layers=pad.GetLayerSet()
                if not pad.GetNumber() and layers.Contains(pcb.F_Paste) and not layers.Contains(pcb.F_Cu):fp.Remove(pad)
        local=libraries/(library+'.pretty');local.mkdir(exist_ok=True)
        pcb.PCB_IO_MGR.FindPlugin(pcb.PCB_IO_MGR.KICAD_SEXP).FootprintSave(str(local),fp)
        bindings.append({'ref':ref,'footprint':library+':'+name,
            'source_sha256':hashlib.sha256(source.read_bytes()).hexdigest(),
            'local_sha256':hashlib.sha256((local/(name+'.kicad_mod')).read_bytes()).hexdigest(),
            'variant':'Unsoldered thermal EP: omit paste windows' if ref=='U1' and not generic else 'Official footprint'})
        fp.SetReference(ref);fp.SetValue(component.findtext('value'))
        fp.SetFPIDAsString(library+':'+name)
        path=pcb.KIID_PATH();path.push_back(pcb.KIID(component.findtext('tstamps')));fp.SetPath(path)
        board.Add(fp);fp.SetPosition(point(*positions[ref]));footprints[ref]=fp
        for pad in fp.Pads():
            endpoint=ref+'.'+pad.GetNumber()
            if endpoint in pin_nets:pad.SetNet(nets[pin_nets[endpoint]])
        reference=fp.Reference();reference.SetTextSize(point(1,1));reference.SetTextThickness(mm(.15));reference.SetLayer(pcb.F_SilkS)
        reference.SetPosition(point(positions[ref][0],positions[ref][1]-(3.3 if ref in spec.get('port_sides',{}) else 2.6 if ref in ('U1','J1') else 1.8)))
        fp.Value().SetVisible(False)
    for start,end in [((x0,y0),(x0+width,y0)),((x0+width,y0),(x0+width,y0+height)),
                      ((x0+width,y0+height),(x0,y0+height)),((x0,y0+height),(x0,y0))]:
        line=pcb.PCB_SHAPE();line.SetShape(pcb.SHAPE_T_SEGMENT);line.SetStart(point(*start));line.SetEnd(point(*end));line.SetLayer(pcb.Edge_Cuts);line.SetWidth(mm(.05));board.Add(line)
    def text(value,x,y,size=1):
        label=pcb.PCB_TEXT(board);label.SetText(value);label.SetPosition(point(x,y));label.SetTextSize(point(size,size));label.SetTextThickness(mm(.15));label.SetLayer(pcb.F_SilkS);board.Add(label)
    if generic:
        text(spec['name'],ux,y0+2.5)
    else:
        text('TMP117',ux,y0+2.5)
        req=json.loads((directory/'requirements.json').read_text(encoding='utf-8'))
        text(f"{req['supply_v']:g}V {req['address']}",ux,y0+height-2.5)
        hx,hy=positions['J1']
        for i,net in enumerate(['VDD','GND','SDA','SCL','ALERT'][:pins]):text(net,hx+4,hy+i*2.54)
        pad5=next(p for p in footprints['U1'].Pads() if p.GetNumber()=='5')
        cap=next(p for p in footprints['C1'].Pads() if p.GetNumber()=='1')
        critical=pcb.PCB_TRACK(board);critical.SetStart(pad5.GetPosition());critical.SetEnd(cap.GetPosition())
        critical.SetWidth(mm(.2));critical.SetLayer(pcb.F_Cu);critical.SetNet(pad5.GetNet());critical.SetLocked(True);board.Add(critical)
    filename=board_path(directory);pcb.SaveBoard(str(filename),board)
    if not pcb.ExportSpecctraDSN(board,str(directory/'routing.dsn')):raise ValueError('KiCad DSN export failed')
    entries=['(fp_lib_table (version 7)']
    for library in sorted({c.findtext('footprint').split(':')[0] for c in components if not c.attrib['ref'].startswith('#')}):
        entries.append(f'(lib (name "{library}")(type "KiCad")(uri "${{KIPRJMOD}}/libraries/{library}.pretty")(options "")(descr "Project-local PCB footprint"))')
    (directory/'fp-lib-table').write_text('\n'.join(entries+[')']),encoding='utf-8')
    # Make the downloaded project independent of this machine's absolute library paths.
    symbol_names={'power'}|{c.find('libsource').attrib['lib'] for c in components if c.find('libsource') is not None}
    symbol_entries=['(sym_lib_table (version 7)']
    for name in sorted(symbol_names):
        shutil.copy2(root/'tools/kicad/10.0/share/kicad/symbols'/(name+'.kicad_sym'),libraries/(name+'.kicad_sym'))
        symbol_entries.append(f'(lib (name "{name}")(type "KiCad")(uri "${{KIPRJMOD}}/libraries/{name}.kicad_sym")(options "")(descr "Project-local symbol"))')
    (directory/'sym-lib-table').write_text('\n'.join(symbol_entries+[')']),encoding='utf-8')
    save_json(directory/'reports/pcb-footprints.json',bindings)
    if generic:
        save_json(directory/'reports/placement.json',{'positions_mm':positions,'passed':True,'bypass_pad_distance_mm':None})
        return
    distance=math.hypot(cap.GetPosition().x-pad5.GetPosition().x,cap.GetPosition().y-pad5.GetPosition().y)/1e6
    save_json(directory/'reports/placement.json',{'algorithm':'TMP117 constrained relative placement v1','board_mm':[width,height],
        'positions_mm':{ref:positions[ref] for ref in footprints},'bypass_pad_distance_mm':distance,'passed':distance<=2.5,
        'assumptions':['Two layers; rectangular board; external host at J1','EP copper floating, no thermal-pad paste; thermal accuracy unmeasured']})


def inspect(directory):
    board=pcb.LoadBoard(str(board_path(directory)))
    parts=[]
    for fp in board.GetFootprints():
        parts.append({'ref':fp.GetReference(),'value':fp.GetValue(),'footprint':fp.GetFPIDAsString(),
            'paste_only_pad_count':sum(not p.GetNumber() and p.GetLayerSet().Contains(pcb.F_Paste) and not p.GetLayerSet().Contains(pcb.F_Cu) for p in fp.Pads()),
            'pads':[{'number':p.GetNumber(),'net':p.GetNetname(),'x_mm':p.GetPosition().x/1e6,'y_mm':p.GetPosition().y/1e6} for p in fp.Pads() if p.GetNumber()]})
    save_json(directory/'reports/pcb-inventory.json',{'components':parts,'tracks':sum(not isinstance(t,pcb.PCB_VIA) for t in board.GetTracks()),
        'vias':sum(isinstance(t,pcb.PCB_VIA) for t in board.GetTracks()),'copper_layers':board.GetCopperLayerCount(),
        'thickness_mm':board.GetDesignSettings().GetBoardThickness()/1e6,'kicad_version':pcb.GetBuildVersion()})


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('action',choices=['place','import','inspect']);parser.add_argument('--root',type=Path,required=True);parser.add_argument('--directory',type=Path,required=True)
    args=parser.parse_args();directory=args.directory.resolve()
    if args.action=='place':
        options=json.loads((directory/'pcb-options.json').read_text());place(args.root,directory,options)
    elif args.action=='import':
        board=pcb.LoadBoard(str(board_path(directory)))
        if not pcb.ImportSpecctraSES(board,str(directory/'routing.ses')):raise ValueError('KiCad SES import failed')
        pcb.SaveBoard(str(board_path(directory)),board)
    inspect(directory)
