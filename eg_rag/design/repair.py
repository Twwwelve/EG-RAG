"""Bounded repairs for generated pin stubs and intentional NC markers."""
import copy
import re
from uuid import uuid4


def repair_schematic(path, spec, comparison, erc):
    import sexpdata as sx
    S=sx.Symbol
    data=sx.loads(path.read_text(encoding='utf-8'))
    def head(e,name):return isinstance(e,list) and e and str(e[0])==name
    def child(e,name):return next((v for v in e if head(v,name)),None)
    def xy(e):return (round(float(e[1]),4),round(float(e[2]),4))
    library=child(data,'lib_symbols');symbols={e[1]:e for e in library[1:] if head(e,'symbol')}
    pins={}
    for item in data:
        if not head(item,'symbol'):continue
        ref=next((e[2] for e in item if head(e,'property') and e[1]=='Reference'),None)
        if not ref or ref.startswith('#'):continue
        at=child(item,'at')
        if len(at)>3 and at[3]!=0:raise ValueError('Repair only supports unrotated generated symbols')
        x,y=xy(at);lib=symbols[child(item,'lib_id')[1]]
        for block in lib:
            if not head(block,'symbol'):continue
            for pin in block:
                if head(pin,'pin'):
                    px,py=xy(child(pin,'at'));number=child(pin,'number')[1]
                    pins[ref+'.'+number]=(round(x+px,4),round(y-py,4))
    expected={endpoint:net for net,ends in spec['nets'].items() for endpoint in ends}
    nc=set(spec['no_connect']);affected=set();actions=[]
    for finding in comparison.get('findings',[]):
        if finding['rule']=='NET_MISMATCH':affected.update(finding['missing']+finding['extra'])
        elif finding['rule']=='UNEXPECTED_NET':affected.update(finding['endpoints'])
        else:return {'changed':False,'reason':'Unsupported netlist finding: '+finding['rule']}
    allowed={'pin_not_connected','unconnected_wire_endpoint','no_connect_dangling','multiple_net_names','pin_to_pin','power_pin_not_driven'}
    for sheet in erc.get('sheets',[]):
        for finding in sheet.get('violations',[]):
            if finding['type'] not in allowed:return {'changed':False,'reason':'Unsupported ERC finding: '+finding['type']}
            for item in finding.get('items',[]):
                match=re.search(r'Symbol (\S+) Pin (\S+)',item['description'])
                if match:affected.add(match[1]+'.'+match[2])
    affected &= set(expected)|nc
    # NC dangling markers can result from a marker being moved away from its pin.
    valid_nc_positions={pins[e] for e in nc}
    before=len(data)
    data=[e for e in data if not head(e,'no_connect') or xy(child(e,'at')) in valid_nc_positions]
    if len(data)!=before:actions.append({'rule':'REMOVE_DANGLING_NC'})
    for endpoint in sorted(affected):
        if endpoint not in pins:continue
        position=pins[endpoint];other_ends=set();remove=[]
        for e in data:
            if not head(e,'wire'):continue
            pts=child(e,'pts');points=[xy(p) for p in pts[1:]]
            if position in points:other_ends.update(points);remove.append(e)
        data=[e for e in data if e not in remove and not (head(e,'label') and xy(child(e,'at')) in other_ends)]
        if endpoint in nc:
            if not any(head(e,'no_connect') and xy(child(e,'at'))==position for e in data):
                data.append([S('no_connect'),[S('at'),*position],[S('uuid'),str(uuid4())]])
                actions.append({'rule':'RESTORE_INTENTIONAL_NC','endpoint':endpoint})
            continue
        data=[e for e in data if not (head(e,'no_connect') and xy(child(e,'at'))==position)]
        ref,pin=endpoint.split('.')
        if ref=='U1':side={'1':(-7.62,0),'2':(0,7.62),'3':(7.62,0),'4':(-7.62,0),'5':(0,-7.62),'6':(-7.62,0)}[pin]
        elif ref=='J1':side=(-7.62,0)
        else:side=(0,-7.62) if pin=='1' else (0,7.62)
        end=tuple(round(p+d,4) for p,d in zip(position,side))
        data.append([S('wire'),[S('pts'),[S('xy'),*position],[S('xy'),*end]],
                     [S('stroke'),[S('width'),0],[S('type'),S('default')]],[S('uuid'),str(uuid4())]])
        label=next((copy.deepcopy(e) for e in data if head(e,'label')),None)
        if label is None:raise ValueError('No valid label template for repair')
        label[1]=expected[endpoint];child(label,'at')[1:3]=end;child(label,'uuid')[1]=str(uuid4())
        data.append(label);actions.append({'rule':'RESTORE_PIN_NET','endpoint':endpoint,'net':expected[endpoint]})
    if actions:path.write_text(sx.dumps(data),encoding='utf-8')
    return {'changed':bool(actions),'actions':actions,'reason':None if actions else 'No supported repair for remaining findings'}
