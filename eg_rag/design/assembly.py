"""Compile a role graph into one KiCad schematic, board and independent named ports."""
from collections import defaultdict
from itertools import permutations
from .device_library import MODULES, PASSIVES, board_clearance
from .m0 import validate_spec


def numbered(items):
    return {str(i):v for i,v in enumerate(items,1)}


def resolve(role, part, bindings=None):
    if bindings and role in bindings:
        from .catalog import card
        item = bindings[role]
        if item['role']!=role or item['part']!=part:
            raise ValueError('候选与工程型号不符')
        return card(item)
    return next(card for card in MODULES[role] if card.part==part)


def place_clusters(positions, clusters, nets, alternative):
    """Enumerate the small assignment problem. Each IC travels with its local passives."""
    refs=list(clusters)
    sites=[(16,12),(37,12),(16,29),(37,29)]
    def candidate(order):
        placed=positions.copy()
        for ref,(x,y) in zip(refs,order):
            for k in clusters[ref]:
                placed[k]=(x+positions[k][0]-positions[ref][0],y+positions[k][1]-positions[ref][1])
        cost=0
        for name,pins in nets.items():
            if name in ('GND','VDD'):
                continue
            xy=[placed[pin.split('.')[0]] for pin in pins]
            weight=3 if name in ('SIGNAL','BUFFER','FB') else 1
            cost+=weight*sum(max(axis)-min(axis) for axis in zip(*xy))
        return cost,placed
    choices=sorted((candidate(order) for order in permutations(sites,len(refs))),key=lambda item:item[0])
    return choices[alternative]


def compose(goal, modules, straps, pullup, rail, layout=0, bindings=None):
    parts, positions, nets, nc, sides, ports = [], {}, defaultdict(list), [], {}, {}
    counts = defaultdict(int)
    clusters = {}
    bus = any(role in modules for role in ('sample','temperature'))
    analog = 'sample' in modules or 'amplify' in modules
    header = ['VIN' if 'regulate' in modules else 'VDD','GND']
    if bus:
        header.extend(['SDA','SCL'])
    if analog:
        header.append('SIGNAL')
    if 'amplify' in modules and 'sample' not in modules:
        header.append('OUT')
    if 'regulate' in modules:
        header.append('VDD')
    count = len(header)
    parts.append(dict(ref='J1',value='_'.join(header),symbol=f'Connector_Generic:Conn_01x{count:02}',
        footprint=f'Connector_PinHeader_2.54mm:PinHeader_1x{count:02}_P2.54mm_Vertical',
        pins=numbered([f'Pin_{i+1}' for i in range(count)]),position=(33.02,119.38)))
    positions['J1']=(4,13)
    for n,name in enumerate(header,1):
        nets[name].append('J1.'+str(n))

    def add(prefix,card,value,point,xy,wiring):
        counts[prefix]+=1
        ref=prefix+str(counts[prefix])
        parts.append(dict(ref=ref,value=value,symbol=card.symbol,footprint=card.footprint,
                          pins=numbered(card.labels),position=point))
        positions[ref]=xy
        if prefix=='U':
            sides[ref]=numbered(card.sides)
        for pin,net in enumerate(card.connect(**wiring),1):
            address=ref+'.'+str(pin)
            if net=='NC':
                nc.append(address)
            else:
                nets[net].append(address)
        return ref

    for i,(role,part) in enumerate(modules.items()):
        card=resolve(role,part,bindings)
        col,row=i%2,i//2
        x,y=round(73.66+col*101.6,2),round(63.5+row*76.2,2)
        bx,by=16+21*col,12+17*row
        wires=dict(gnd='GND')
        extras=[]
        if role=='regulate':
            wires.update(vin='VIN',enable='VIN',out='VDD',nc='NC')
            extras=[('C','2.2uF','VIN','GND',-4,0),('C','2.2uF','VDD','GND',4,0)]
        else:
            wires.update(vdd='VDD')
            extras=[('C','100nF','VDD','GND',5.5 if len(card.pins)>6 else 4,0)]
        if role=='amplify':
            target='BUFFER' if 'sample' in modules else 'OUT'
            wires.update(plus='SIGNAL',out=target,minus='FB' if goal['gain']!=1 else target)
            if goal['gain']!=1:
                extras.extend([('R','10k','FB','GND',-3,5),
                               ('R',f"{10*(goal['gain']-1):g}k",target,'FB',2,5)])
        if role in ('sample','temperature'):
            wires.update(sda='SDA',scl='SCL',alert='NC',address=straps[role])
        if role=='sample':
            for pin,_,_ in card.pins:
                if pin.startswith('ain'):
                    wires[pin]='GND'
            wires['ain0']='BUFFER' if 'amplify' in modules else 'SIGNAL'
        ref=add('U',card,part,(x,y),(bx,by),wires)
        clusters[ref]=[ref]
        ports[ref]=dict(role=role,pins={k:ref+'.'+str(n) for n,(k,_,_) in enumerate(card.pins,1)})
        for j,(prefix,value,a,b,dx,dy) in enumerate(extras):
            clusters[ref].append(add(prefix,PASSIVES[prefix],value,
                (round(x+25.4+15.24*j,2),y),(bx+dx,by+dy),dict(a=a,b=b)))
    if bus:
        for i,net in enumerate(('SDA','SCL')):
            add('R',PASSIVES['R'],str(pullup),(round(245.11+i*19.05,2),63.5),
                (8+i*4,21 if not layout else 20),dict(a='VDD',b=net))
    cost,positions=place_clusters(positions,clusters,nets,layout)
    spec=dict(schema_version=1,name='Acquisition',drawing_title='Acquisition / '+', '.join(modules),
              placement=dict(method='weighted HPWL',score=cost,choice=layout,clusters=clusters),
              drawing_notes='J1: '+' / '.join(header),components=parts,layout=positions,
              nets=dict(nets),no_connect=nc,port_sides=sides,ports=ports,board=dict(width_mm=50,height_mm=40),
              external_power_nets=[header[0],'GND'],clearance_mm=board_clearance(parts),
              requirements=goal,calculations=dict(output_v=rail,**({'pullup_ohms':pullup} if bus else {})),
              sources=[dict(url=resolve(role,part,bindings).source,local_snapshot='docs/multi-device.md')
                       for role,part in modules.items()])
    validate_spec(spec)
    return spec
