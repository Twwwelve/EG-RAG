"""Verify the exported board and derive bounded, constraint-preserving revisions."""
from contextlib import closing
from copy import deepcopy
import json
import re

from .assembly import resolve
from .electrical import Audit
from ..tools.electrical_limits import Limits, manual_rows
from ..tools.pin_tables import pin_proof


def collect(store, plan):
    """Resolve the actual part and package before using electrical rows in its PDF."""
    evidence, proofs, docs = {}, {}, {}
    for role,part in plan['modules'].items():
        card=resolve(role,part,plan.get('bindings'))
        anchor=store._lookup('build_topology_project','read_url',url=card.source,
              query=(card.aliases[0] if card.aliases else part)+' pin functions supply voltage',limit=8)['evidence']
        if not anchor:
            raise ValueError(part+' 缺少原厂手册')
        key,digest=anchor[0]['path'],anchor[0]['document_hash']
        item=plan.get('bindings',{}).get(role)
        if item and item['pins']['document_hash']!=digest:
            raise ValueError('候选手册已更新，请重新选型')
        with closing(store.knowledge.connect()) as db:
            rows=db.execute("""SELECT c.* FROM chunks c JOIN documents d ON c.path=d.path
                WHERE c.path=? AND d.hash=? AND (c.page IN
                (SELECT page FROM chunks WHERE path=? AND text LIKE '%Pin Function%')
                OR c.text LIKE '%address%') ORDER BY c.page,c.line""",(key,digest,key))
            page=[store.knowledge.evidence(db,r) for r in rows]
        proof=pin_proof(card,page)
        if proof['status']!='matched':
            raise ValueError(part+' 缺少可核实的手册引脚表，暂不生成。')
        proofs[role]=proof
        proof_ids={proof['source_id'],proof.get('continuation')}
        evidence.update({h['id']:h for h in page if h['id'] in proof_ids})
        docs[role]=Limits(manual_rows(store.knowledge,anchor[0])+[h for h in page
                            if 'address' in h['text'].lower() and not h.get('spec')],part)
    return docs,proofs,evidence


def addresses(doc):
    options={}
    for net,label in [('GND',r'GND|GROUND'),('VDD',r'VDD|V\+|VCC')]:
        values=[]
        for h in doc.hits:
            if 'address' not in h['text'].lower():
                continue
            for line in h['text'].splitlines():
                m=re.fullmatch(rf'\s*(?:(?:{label})\s+([01]{{7}})b?|([01]{{7}})b?\s+(?:{label}))\s*',line,re.I)
                if m:
                    values.append((int(m[1] or m[2],2),h,line.strip()))
        addr=doc.unique('address_'+net,values)
        if addr is not None:
            options[net]=addr
    return options


def bus_limits(doc,v,a):
    hi=doc.expression('vih',r'VIH (?:Input logic high|High-level input voltage) ([\d.]+) (?:× )?\(?(?:V\+|VDD)\)? ([\d.]+) V','DIGITAL INPUT/OUTPUT')
    lo=doc.expression('vil',r'VIL (?:Input logic low|Low-level input voltage) (?:-?[\d.]+|GND) ([\d.]+) (?:× )?\(?(?:V\+|VDD)\)? V','DIGITAL INPUT/OUTPUT')
    low=doc.low_output(v)
    if not low:
        raw=doc.expression('vol',r'VOL Low-level output voltage IOL = ([\d.]+)\s*mA GND [\d.]+ ([\d.]+) V','DIGITAL INPUT/OUTPUT')
        if raw:
            low=raw[1],raw[0]
    timing=next((h['spec']['section'] for h in doc.hits if h.get('spec') and
                 re.search(r'Timing Requirements(?:: I2C)?$',h['spec']['section'],re.I)),'')
    def bound(key,pattern,unit):
        return doc.bound(key,timing,pattern,unit,'max','FAST MODE') if timing else None
    clk=bound('clock',r'f(?:\(SCL\)| SCL) SCL (?:operating|clock) frequency(?: V\+)?','MHz')
    shared=bound('rise',r't R Rise time for both SDA and SCL signals\(1\)','ns')
    rise=[shared] if shared else [bound(sig,rf'tR[DC] {sig} rise time See Figure [\d-]+','ns') for sig in ('Data','Clock')]
    if not (hi and lo and low and clk and all(rise)):
        a.missing.append(doc.ref+' 总线电平、灌电流或时序')
        return None
    a.le(doc.ref+' VIH',hi[0]*v,v,'V')
    a.le(doc.ref+' 输入上限',v,hi[1],'V')
    return dict(vil=v*lo[0],vol=low[0],sink=low[1],rise=min(rise),clock=clk*1000)


def audit_board(directory,plan,docs):
    facts=json.loads((directory/'reports/engineering-facts.json').read_text(encoding='utf8'))
    spec=json.loads((directory/'circuit.json').read_text(encoding='utf8'))
    req=facts['requirements']
    if req!=plan['goal']:
        raise ValueError('回读需求与初始约束不一致')
    a=Audit()
    v=plan['rail']
    nets,parts=facts['nets'],facts['components']
    addresses_used, interfaces, address_options = {},{},{}
    changes, adjustments={},[]
    g=req.get('gain',1)
    for ref,port in spec['ports'].items():
        role=port['role']
        doc=docs[role]
        if parts[ref]!=doc.ref:
            raise ValueError('器件与手册不匹配')
        pins={k:nets[p] for k,p in port['pins'].items()}
        if pins['gnd']!='GND' or pins.get('vdd','VDD')!='VDD':
            raise ValueError('回读电源网络不一致')
        if role=='regulate':
            a.window(ref+' 输入',req['supply_v'],req['supply_v'],doc.supply(True))
            if pins['out']!='VDD' or pins['vin']!='VIN':
                raise ValueError('稳压输出未连接板内电源轨')
        elif role=='amplify':
            bounds=doc.expression('supply',r'Supply Voltage VDD ([\d.]+) [—-] ([\d.]+) V(?: Note \d+)?','Power Supply')
            a.window(ref+' 供电',v,v,bounds or (None,None))
            if g!=1:
                feedback={nets[k+'.1']:float(val.removesuffix('k'))*1000 for k,val in parts.items()
                          if k.startswith('R') and 'FB' in (nets[k+'.1'],nets[k+'.2'])}
                if 1+feedback[pins['out']]/feedback['FB']!=g:
                    raise ValueError('实际反馈网络与目标增益不符')
            a.le(ref+' 标称输出及预留余量',req['input_max_v']*g+resolve(role,doc.ref).headroom,v,'V')
        else:
            a.window(ref+' 供电',v,v,doc.supply())
        if role=='sample':
            span=doc.expression('analog',r'(?:V\(AINx\) )?Absolute input voltage GND VDD V','Recommended Operating Conditions')
            a.window(ref+' ADC 引脚',req['input_min_v']*g,req['input_max_v']*g,(0,v) if span is not None else (None,None))
        if 'address' in pins:
            if pins['scl']!='SCL' or pins['sda']!='SDA':
                raise ValueError('I²C 网络错误')
            options=addresses(doc)
            address_options[role]=options
            addr=options.get(pins['address'])
            if addr is None:
                a.missing.append(ref+' 地址绑带')
            else:
                addresses_used[role]=addr
            interface=bus_limits(doc,v,a)
            if interface:
                interfaces[role]=interface

    if len(set(addresses_used.values()))!=len(addresses_used):
        a.checks.append(dict(name='I²C 地址冲突',value=len(addresses_used),
                             limit=len(set(addresses_used.values())),unit='个',passed=False))
        from itertools import product
        for selection in product(*(opts.keys() for opts in address_options.values())):
            chosen=dict(zip(address_options,selection))
            if len({address_options[r][s] for r,s in chosen.items()})==len(chosen):
                changes['straps']=chosen
                adjustments.append('重新分配地址绑带')
                break
    if interfaces:
        for role,dev in interfaces.items():
            a.le(docs[role].ref+' SCL',req['speed_khz'],dev['clock'],'kHz')
        a.le('共享总线 VOL 对 VIL',max(x['vol'] for x in interfaces.values()),min(x['vil'] for x in interfaces.values()),'V')
        tr=min(x['rise'] for x in interfaces.values())
        sink=min(x['sink'] for x in interfaces.values())
        def valid(r):
            return .8473*r*1.05*req['bus_pf']/1000<=tr and v*1000/(r*.95)<=sink
        for net in ('SDA','SCL'):
            resistors=[float(value) for k,value in parts.items() if k.startswith('R')
                        and {nets[k+'.1'],nets[k+'.2']}=={net,'VDD'}]
            if len(resistors)!=1:
                raise ValueError('每条总线应仅有一组上拉')
            r=resistors[0]
            a.le(net+' 上升时间',.8473*r*1.05*req['bus_pf']/1000,tr,'ns')
            a.le(net+' 灌电流上界',v*1000/(r*.95),sink,'mA')
            if not valid(r):
                feasible=[n for n in (1000,1200,1500,1800,2200,2700,3300,3900,4700,5100,6800,10000) if valid(n)]
                if feasible:
                    changes['pullup']=max(feasible)
        if 'pullup' in changes:
            adjustments.append(f"改用 {changes['pullup']} Ω 上拉")
        if 'regulate' in docs:
            available=docs['regulate'].bound('output_ma','Recommended Operating Conditions',
                                              r'(?:IOUT )?Output current','mA','max')
            a.le('两线上拉同时拉低的电流预算（不含芯片）',2*v*1000/(plan['pullup']*.95),available,'mA')
    report=a.report({d.ref:d.sources for d in docs.values()},nets)
    report.update(addresses={k:hex(n) for k,n in addresses_used.items()},netlist_sha256=facts['netlist_sha256'],
                  adjustments=adjustments,scope='onboard')
    revision=None
    if report['status']=='incompatible' and changes and not a.missing:
        revision={**deepcopy(plan),**changes}
    return report,revision
