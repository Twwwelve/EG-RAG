"""Editable LCEDA Standard schematic, generated locally from a verified circuit."""
from itertools import count
import json
from ..design.m0 import validate_spec


def render(spec):
    parts = validate_spec(spec)
    nets = {p:n for n,pins in spec['nets'].items() for p in pins}
    shapes = []
    ids = count(1)

    def uid():
        return 'gge'+str(next(ids))

    ordered = sorted(parts.values(), key=lambda p: p['ref'][0] not in 'UJ')
    for i,p in enumerate(ordered):
        x,y = 180 + 350*(i%4), 140 + 215*(i//4)
        ref, value = p['ref'],p['value']
        half = (len(p['pins'])+1)//2
        h = max(20,half*10+5)
        meta = chr(96).join(['package','', 'nameAlias','Value','spicePre',ref[0],
                            'spiceSymbolName',value,'KiCad footprint',p['footprint']])
        lib = [f'LIB~{x}~{y}~{meta}~~0~{uid()}~~~0~~yes~yes']
        for typ,label,oy in [('P',ref,-h-24),('N',value,-h-10)]:
            lib.append(f'T~{typ}~{x-65}~{y+oy}~0~#000080~Arial~9pt~~~~comment~{label}~1~start~{uid()}~0~')
        lib.append(f'R~{x-65}~{y-h}~~~130~{2*h}~#800000~1~0~#fffde5~{uid()}~0')
        for j,(pad,label) in enumerate(p['pins'].items()):
            left = j < half
            sign,rot,align,anchor = (1,180,'start','end') if left else (-1,0,'end','start')
            px,py = x-sign*85,y+(j%half)*20-(half-1)*10
            lib.append(f'P~show~0~{pad}~{px}~{py}~{rot}~{uid()}~0^^{px}~{py}'
                       f'^^M {px} {py} h {20*sign}~#880000^^1~{px+24*sign}~{py+3}~0~{label or pad}~{align}~~~#0000FF'
                       f'^^1~{px+10*sign}~{py-3}~0~{pad}~middle~~~#0000FF^^0~{px}~{py}^^0~M {px} {py}')
            net = nets.get(ref+'.'+pad)
            if net:
                shapes.append(f'N~{px}~{py}~0~#0000ff~{net}~{uid()}~{anchor}~{px-4*sign}~{py+3}~Arial~8pt~0')
        shapes.append('#@$'.join(lib))
    return dict(head=dict(docType='1',editorVersion='6.5.51',newgId=True,c_para={'Prefix Start':'1'}),
                canvas='CA~1500~1200~#FFFFFF~yes~#CCCCCC~5~1500~1200~line~5~pixel~5~0~0',
                shape=shapes,order=[],BBox={},colors={})


def check(doc,spec):
    labels, pins, refs = {}, {}, {}
    for line in doc['shape']:
        items = line.split('#@$')
        fields = items[0].split('~')
        if fields[0]=='N':
            labels[tuple(fields[1:3])] = fields[5]
        if fields[0]!='LIB':
            continue
        texts={item.split('~')[1]:item.split('~')[12] for item in items if item.startswith('T~')}
        ref=texts['P']
        refs[ref]=texts['N']
        for item in items:
            if item.startswith('P~'):
                pin=item.split('~')
                pins[ref+'.'+pin[3]]=tuple(pin[4:6])
    target={p:n for n,ends in spec['nets'].items() for p in ends}
    target.update(dict.fromkeys(spec['no_connect']))
    if (len(set(pins.values()))!=len(pins) or len(labels)!=len(target)-len(spec['no_connect'])
            or refs!={p['ref']:p['value'] for p in spec['components']}
            or {p:labels.get(xy) for p,xy in pins.items()}!=target):
        raise ValueError('嘉立创源文件引脚、网络或数值不一致')


def export(spec,directory):
    source=json.dumps(render(spec),ensure_ascii=False,indent=2)
    check(json.loads(source),spec)
    (directory/'LCEDA.json').write_text(source,encoding='utf8')
    # Run only from the official Standard editor's extension console, in a new tab.
    (directory/'LCEDA-create.js').write_text(
        "api('applySource', {createNew:true,source:"+json.dumps(source,ensure_ascii=False)+"});",encoding='utf8')
