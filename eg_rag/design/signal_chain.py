"""Synthesize a single-op-amp signal path from ordered blocks and preferred values."""
import math

from .m0 import validate_spec
from .device_library import ACTIVE, PASSIVES, validate_binding

E24 = (10,11,12,13,15,16,18,20,22,24,27,30,33,36,39,43,47,51,56,62,68,75,82,91)
RESISTORS = tuple(x*d for d in (100,1000) for x in E24)
CAPS_NF = tuple(x*d/10 for d in (1,10,100) for x in E24)
BLOCKS = {'divider','lowpass','amplifier'}


def _validate(req):
    stages = req.get('stages')
    if (not isinstance(stages,list) or not 1 <= len(stages) <= 3 or
            not all(isinstance(s,str) and s in BLOCKS for s in stages)
            or len(set(stages)) != len(stages) or 'amplifier' not in stages):
        raise ValueError('需要一段同相放大或跟随，可选分压、RC 低通，每段最多一次。')
    fields = {'supply_v','input_min_v','input_max_v','gain'}
    if 'divider' in stages:
        fields.add('ratio')
    if 'lowpass' in stages:
        fields.add('cutoff_hz')
    if set(req) != fields | {'stages'}:
        raise ValueError('请按信号顺序提供 stages 和参数 '+', '.join(sorted(fields)))
    if any(type(req[k]) not in (int,float) or not math.isfinite(req[k]) for k in fields):
        raise ValueError('组合设计只接受有限数值。')
    minimum,maximum = ACTIVE['amplifier'].supply
    if not (minimum <= req['supply_v'] <= maximum and .01 <= req['input_min_v'] < req['input_max_v'] <= 12
            and 1 <= req['gain'] <= 11 and .05 <= req.get('ratio',.5) <= .95
            and 10 <= req.get('cutoff_hz',1000) <= 10000):
        raise ValueError('要求供电 1.8–5.5 V、输入 0.01–12 V 且上下限递增、级增益 1–11、分压 0.05–0.95、截止频率 10 Hz–10 kHz。')
    return stages


def _select(req, stages):
    gain = req['gain']
    rg = rf = 0
    if gain != 1:
        rg,rf = min(((g,f) for g in RESISTORS for f in RESISTORS if g+f>=10000),
                    key=lambda pair:(abs(1+pair[1]/pair[0]-gain),abs(pair[0]-10000)))
    actual_gain = 1+rf/rg if rg else 1
    if abs(actual_gain/gain-1) > .01:
        raise ValueError('可用反馈电阻不能将该级增益误差控制在 1% 内。')

    divider_first = any(a=='divider' and b=='lowpass' for a,b in zip(stages, stages[1:]))
    filter_first = any(a=='lowpass' and b=='divider' for a,b in zip(stages, stages[1:]))
    best = None
    # With an unbuffered downstream divider the series resistor also affects DC gain.
    for r in (RESISTORS if 'lowpass' in stages else (0,)):
        extra = r if filter_first else 0
        top = bottom = 0
        ratio = 1
        if 'divider' in stages:
            desired = req['ratio']
            top,bottom = min(((a,b) for a in RESISTORS for b in RESISTORS if a+b>=10000),
                             key=lambda pair:(abs(pair[1]/(sum(pair)+extra)-desired),sum(pair)))
            ratio = bottom/(top+bottom+extra)
            if abs(ratio/desired-1)>.01:
                continue
        # Thevenin resistance seen by the capacitor with the input source shorted.
        seen = r
        if divider_first:
            seen += top*bottom/(top+bottom)
        elif filter_first:
            seen = r*(top+bottom)/(r+top+bottom)
        freq = cap = 0
        score = abs(ratio/req.get('ratio',1)-1)
        if r:
            def cutoff(nf):
                return 1e9/(2*math.pi*seen*nf)
            cap = min(CAPS_NF,key=lambda c:abs(cutoff(c)-req['cutoff_hz']))
            freq = cutoff(cap)
            error = abs(freq/req['cutoff_hz']-1)
            if error > .05:
                continue
            score += error
        if best is None or score < best[0]:
            best = score,dict(rg=rg,rf=rf,top=top,bottom=bottom,r=r,cap_nf=cap),dict(
                stage_gain=actual_gain,ratio=ratio,gain=actual_gain*ratio,
                cutoff_hz=freq,rc_resistance_ohm=seen)
    if best is None:
        raise ValueError('标准元件组合无法同时满足分压误差 1% 和截止频率误差 5%。')
    _,values,calc = best
    factor = calc['ratio'] if 'divider' in stages[:stages.index('amplifier')] else 1
    card = ACTIVE['amplifier']
    if req['input_min_v']*factor < card.input_floor or req['input_max_v']*factor*actual_gain > req['supply_v']-card.headroom:
        raise ValueError('运放级输入低于 0.1 V 或输出余量不足 0.2 V，请先检查分压位置、输入范围及级增益。')
    return values,calc


def compose(req, card, source):
    stages = _validate(req)
    values,calc = _select(req,stages)
    part,sides = card.part,card.sides
    components,blocks,layout,nets = [],[],{},{}
    def add(ref,lib,value,footprint,names,position,xy,connections):
        components.append(dict(ref=ref,symbol=lib,value=value,footprint=footprint,
                               pins={str(i):n for i,n in enumerate(names,1)},position=position))
        layout[ref]=xy
        for pin,net in enumerate(connections,1):
            nets.setdefault(net,[]).append(f'{ref}.{pin}')

    count = {'R':0,'C':0}
    def passive(kind,value,a,b,x,y,xy):
        count[kind]+=1
        ref = kind+str(count[kind])
        device = PASSIVES[kind]
        add(ref,device.symbol,f'{value:g}'+('nF' if kind=='C' else ''),device.footprint,
            device.labels,(x,y),xy,[a,b])
        return ref

    add('J1','Connector_Generic:Conn_01x04','VDD_GND_VIN_OUT',
        'Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical',
        ['Pin_1','Pin_2','Pin_3','Pin_4'],(38.1,106.68),(4,8),['VDD','GND','VIN','OUT'])
    node = 'VIN'
    for i,kind in enumerate(stages):
        out = 'OUT' if i==len(stages)-1 else f'SIG{i+1}'
        x = 76.2+63.5*i
        bx = 12+7*i
        if kind=='amplifier':
            fb = 'FB' if values['rg'] else out
            add('U1',card.symbol,part,card.footprint,card.labels,(x,72.39),(bx,12),
                card.connect(out=out,vdd='VDD',plus=node,minus=fb,gnd='GND'))
            refs = ['U1',passive('C',100,'VDD','GND',x+25.4,72.39,(bx-4,12))]
            if values['rg']:
                refs.extend([passive('R',values['rg'],fb,'GND',x-12.7,110.49,(bx-1.8,7)),
                             passive('R',values['rf'],out,fb,x+12.7,110.49,(bx+1.8,7))])
        else:
            divider = kind=='divider'
            refs = [passive('R',values['top' if divider else 'r'],node,out,x-10.16,72.39,(bx,10)),
                    passive('R' if divider else 'C',values['bottom' if divider else 'cap_nf'],
                            out,'GND',x+10.16,72.39,(bx,16))]
        blocks.append(dict(kind=kind,input=node,output=out,refs=refs))
        node = out

    names = ' -> '.join(stages)
    notes = f"{names}\nNominal gain {calc['gain']:.5g} V/V"
    if calc['cutoff_hz']:
        notes += f", fc {calc['cutoff_hz']:.5g} Hz"
    spec = dict(schema_version=1,name='SignalChain',requirements=req,components=components,nets=nets,
                no_connect=[],layout=layout,blocks=blocks,calculations=calc,
                pin_sides={str(i):v for i,v in enumerate(sides,1)},external_power_nets=['VDD','GND'],
                drawing_title='Signal chain / '+part,drawing_notes=notes,
                sources=[{'url':source,'local_snapshot':'docs/topology-designs.md'}])
    validate_spec(spec)
    validate_binding(spec, "signal_chain")
    return spec


def transient(spec):
    """Encode the same pins and passive values used in the KiCad netlist."""
    req = spec['requirements']
    calc = spec['calculations']
    fc = calc['cutoff_hz']
    tau = 1/(2*math.pi*fc) if fc else 1e-6
    nodes = ['GND','VIN','OUT','VDD','SIG1','SIG2','FB']
    pins = {pin:nodes.index(net) for net,ends in spec['nets'].items() for pin in ends}
    values = [req['input_min_v'],req['input_max_v'],req['supply_v'],tau,
              pins['U1.1'],pins['U1.3'],pins['U1.4']]
    for part in spec['components']:
        ref = part['ref']
        if ref.startswith(('R','C')):
            values.extend([int(ref.startswith('C')),pins[ref+'.1'],pins[ref+'.2'],
                           float(part['value'].removesuffix('nF'))])
    return values,16*tau


def measurements(spec,time,volts,crossing):
    req = spec['requirements']
    calc = spec['calculations']
    gain = calc['gain']
    low,high = req['input_min_v'],req['input_max_v']
    measured = dict(gain=(volts[-1]-volts[0])/(high-low),output_min_v=volts[0],output_max_v=volts[-1])
    expected = dict(gain=gain,output_min_v=low*gain,output_max_v=high*gain)
    if calc['cutoff_hz']:
        t = [crossing(time,volts,volts[0]+f*(volts[-1]-volts[0])) for f in (.1,.9)]
        measured['cutoff_hz'] = math.log(9)/(2*math.pi*(t[1]-t[0]))
        expected['cutoff_hz'] = calc['cutoff_hz']
    return measured,expected
