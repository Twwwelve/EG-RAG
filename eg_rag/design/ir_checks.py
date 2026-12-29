"""Validate pin graph before CAD and check it again against the exported netlist."""
from collections import Counter, defaultdict
import math
import re

from .circuit_ir import BITS, devices_for, OUTPUT, RESISTORS, connections, require, validate
from .electrical import Audit


def grounded(ir, text, channels, devices):
    from .pro_planning import _UNITS, _VALUES
    from .board_planner import functions
    from ..tools.engineering_retrieval import models
    require(not re.search(r'负电|差分|反相|开关电源|升压|隔离电源|仿真|中断|SPI|USB|MCU|ALERT|0x|\d\s*(?:SPS|mm|mA|℃|°C|%)|±|全温',text,re.I),
            '含未覆盖的电路或工况要求，不能直接交付')
    seen=defaultdict(set)
    ranges=set()
    no_adc=r'(?:不要|无需|不用|不需要|禁止)(?:做|进行|加)?(?:数字采样|采样|ADC|数字化)'
    if re.search(no_adc,text,re.I):
        require(not any(p['value'] in BITS for p in ir['parts']),'要求省略采样器')
        text=re.sub(no_adc,'',text,flags=re.I)
    for m in _VALUES.finditer(text):
        require(not re.search(r'[-−负]\s*$',text[:m.start()]),'负值不支持')
        a,u,b,v,c,w=m.groups()
        row=[]
        for n,unit in ([(a,u or v),(b,v)] if a else [(c,w)]):
            field,scale=_UNITS[unit.lower()]
            val=round(float(n)*scale,10)
            row.append(val)
            if field=='bus_pf' and val>=1000:
                continue  # explicit component capacitance, checked below
            seen[field].add(val)
        if a:
            require(field=='voltage','只支持明确的输入电压范围')
            ranges.add(tuple(row))
    parts=[p['value'] for p in ir['parts'] if p['ref'][0]=='U']
    names={name for key in parts for name in (key,*devices[key][1].aliases)}
    from .admission import codes
    from ..integrations.pro import LIB
    names.update(LIB[key]['code'] for key in parts if key in LIB)
    requested=models(text)|set(codes(text))
    require(not requested-names,'指定料号未满足 '+str(requested-names))
    counts=Counter(devices[key][0] for key in parts)
    require(set(functions(text))<=set(counts),'遗漏明确要求的功能')
    if re.search('温度|测温',text):
        require(counts['temperature'],'遗漏测温')
    if re.search('数字化|变成数字|采样',text):
        require(counts['sample'],'遗漏采样')
    if re.search(r'(?:双|两|2)(?:个|颗|路|只|处)?(?:独立的?|不同的?)?(?:温度|测温)|(?:两|2)处.{0,8}温度',text):
        require(counts['temperature']>=2,'测温器件数不足')
    if re.search(r'(?:双|两|2)(?:个|颗|路|只)?(?:独立的?)?(?:运放|缓冲|跟随)',text):
        require(counts['amplify']>=2,'独立放大器数不足')
    if re.search(r'(?:双|两|2)路(?:独立的?|不同的?)?(?:模拟|电压|信号|输入)',text):
        require(len(ir['inputs'])>=2,'遗漏一路输入')
    if re.search(r'(?:各自|分别|每路|各用|各带).{0,10}(?:跟随|运放|缓冲)',text):
        paths={r['src'] for r in channels if r.get('gain')==1}
        if re.search('跟随|缓冲',text):
            require({i['net'] for i in ir['inputs']}<=paths,'每路输入均需独立缓冲')
    if re.search('各带|分别供电|独立供电',text) and '运放' in text:
        nets=[p['pins'][next(i for i,k in enumerate(devices[p['value']][1].pins) if k[0]=='vdd')]
              for p in ir['parts'] if p['value'] in devices and devices[p['value']][0]=='amplify']
        require(len(set(nets))==len(nets),'独立运放电源域要求不符')
    if seen['min_bits']:
        require(counts['sample'] and len(seen['min_bits'])==1 and not re.search('最多|至多|不得超过|必须是|不高于',text)
                and all(BITS[key]>=max(seen['min_bits']) for key in parts if key in BITS),'分辨率不符合最低要求或上下限有歧义')
    for field in ('speed_khz','bus_pf'):
        require(seen[field]==({ir[field]} if ir[field] else set()),field+' 与原始需求不符或缺失')
    inputs={(i['low'],i['high']) for i in ir['inputs']}
    supply={r['v'] for r in ir['rails']}
    external={n for p in ir['parts'] if p['ref'].startswith('J') for n in p['pins']}
    given={r['v'] for r in ir['rails'] if r['net'] in external}
    limits={v for pair in inputs for v in pair}
    require(ranges<=inputs and (given|limits)<=seen['voltage']<=(supply|limits),
            '外部供电或信号范围与原始需求不符')
    if ranges:
        require(inputs==ranges or all(x not in {n for pair in ranges for n in pair}
                for pair in inputs-ranges for x in pair),'未给出该输入上下限组合')
    if re.search(r'(?:跟随|缓冲).{0,16}(?:送到|接入|送入|接到|送给).{0,20}(?:ADC|模数)',text,re.I):
        buffered={c['out'] for c in channels if c.get('gain')==1}
        sampled={c['src'] for c in channels if 'pin' in c}
        require(buffered and buffered<=sampled,'缓冲输出未分别接入 ADC')
    gains={r['gain'] for r in channels if 'gain' in r}
    require(seen['gain']<=gains and gains-{1}<=seen['gain'],'原文与反馈增益不符')
    for field,unit in [('ohms',r'(k|千)?(?:Ω|欧姆?)'),('cap_nf',r'(n|u|μ|µ)F')]:
        for num,scale in re.findall(r'(\d+(?:\.\d+)?)\s*'+unit,text,re.I):
            val=float(num)*(1000 if scale.lower() in ('千','k','u','μ','µ') else 1)
            if field=='cap_nf' and math.isclose(val*1000,ir['bus_pf']):
                continue
            require(any(math.isclose(r.get(field,-1),val) for r in channels),'指定阻容值未落实')
    for pin in re.findall(r'(AIN[0-3])',text.upper()):
        require(any(c.get('pin')==pin for c in channels),'指定采样脚未接入 '+pin)


def audit(ir,text,docs=None,actual=None,approved=None):
    from .board_checks import bus_limits,addresses
    validate(ir,approved)
    devices=devices_for(approved)
    outputs={**OUTPUT,**{k:e["output_v"] for k,e in (approved or {}).items() if "output_v" in e}}
    a=Audit()
    plan=connections(ir)
    if actual is not None:
        require(actual['nets']==plan,'CAD 回读与 IR 引脚网络不一致')
        require(all(actual['components'][p['ref']]==('_'.join(p['pins']) if p['ref'][0]=='J' else p['value'])
                    for p in ir['parts']),'CAD 元件参数不符')
    parts=ir['parts']
    rails={r['net']:r['v'] for r in ir['rails']}
    spans={s['net']:(s['low'],s['high']) for s in ir['inputs']}
    external=Counter(n for p in parts if p['ref'][0]=='J' for n in p['pins'])
    require('GND' in external and set(spans)<=external.keys(),'连接器缺地或模拟输入')
    require(all(n==1 or k=='GND' for k,n in external.items()),'重复的外部端子')
    sources={k:'external' for k in rails.keys() & external.keys()}
    require(sources,'缺少外部正电源')
    driven={'GND','SCL','SDA','NC',*rails,*spans}
    amps={}
    loads=Counter()
    steps=[]
    bus={}
    ids={}
    interfaces=[]
    regs={}
    resistors={}
    capacitors={}
    adc=[]
    def drive(net,ref):
        require(net not in driven,ref+' 输出短接/重复驱动 '+net)
        driven.add(net)
    for part in parts:
        ref,key,pins=part['ref'],part['value'],part['pins']
        if ref[0]=='R':
            resistors[ref]=(set(pins),RESISTORS[key])
            steps.append(dict(ref=ref,ohms=RESISTORS[key]))
        if ref[0]=='C':
            capacitors[ref]=set(pins)
            steps.append(dict(ref=ref,cap_nf=100 if key=='100nF' else 2200))
        if ref[0]!='U':
            continue
        role,card=devices[key]
        d=dict(zip((r[0] for r in card.pins),pins))
        require(d['gnd']=='GND' and all((n=='NC')==(p in ('nc','alert')) for p,n in d.items()),ref+' 地或 NC 错误')
        supply=d.get('vdd',d.get('vin'))
        require(supply in rails,ref+' 正电源遗漏')
        v=rails[supply]
        loads[supply]+=1
        a.window(ref+' 库供电范围',v,v,card.supply)
        if docs:
            doc=docs[ref]
            require(doc.ref==key,ref+' 手册型号不符')
            limits=doc.recommended if hasattr(doc,'recommended') else (doc.expression('supply',r'Supply Voltage VDD ([\d.]+) [—-] ([\d.]+) V(?: Note \d+)?','Power Supply')
                    if role=='amplify' else doc.supply(role=='regulate'))
            a.window(ref+' 手册供电',v,v,limits or (None,None))
        if role=='regulate':
            out=d['out']
            require(out not in sources and rails.get(out)==outputs[key] and d['enable']==supply,ref+' 输出电源域冲突、输出电压或使能错误')
            sources[out]=ref
            regs[out]=supply
        if role=='amplify':
            drive(d['out'],ref)
            amps[ref]=(d,card,v)
        if role=='sample':
            for k,net in d.items():
                if k.startswith('ain') and net!='GND':
                    adc.append((ref,k,net,v))
            require(any(r==ref for r,_,_,_ in adc),ref+' 无有效 ADC 输入')
            if docs:
                require(doc.expression('analog',r'(?:V\(AINx\) )?Absolute input voltage GND VDD V','Recommended Operating Conditions') is not None,ref+' 缺 ADC 输入范围证据')
        if 'address' in d:
            require(d['sda']=='SDA' and d['scl']=='SCL' and d['address'] in ('GND',supply),ref+' I²C 引脚或地址绑带不符')
            bus[ref]=supply
            tie='GND' if d['address']=='GND' else 'VDD'
            if docs:
                ids[ref]=addresses(doc).get(tie)
                require(ids[ref] is not None,ref+' 地址未核实')
                limits=bus_limits(doc,v,a)
                if limits:
                    interfaces.append(limits)
                    a.le(ref+' SCL',ir['speed_khz'],limits['clock'],'kHz')
    require(set(sources)==set(rails) and all(loads[k] for k in rails),'电源域无驱动或无负载')
    for net in regs:
        n=net
        while n in regs:
            require(rails[n]<rails[regs[n]],'电源域循环或 LDO 压差不足')
            n=regs[n]
    def take(a,b):
        matches=[r for r,(pins,_) in resistors.items() if pins=={a,b}]
        require(len(matches)==1,'需要唯一电阻 '+a+' ↔ '+b)
        return resistors.pop(matches[0])[1]
    if bus:
        require(len(set(bus.values()))==1 and {'SDA','SCL'}<=external.keys(),'总线跨域或缺外接端子')
        require(ir['speed_khz'] in (100,400) and 0<ir['bus_pf']<=400,'需要明确 I²C 100/400 kHz 与总电容 pF')
        rail=next(iter(bus.values()))
        v=rails[rail]
        require(len(set(ids.values()))==len(ids),'I²C 地址重复，修改地址脚')
        tr=1000 if ir['speed_khz']==100 else 300
        sink=3
        if interfaces:
            a.le('VOL 对 VIL',max(t['vol'] for t in interfaces),min(t['vil'] for t in interfaces),'V')
            tr=min(tr,*(t['rise'] for t in interfaces))
            sink=min(t['sink'] for t in interfaces)
        for net in ('SDA','SCL'):
            r=take(net,rail)
            a.le(net+' 上升时间',.8473*r*1.05*ir['bus_pf']/1000,tr,'ns')
            a.le(net+' 灌电流',v*1000/(r*.95),sink,'mA')
    else:
        require(not (ir['speed_khz'] or ir['bus_pf'] or {'SDA','SCL'} & external.keys()),'无总线却有总线参数')
    for ref in list(capacitors):
        pins=capacitors[ref]
        require('GND' in pins,ref+' 只支持对地电容')
        if pins & rails.keys():
            capacitors.pop(ref)
    for ref,(d,card,v) in amps.items():
        neg,out=d['minus'],d['out']
        gain=1
        if neg!=out:
            drive(neg,ref)
            require(neg not in external and list(plan.values()).count(neg)==3,ref+' 反馈节点必须独立')
            gain+=take(neg,out)/take(neg,'GND')
        steps.append(dict(ref=ref,gain=gain,src=d['plus'],out=out))
    # Resolve a directed analog graph to a fixed point; no floating islands or positive feedback.
    valid=set(spans)
    used=set()
    transfers=[r for r in steps if 'gain' in r]
    pending=transfers.copy()
    outputs={x['out'] for x in transfers}
    for _ in range(len(parts)+1):
        for item in pending[:]:
            if item['src'] not in spans:
                continue
            ref=item['ref']
            _,card,v=amps[ref]
            lo,hi=spans[item['src']]
            a.le(ref+' 输入下限',card.input_floor,lo,'V')
            spans[item['out']]=(lo*item['gain'],hi*item['gain'])
            a.le(ref+' 输出预留',hi*item['gain']+card.headroom,v,'V')
            used.add(item['src'])
            pending.remove(item)
        for ref,(pins,r) in list(resistors.items()):
            if len(pins&spans.keys())!=1:
                continue
            src=next(iter(pins&spans.keys()))
            dest=next(iter(pins-{src}))
            if dest in driven or src not in valid|outputs:
                continue
            shunt=[k for k,(pair,_) in resistors.items() if pair=={dest,'GND'}]
            cap=[k for k,pair in capacitors.items() if pair=={dest,'GND'}]
            require(len(shunt)<=1 and len(cap)<=1 and (shunt or cap),'未覆盖的无源连接 '+dest)
            ratio=1
            if shunt:
                bottom=take(dest,'GND')
                ratio=bottom/(r+bottom)
            if cap:
                capacitors.pop(cap[0])
            resistors.pop(ref)
            drive(dest,ref)
            spans[dest]=tuple(x*ratio for x in spans[src])
            steps.append(dict(ref=ref,src=src,out=dest,ratio=ratio))
            used.add(src)
        if not pending and not resistors:
            break
    require(not (pending or resistors or capacitors),'浮空、环路或未支持的阻容/运放网络')
    for ref,k,n,v in adc:
        require(n in spans,ref+' 未知模拟输入 '+n)
        a.window(ref+'.'+k,*spans[n],(0,v))
        steps.append(dict(ref=ref,pin=k.upper(),src=n))
        used.add(n)
    require(set(external)<=set(rails)|{'GND','SDA','SCL'}|spans.keys(),'未定义外部端口')
    require(set(spans)<=used|(external.keys()-valid),'存在未使用的信号')
    if re.search('零漂|自动调零',text):
        require(amps and all('zero_drift' in (approved or {}).get(p['value'],{}).get('sources',{})
                             for p in parts if p['ref'] in amps),'缺少原厂零漂声明')
    grounded(ir,text,steps,devices)
    report=a.report({k:d.sources for k,d in (docs or {}).items()},plan)
    require(report['status']=='within_limits','；'.join([c['name']+f" {c['value']:g} > {c['limit']:g} {c['unit']}" for c in a.checks if not c['passed']]+a.missing))
    report.update(scope='onboard',addresses={k:hex(addr) for k,addr in ids.items()},channels=steps,
                  ranges={net:list(span) for net,span in spans.items()},rail_sources=sources)
    if actual:
        report['netlist_sha256']=actual['netlist_sha256']
    return report
