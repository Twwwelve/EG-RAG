"""Circuit IR v1. Model supplies physical connections, never code or library paths."""
from collections import Counter, defaultdict
from dataclasses import replace
import math
import re

from .assembly import numbered, place_clusters
from .device_library import Device, MODULES, PASSIVES, board_clearance
from .m0 import validate_spec
from ..integrations.pro import LIB


def library():
    devices={c.part:(role,c) for role,cards in MODULES.items() for c in cards if c.part in LIB}
    # Additional qualified variants use the same pinout. Verify library and manual again at build time.
    for role,key,alias in [('regulate','TLV75528PDBVR','TLV755P'),('sample','ADS1015IDGSR','ADS1015')]:
        base=MODULES[role][0]
        devices[key]=(role,replace(base,part=key,symbol=base.symbol.split(':')[0]+':'+key[:-1],
            aliases=(alias,key[:-1]),source='https://www.ti.com/lit/ds/symlink/'+alias.lower()+'.pdf',
            supply=(3.1,5.5) if role=='regulate' else base.supply))
    return devices


DEVICES=library()
OUTPUT={'TLV75528PDBVR':2.8,'TLV75530PDBVR':3.0,'TLV75533PDBVR':3.3}
BITS={'ADS1015IDGSR':12,'ADS1115IDGSR':16}
RESISTORS={key:int(key[:-1])*1000 if key.endswith('k') else int(key)
           for key in LIB if re.fullmatch(r'\d+k?',key)}
CAPS={'100nF','2.2uF'}


def require(ok,reason):
    if not ok:
        raise ValueError('Circuit IR · '+reason)


def obj(**props):
    return dict(type='object',properties=props,required=list(props),additionalProperties=False)


def array(item):
    return dict(type='array',items=item)


NUM={'type':'number'}
STR={'type':'string'}
SCHEMA=obj(version={'type':'integer','enum':[1]},rails=array(obj(net=STR,v=NUM)),
           inputs=array(obj(net=STR,low=NUM,high=NUM)),
           speed_khz=NUM,bus_pf=NUM,
           parts=array(obj(ref=STR,value=dict(type='string',enum=sorted(LIB)),pins=array(STR))))
TOOL={'type':'function','function':dict(name='build_topology_project',
      description='提交完整 Circuit IR v1，验证真实器件和逐脚连接，生成嘉立创专业版原理图和 PCB。',
      parameters=obj(family=dict(type='string',enum=['multi']),intent=SCHEMA))}
PROMPT="""你是电路设计师。将嘉立创专业版新工程需求独立设计为 Circuit IR。允许重复器件、级联、分支、多路采样和多个电源域。
需求明确后仅调用 build_topology_project，family=multi，intent 是 version=1 的完整物理网表。工具报错只修正指出的问题并重新提交完整图。缺条件只问缺项，咨询、禁止出图或能力不足不调用，不编造结果。
parts 每项 ref 位号、value 库键、pins 按物理脚号从 1 开始的网络名字符串数组，含每个阻容和连接器。用同名网络直接连接，网络仅大写字母开头、数字下划线，最多12字符。器件库及引脚顺序：
"""+'\n'.join(f"{key} ({','.join(p[0] for p in card.pins)}) "+(
    f'固定输出 {OUTPUT[key]} V' if key in OUTPUT else f'{BITS[key]} 位' if key in BITS else role)
    for key,(role,card) in DEVICES.items())+"""
最多4颗U、2个J、12个阻容，总数≤18。连接器位号J1、J2，value按脚数用J3至J6，pins每项一个外部端子。含外部输入电源、GND、总线、模拟输入或输出。所有地叫 GND。除地之外每个外部网络只在连接器上出现一次，不重复引出电源。rails 为全部正电源网络及标称 V（不含地），其中外部供电须有用户依据。LDO使能接vin、第4脚NC，输入输出各单独2.2uF到地。其余每颗IC各一颗100nF到地。电容位号C。
inputs 为连接器引入的每路模拟输入 net、low、high，单位 V，不含内部信号、电源和输出。仅非负单端，不能虚构范围。跟随器负端与输出直接连，同相放大用两个电阻反馈，输入≥0.1 V，输出距电源≥0.2 V。允许独立RC低通、分压。电阻位号R，阻值从库选。
I²C 信号名 SDA、SCL，共用同一电源域，电阻各一只上拉到该域，建议100kHz用4700，400kHz按电容选择。speed_khz与bus_pf必须来自需求；无总线时均为0。地址脚按GND、正电源分别对应0x48、0x49，防止冲突。alert、nc写NC。ADC空闲输入接GND。禁止擅自换条件、增加功能或忽略约束。"""


def number(x):
    return type(x) in (int,float) and abs(x)<1e6 and math.isfinite(x)


def devices_for(approved):
    # Approved entries are private tool context, not accepted as model parameters.
    devices=DEVICES.copy()
    for key,item in (approved or {}).items():
        require(key not in LIB and key==item['part'] and re.fullmatch('[A-Z0-9]{4,32}',key),'入库料号异常')
        role=item['role']
        require(role in ('amplify','regulate') and re.fullmatch(
            r'(?:Amplifier_Operational|Regulator_Linear):[A-Za-z0-9_-]+',item['symbol'])
            and item['footprint']==MODULES[role][0].footprint,'器件库路径不受支持')
        devices[key]=(role,Device(key,item['symbol'],item['footprint'],tuple(map(tuple,item['pinmap'])),
                      item['source'],tuple(item['aliases']),tuple(item['supply']),
                      input_floor=.1 if role=='amplify' else 0,headroom=.2 if role=='amplify' else 0))
    return devices


def tool_for(approved):
    from copy import deepcopy
    schema=deepcopy(TOOL)
    fields=schema['function']['parameters']['properties']['intent']['properties']
    fields['parts']['items']['properties']['value']['enum'].extend(sorted(approved))
    return schema


def validate(ir,approved=None):
    devices=devices_for(approved)
    require(isinstance(ir,dict) and set(ir)==set(SCHEMA['required']) and type(ir['version']) is int
            and ir['version']==1,'版本或字段错误')
    for k,n in [('parts',18),('rails',5),('inputs',8)]:
        require(isinstance(ir[k],list) and len(ir[k])<=n,k+' 必须是限长数组')
        fields=SCHEMA['properties'][k]['items']['required']
        for item in ir[k]:
            require(isinstance(item,dict) and set(item)==set(fields),'字段错误 '+k)
    def label(s):
        return isinstance(s,str) and re.fullmatch('[A-Z][A-Z0-9_]{0,11}',s)
    groups=Counter()
    refs=set()
    nets=Counter()
    for item in ir['parts']:
        key,ref,pins=item['value'],item['ref'],item['pins']
        require(isinstance(key,str) and (key in LIB or key in devices),'未知器件')
        group='U' if key in devices else 'C' if key in CAPS else 'R' if key in RESISTORS else 'J'
        require(isinstance(ref,str) and re.fullmatch(group+r'[1-9]\d?',ref) and ref not in refs,'位号重复或类型不符')
        refs.add(ref)
        groups[group]+=1
        count=len(devices[key][1].pins) if group=='U' else int(key[1]) if group=='J' else 2
        require(isinstance(pins,list) and len(pins)==count and all(map(label,pins)),ref+' 引脚数或网络名错误')
        require(group=='U' or 'NC' not in pins,ref+' 不允许 NC')
        if group in 'RC':
            require(pins[0]!=pins[1],ref+' 两端短路')
        nets.update(pins)
    require(1<=groups['U']<=4 and 'J1' in refs and groups['J']<=2 and groups['R']+groups['C']<=12,'超出布局容量或缺少 U/J1')
    for name,n in nets.items():
        require(name=='NC' or n>=2,'网络悬空 '+name)
    seen={'SDA','SCL','GND','NC'}
    for k in ('rails','inputs'):
        for row in ir[k]:
            name=row['net']
            require(label(name) and name not in seen and name in nets,'无效或重复输入/电源域')
            seen.add(name)
            if k=='rails':
                require(number(row['v']) and 0<row['v']<=5.5,'电源超出支持范围')
            else:
                require(number(row['low']) and number(row['high']) and 0<=row['low']<row['high'],'输入范围错误')
    require(ir['rails'] and number(ir['speed_khz']) and number(ir['bus_pf']),'需要正电源和有效总线参数')


def connections(ir):
    return {p['ref']+'.'+str(i):net for p in ir['parts'] for i,net in enumerate(p['pins'],1)}


def compile_spec(ir,layout=0,approved=None):
    validate(ir,approved)
    library=devices_for(approved)
    parts,positions,sides,ports,clusters=[],{},{},{},{}
    nets=defaultdict(list)
    nc=[]
    sources=[]
    external=[]
    headers=[]
    devices=[p for p in ir['parts'] if p['ref'][0]=='U']
    caps=[p for p in ir['parts'] if p['ref'][0]=='C']
    def add(p,card,point,xy):
        ref=p['ref']
        parts.append(dict(ref=ref,value=p['value'],symbol=card.symbol,footprint=card.footprint,
                          pins=numbered(card.labels),position=point))
        positions[ref]=xy
    for i,p in enumerate(devices):
        ref=p['ref']
        role,card=library[p['value']]
        x,y=76.2+101.6*(i%2),55.88+55.88*(i//2)
        bx,by=16+19*(i%2),11+17*(i//2)
        add(p,card,(x,y),(bx,by))
        sides[ref]=numbered(card.sides)
        ports[ref]=dict(role=role,pins={pin[0]:ref+'.'+str(j) for j,pin in enumerate(card.pins,1)})
        sources.append(dict(url=card.source,local_snapshot='docs/catalog-and-lceda.md'))
        clusters[ref]=[ref]
        for j,(pin,_,_) in enumerate(card.pins):
            if pin not in ('vdd','vin') and not (pin=='out' and role=='regulate'):
                continue
            key='2.2uF' if role=='regulate' else '100nF'
            cap=next((c for c in caps if c['value']==key and set(c['pins'])=={p['pins'][j],'GND'}),None)
            require(cap is not None,ref+' 缺独立 '+key+' 去耦 '+pin)
            caps.remove(cap)
            clusters[ref].append(cap['ref'])
            dx=-4 if pin=='vin' else 5.5 if len(p['pins'])>6 else 4
            add(cap,PASSIVES['C'],(round(x+25.4+15.24*(len(clusters[ref])-2),2),y),(bx+dx,by))
    for i,p in enumerate(p for p in ir['parts'] if p['ref'][0]=='J'):
        n=len(p['pins'])
        ref=p['ref']
        headers.append(ref+' '+' / '.join(p['pins']))
        external.extend(k for k in p['pins'] if k=='GND' or k in {r['net'] for r in ir['rails']})
        parts.append(dict(ref=ref,value='_'.join(p['pins']),symbol=f'Connector_Generic:Conn_01x{n:02}',
            footprint=f'Connector_PinHeader_2.54mm:PinHeader_1x{n:02}_P2.54mm_Vertical',
            pins=numbered([f'Pin_{j+1}' for j in range(n)]),position=(38.1,99.06+38.1*i)))
        sides[ref]=numbered(['left']*n)
        positions[ref]=(4,6+i*18)
    for i,p in enumerate([q for q in ir['parts'] if q['ref'][0]=='R']+caps):
        add(p,PASSIVES[p['ref'][0]],(round(58.42+i*17.78,2),154.94),(10+6*(i%6),18+16*(i//6)))
    for endpoint,net in connections(ir).items():
        (nc if net=='NC' else nets[net]).append(endpoint)
    cost,positions=place_clusters(positions,clusters,nets,layout)
    spec=dict(schema_version=1,name='CircuitIR',drawing_title='Circuit IR / v1',drawing_notes='   '.join(headers),
              placement=dict(method='weighted HPWL',score=cost,clusters=clusters),components=parts,
              layout=positions,nets=dict(nets),no_connect=nc,port_sides=sides,ports=ports,
              board=dict(width_mm=50,height_mm=40),external_power_nets=list(dict.fromkeys(external)),
              clearance_mm=board_clearance(parts),requirements={k:ir[k] for k in ('rails','inputs','speed_khz','bus_pf')},
              calculations={},sources=sources)
    if approved:
        spec['native_parts']={key:entry['native'] for key,entry in approved.items()}
    validate_spec(spec)
    return spec
