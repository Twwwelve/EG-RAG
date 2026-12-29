"""Join real CAD identities, manufacturer limits and public shop offers per request."""
import math
import re

from . import catalog
from .circuit_ir import DEVICES, OUTPUT, require
from ..integrations import lcsc, pro
from ..integrations.kicad import digest
from ..tools.electrical_limits import Limits
from ..tools.engineering_retrieval import models


# Each class declares supported electrical semantics, not product numbers.
AMP={'OUT':'out','V-':'gnd','VSS':'gnd','GND':'gnd','V+':'vdd','VDD':'vdd',
     'IN+':'plus','+IN':'plus','+':'plus','IN-':'minus','-IN':'minus','-':'minus'}
LDO={'OUT':'out','GND':'gnd','IN':'vin','EN':'enable','NC':'nc'}
SIDES={'out':'right','plus':'left','minus':'left','gnd':'down','vdd':'up'}
FP='Package_TO_SOT_SMD:SOT-23-5'


def codes(text):
    return sorted(set(re.findall(r'(?<![A-Z0-9])C\d{4,10}(?![A-Z0-9])',text.upper())))


def targets(text):
    known={a for key,(_,dev) in DEVICES.items() for a in (key,*dev.aliases)}
    terms=sorted(m for m in models(text)-known if re.fullmatch('[A-Z0-9]{3,32}',m))
    terms.extend(c for c in codes(text) if c not in {p['code'] for p in pro.LIB.values()})
    if re.search('零漂|自动调零',text) and not terms:
        lib=catalog.HOME/'symbols/Amplifier_Operational.kicad_sym'
        for key,(fields,_,_) in catalog.symbols(lib,digest(lib)).items():
            if (fields.get('Footprint')==FP and catalog.URL.fullmatch(fields.get('Datasheet',''))
                    and re.search('zero[- ]drift',fields.get('Description',''),re.I)):
                terms.append(key.split('x')[0])
    if re.search(r'稳压|降至|降到|LDO|电源轨',text,re.I):
        volts=set()
        for match in re.finditer(r'(\d+(?:\.\d+)?)\s*(?:[vV]|伏)',text):
            before=text[:match.start()].split('，')[-1][-18:]
            after=text[match.end():match.end()+12]
            if (re.search('稳压|降至|降到|输出电源|LDO|电源轨',before,re.I)
                    or re.match(r'\s*的?\s*(?:稳压|LDO|电源轨|电源域)',after,re.I)):
                volts.add(float(match[1]))
        volts-=set(OUTPUT.values())
        if any(1.2<=v<=3.3 for v in volts):
            for item in catalog.scan('regulate'):
                hit=re.search(r'Fixed Output ([\d.]+)V\b',item['description'],re.I)
                if hit and float(hit[1]) in volts:
                    terms.append(item['key']+'R')
    return list(dict.fromkeys(terms))[:8]


def clean(s):
    return s.upper().strip().replace('−','-').replace('–','-')


def native_pins(dev):
    require(dev['package']=='SOT-23-5' and re.fullmatch('[A-Z0-9]+DBV[RT]',dev['mpn'])
            and re.fullmatch('C[0-9]+',dev['code']) and dev['manufacturer'].startswith('TI('),
            '不支持的厂商、封装或订货型号')
    require(len(dev['pins'])==len(dev['pads'])==5 and
            {p[0] for p in dev['pins']}=={p[0] for p in dev['pads']}==set('12345'),'引脚/焊盘编号不完整')
    pad={n:(x,y) for n,x,y in dev['pads']}
    # The DBV land pattern has three pads on one side and two on the opposite side.
    for a,b in [('1','2'),('2','3'),('4','5'),('1','5'),('3','4')]:
        expected=.95 if b in ('2','3') else 1.9 if a=='4' else 2.4
        tolerance=.35 if expected==2.4 else .06
        require(abs(math.dist(pad[a],pad[b])*.0254-expected)<tolerance,'焊盘间距与 DBV 不符')
    x,y=pad['1']
    dx,dy=pad['3'][0]-x,pad['3'][1]-y
    require(dx*(pad['5'][1]-y)-dy*(pad['5'][0]-x)>0 and
            math.dist(pad['1'],pad['3'])*.0254>1.84,'焊盘顺序镜像或折叠')
    labels=[clean(s) for _,s in sorted(dev['pins'])]
    names=LDO if 'EN' in labels else AMP
    roles=[names.get(s) for s in labels]
    require(set(roles)==set(names.values()),'引脚功能超出核验范围')
    return roles


def opamp_symbol(mpn,roles):
    path=catalog.HOME/'symbols/Amplifier_Operational.kicad_sym'
    symbols=catalog.symbols(path,digest(path))
    matches=[]
    for key,(fields,parent,pins) in symbols.items():
        if fields.get('Footprint')!=FP or not re.fullmatch('[A-Za-z0-9]+',key):
            continue
        if not re.fullmatch(key.replace('x','[A-Z0-9]')+'[RT]',mpn):
            continue
        url=catalog.URL.fullmatch(fields.get('Datasheet',''))
        if not url or not mpn.startswith(url[1].upper()):
            continue
        if parent and not pins:
            pins=symbols[parent][2]
        labels=[label for label,n in sorted(pins,key=lambda p:p[1])]
        if sorted(n for _,n in pins)!=list('12345') or [AMP.get(clean(s) or 'OUT') for s in labels]!=roles:
            continue
        matches.append(dict(part=mpn,role='amplify',aliases=[url[1].upper(),mpn[:-1]],
                     symbol='Amplifier_Operational:'+key,footprint=FP,library_sha256=digest(path),
                     source=url[0].replace('http:','https:'),pinmap=[[k,label,SIDES[k]] for k,label in zip(roles,labels)]))
    require(len(matches)==1,mpn+' 缺少唯一匹配的 KiCad 符号')
    return matches[0]


def pages(hits):
    grouped={}
    for h in hits:
        if not h.get('spec'):
            grouped.setdefault(h['page'],[]).append(h)
    for chunks in grouped.values():
        yield sorted(chunks,key=lambda x:x['line'])


def opamp_manual(entry,hits):
    """Read only a package-labelled pin column, never infer it from desired pin numbers."""
    part=entry['part']
    series=entry['aliases'][0]
    proof=None
    sources={}
    limits=set()
    functions={}
    require(len({h['document_hash'] for h in hits})==1,'原厂文档缺失或包含多个版本')
    for chunks in pages(hits):
        for index,h in enumerate(chunks):
            text=clean(h['text'])
            joined=text
            if index+1<len(chunks):
                joined+='\n'+clean(chunks[index+1]['text'])
            feature=re.search(r'\bRAIL-TO-RAIL INPUT(?:/| AND )OUTPUT\b',text)
            if feature and h['page']==1:
                sources['rail_to_rail']=dict(page=h['page'],hash=h['document_hash'],id=h['id'],condition=feature[0])
            drift=re.search(r'(?m)^(?:[^.\n]{0,120}\b)?ZERO[- ]DRIFT(?: SERIES|:)',text)
            if drift and h['page']==1:
                sources['zero_drift']=dict(page=h['page'],hash=h['document_hash'],id=h['id'],condition=drift[0].strip())
            order=re.search(r'(?m)^\s*'+part+r'\s+ACTIVE\s+PRODUCTION\s+SOT-23\s+\(DBV\)\s*\|\s*5\b',joined)
            extra={'continuation':chunks[index+1]['id']} if index+1<len(chunks) else {}
            if order:
                sources['order']=dict(page=h['page'],hash=h['document_hash'],id=h['id'],condition=order[0].strip(),**extra)
            section=re.search(r'RECOMMENDED OPERATING CONDITIONS\s+(?:OVER [^\n]*\n\s*)?(?:MIN\s+(?:NOM\s+)?MAX\s+UNIT)',joined)
            if section:
                raw=' '.join(joined[section.end():].split())
                m=re.match(r'(?:VS )?SUPPLY VOLTAGE(?:, VS| \(VS = \[V\+\] - \[V-\]\))? ([\d.]+) ([\d.]+) V\b',raw)
                if not m:
                    m=re.match(r'\(V\+\) - \(V-\) SUPPLY VOLTAGE ([\d.]+) \(±[\d.]+\) ([\d.]+) \(±[\d.]+\) V\b',raw)
                if not m:
                    m=re.match(r'\(V\+\) - \(V-\) SUPPLY VOLTAGE ±[\d.]+ \(([\d.]+)\) ±[\d.]+ \([\d.]+\) ±[\d.]+ \(([\d.]+)\) V\b',raw)
                if m:
                    limits.add(tuple(map(float,m.groups())))
                    sources['supply']=dict(page=h['page'],hash=h['document_hash'],id=h['id'],condition=m[0],**extra)
            title=re.search(r'PIN FUNCTIONS:\s*'+series+r'\b',text)
            if not title:
                continue
            table=joined[title.end():].split('PIN FUNCTIONS:')[0]
            header=re.search(r'\bNAME\s+([^\n]+)',table)
            if not header:
                continue
            keys=header[1].split()
            columns=[i for i,key in enumerate(keys) if key in ('DBV','SOT','SOT-23')]
            if not columns and re.search(r'\bSOT-23,',table[:header.start()],re.M) and keys[0]=='SC70':
                columns=[0]  # two package names share the left column
            if len(columns)!=1:
                continue
            col=columns[0]
            found={}
            rows=re.finditer(r'(?m)^[ \t]*([A-Z+-]+)((?:\s+\d+\b){'+str(col+1)+r'})',table[header.end():])
            for row in rows:
                if row[1] not in AMP:
                    continue
                pad=row[2].split()[col]
                require(pad not in found,'重复的手册脚号')
                found[pad]=row[1]
                if len(found)==5:
                    break
            if set(found)!=set('12345'):
                continue
            require(not functions or found==functions,'手册不同表格引脚冲突')
            functions=found
            proof=dict(status='matched',part=part,column='SOT-23 / DBV',functions=functions,
                       source_id=h['id'],document_hash=h['document_hash'],page=h['page'],url=entry['source'])
            if index+1<len(chunks):
                proof['continuation']=chunks[index+1]['id']
    require(proof and 'order' in sources and len(limits)==1,part+' 原厂订货号、推荐供电或引脚列不明确 '+','.join(sources))
    require(all(AMP[functions[str(i)]]==row[0] for i,row in enumerate(entry['pinmap'],1)),part+' 原厂与器件库脚号冲突')
    lo,hi=limits.pop()
    require(0<lo<hi and math.isfinite(hi),'推荐供电范围无效')
    entry.update(sources=sources,supply=[lo,hi],pins=proof)
    return entry


def qualify(store,dev):
    key=dev['mpn']
    roles=native_pins(dev)
    if 'enable' in roles:
        item=next((t for t in catalog.scan('regulate') if t['key']==key[:-1]),None)
        require(item is not None,key+' 未找到兼容的稳压器符号')
        hits,rows=catalog.evidence(store,item['source'])
        entry=catalog.extract(item,hits,rows,native=True)
        entry['pinmap']=[list(t) for t in catalog.card(entry).pins]
        require(entry['part']==key and [p[0] for p in entry['pinmap']]==roles
                and dev['output'].upper()==f"{entry['output_v']:g}V",'稳压器脚号或输出电压冲突')
    else:
        entry=opamp_symbol(key,roles)
        hits,_=catalog.evidence(store,entry['source'])
        opamp_manual(entry,hits)
        require('rail_to_rail' in entry['sources'],'当前放大器核验需要原厂轨到轨输入输出声明')
        if dev['supply']:
            values=re.fullmatch(r'([\d.]+)V~([\d.]+)V',dev['supply'])
            require(values and list(map(float,values.groups()))==entry['supply'],'推荐供电与器件库不符')
    fp=catalog.HOME/'footprints/Package_TO_SOT_SMD.pretty/SOT-23-5.kicad_mod'
    require(sorted(re.findall(r'\(pad "(\d+)"',fp.read_text('utf8')))==list('12345'),'KiCad 焊盘有误')
    entry['footprint_sha256']=digest(fp)
    entry['native']={k:dev[k] for k in ('mpn','code','package','symbol','footprint')}
    entry['aliases'].append(dev['code'])
    entry['geometry']=dev
    return entry


def discover(store,text):
    try:
        queries=targets(text)
    except (ValueError,OSError) as exc:
        return {},['本地器件库查询失败 '+type(exc).__name__]
    if not queries:
        return {},[]
    accepted={}
    errors=[]
    from .chat import BUILD_LOCK
    from ..tools.retrieval import release_for_cad
    release_for_cad()
    try:
        with BUILD_LOCK:
            found=pro.search_devices(queries)
    except (ValueError,OSError) as exc:
        return {},['嘉立创器件库查询失败 '+type(exc).__name__]
    for dev in found:
        key=dev['mpn']
        if key in DEVICES or key in accepted:
            continue
        try:
            entry=qualify(store,dev)
            quote=lcsc.catalog_quotes(dict(items=[dict(part=key)]),[],text,store.knowledge.config_directory,
                                      bindings={key:entry['native']})['parts'].get(key)
            require(quote is not None and quote.get('brand',dev['manufacturer'])==dev['manufacturer'],'缺少可核验的同厂在售报价')
            entry['offer']=quote
            accepted[key]=entry
        except (KeyError,ValueError,OSError,IndexError,TypeError) as exc:
            if getattr(exc,'agent_control',False):
                raise
            reason=str(exc)[:170] if isinstance(exc,ValueError) and str(exc).startswith('Circuit IR ·') else type(exc).__name__
            errors.append(key+' '+reason)
    if not accepted and not errors:
        errors.append('没有符合厂商和封装约束的器件')
    return accepted,errors


def bind_manual(store,entry):
    """Recheck the indexed revision when the selected component enters CAD."""
    proof=entry['pins']
    kb=store.knowledge
    require(all(s['hash']==proof['document_hash'] for s in entry['sources'].values()),'器件参数与引脚不属于同一版本')
    ids=[proof['source_id'],proof.get('continuation')]
    for source in entry['sources'].values():
        ids.extend([source['id'],source.get('continuation')])
    hits={i:kb.read(i) for i in ids if i}
    require(all(h['document_hash']==proof['document_hash'] and entry['source'] in (h.get('source_url'),h.get('url'))
                for h in hits.values()),'原厂手册已更新，需重新核对器件')
    doc=Limits(list(hits.values()),entry['part'])
    doc.sources=entry['sources']
    doc.recommended=(entry['supply'] if entry['role']=='amplify' else
                     [doc.sources['input_min']['value'],doc.sources['input_max']['value']])
    return doc,proof,hits


def prompt(accepted,errors):
    rows=[]
    for key,e in accepted.items():
        desc='固定输出 '+str(e['output_v'])+' V' if 'output_v' in e else '同相运放'
        if 'zero_drift' in e.get('sources',{}):
            desc+='（零漂）'
        rows.append(f"{key} / {e['native']['code']}（value 只填订货型号） ({','.join(p[0] for p in e['pinmap'])}) {desc} 供电 {e['supply']} V，库存 {e['offer']['stock']}，参考单价 {e['offer'].get('unit','待复核')} 元")
    return ('\n本轮经手册、商城及双 CAD 库核对的扩展器件，括号内按实际脚号顺序。优先按要求选择，'
            '同类器件脚号可能不同，严格照所选型号接线。指定系列缺货或未核实须说明，不准擅自替换。\n'
            +'\n'.join(rows+errors)) if rows or errors else ''
