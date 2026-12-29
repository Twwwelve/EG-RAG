"""Discover compatible KiCad parts, then require a matching manufacturer document."""
from contextlib import closing
from dataclasses import replace
from functools import lru_cache
from pathlib import Path
import json
import re

from .device_library import MODULES
from ..integrations.kicad import digest
from ..tools.electrical_limits import Limits, manual_rows
from ..tools.pin_tables import pin_proof

HOME = Path(__file__).resolve().parents[2]/'tools/kicad/10.0/share/kicad'
URL = re.compile(r'https?://www\.ti\.com/lit/ds/symlink/([a-z0-9-]+)\.pdf', re.I)


@lru_cache(maxsize=8)
def symbols(path, sha):
    """Only consider the installed, pinned KiCad library's simple single-unit parts."""
    raw = path.read_text('utf8')
    blocks = re.split(r'(?m)^\t\(symbol "',raw)[1:]
    data = {}
    for block in blocks:
        key = block.partition('"')[0]
        fields = dict(re.findall(r'\(property "([^"]+)" "([^"]*)"',block))
        base = re.search(r'\(extends "([^"]+)"',block)
        pins = re.findall(r'\(name "([^"]*)"[^\n]*\n(?:(?!\(name ").)*?\(number "(\d+)"',block,re.S)
        data[key] = (fields,base[1] if base else '',pins)
    return data


def scan(role, home=HOME):
    prototype = MODULES[role][0]
    lib = prototype.symbol.split(':')[0]
    path = home/'symbols'/(lib+'.kicad_sym')
    sha = digest(path)
    index = symbols(path,sha)
    fp,mod = prototype.footprint.split(':')
    footprint = home/'footprints'/(fp+'.pretty')/(mod+'.kicad_mod')
    labels = {str(i):v for i,v in enumerate(prototype.labels,1)}
    pads = re.findall(r'\(pad "(\d+)"',footprint.read_text('utf8'))
    if sorted(pads)!=sorted(labels):
        return
    for key,(fields,parent,pins) in index.items():
        if fields.get('Footprint')!=prototype.footprint or not re.fullmatch('[A-Z0-9]+',key):
            continue
        if parent and not pins:
            pins = index.get(parent,({},'',[]))[2]
        if len(pins)!=len(labels) or {pad:name for name,pad in pins}!=labels:
            continue
        url = URL.fullmatch(fields.get('Datasheet',''))
        if not url:
            continue
        known = next((c for c in MODULES[role] if c.symbol==lib+':'+key),None)
        source = known.source if known else url[0].replace('http:','https:')
        if role=='regulate' and source!=prototype.source:
            continue  # existing compensation and capacitor contract only applies to this family
        if role=='sample' and not re.search(r'\bI2C\b',fields.get('Description',''),re.I):
            continue
        yield dict(key=key,symbol=lib+':'+key,role=role,source=source,
                   footprint=prototype.footprint,description=fields.get('Description',''),
                   library_sha256=sha,footprint_sha256=digest(footprint))


def card(entry):
    proto = MODULES[entry['role']][0]
    return replace(proto,part=entry['part'],symbol=entry['symbol'],source=entry['source'],
                   aliases=tuple(entry['aliases']),supply=tuple(entry['supply']))


def evidence(store,url):
    query = url.split('/')[-1].split('.')[0]+' pin functions supply voltage gain error resolution'
    anchor = store._lookup('build_topology_project','read_url',url=url,query=query,limit=8)['evidence'][0]
    with closing(store.knowledge.connect()) as db:
        rows = db.execute("""SELECT c.* FROM chunks c JOIN documents d ON c.path=d.path
               WHERE c.path=? AND d.hash=? AND (c.page<=12 OR c.text LIKE '%Active%' OR c.text LIKE '%Production%'
               OR c.text LIKE '%Device Nomenclature%' OR c.text LIKE '%nominal output voltage%')
               ORDER BY c.page,c.line""",(anchor['path'],anchor['document_hash']))
        hits = [store.knowledge.evidence(db,r) for r in rows]
    return [h for h in hits if not h.get('spec')], manual_rows(store.knowledge,anchor)


def extract(item,hits,rows,*,native=False):
    lines = [(' '.join(line.split()),h) for h in hits for line in h['text'].splitlines()]
    for left,right in zip(hits,hits[1:]):
        if (left['page']==right['page'] and left['document_hash']==right['document_hash']
                and left['text'].rstrip().endswith('Active') and right['text'].lstrip().startswith('Production')):
            text=left['text'].rstrip().splitlines()[-1]+' '+right['text'].lstrip().splitlines()[0]
            lines.append((' '.join(text.split()),dict(left,continuation=right['id'])))
    source = {}
    def match(key,pattern):
        found = [(m.groups(),h,line) for line,h in lines if (m:=re.fullmatch(pattern,line,re.I))]
        if len({v for v,h,line in found})!=1:
            raise ValueError(key+' 缺失或有歧义')
        values,h,line = found[0]
        source[key]=dict(id=h['id'],page=h['page'],hash=h['document_hash'],condition=line)
        if 'continuation' in h:
            source[key]['continuation']=h['continuation']
        return values
    part,package,count=match('order',re.escape(item['key'])+r'(R) Active Production [\w-]+ \(([A-Z]+)\) \| (\d+) .*')
    part=item['key']+part
    role=item['role']
    if not item['key'].endswith(package) or int(count)!=len(MODULES[role][0].pins):
        raise ValueError('封装与订货号冲突')
    doc=Limits(rows,part)
    lo,hi=doc.supply(role=='regulate')
    if not lo or not hi:
        raise ValueError('缺推荐供电范围')
    alias=URL.fullmatch(item['source'])[1].upper()
    entry=dict(item,part=part,aliases=[alias,item['key']],sources=source,supply=[lo,hi])
    source.update(doc.sources)
    if role=='sample':
        bits,=match('bits',r'Resolution \(no missing codes\) (\d+) Bits')
        fsr,temp,typ,limit=match('gain',r'Gain error(?:\(\d+\))? FSR = ±([\d.]+)V, TA = ([\d.]+)°C ([\d.]+)% ([\d.]+)%')
        vdd,rate=match('condition',r'at VDD = ([\d.]+)V, data rate = (\d+)SPS, and full-scale input[- ]voltage range .*')
        voltage,power=match('power',r'PD Power dissipation VDD = ([\d.]+) ?V ([\d.]+) mW')
        if float(vdd)!=float(voltage) or float(typ)>float(limit):
            raise ValueError('工况不一致')
        entry.update(bits=int(bits),fsr=float(fsr),gain_error_pct=float(limit),temp_c=float(temp),
                     reference_v=float(vdd),reference_sps=int(rate),power_mw=float(power))
    else:
        output=re.search(r'Fixed Output ([\d.]+)V\b',item['description'],re.I)
        family,=match('nomenclature',r'([A-Z]+\d+)xx\(x\)\w+.*')
        match('encoding',r'xx\(x\) is the nominal output voltage.*resolution of 100mV, two digits are used.*')
        digits=item['key'][len(family):][:2]
        if not output or not item['key'].startswith(family) or float(output[1])!=int(digits)/10:
            raise ValueError('输出电压编码不一致')
        v=float(output[1])
        if not (1.2 if native else 2.5)<=v<=3.3:
            raise ValueError('输出不在已验证的电源范围')
        entry.update(output_v=v,supply=[max(lo,round(v+.3,3)),hi])
    proof=pin_proof(card(entry),hits)
    if proof['status']!='matched':
        raise ValueError('未获得完整封装引脚表')
    entry['pins']=proof
    return entry


def discover(store,roles):
    items, failures, docs = [],[],{}
    for role in ('sample','regulate'):
        if role not in roles:
            continue
        for item in scan(role):
            url=item['source']
            if url not in docs:
                if len(docs)>=8:
                    failures.append([item['key'],'检索预算已满'])
                    continue
                try:
                    docs[url]=evidence(store,url)
                except (OSError,ValueError,IndexError,KeyError) as exc:
                    if getattr(exc,'agent_control',False):
                        raise
                    docs[url]=None
            try:
                if docs[url] is None:
                    raise ValueError('原厂文档不可用')
                items.append(extract(item,*docs[url]))
            except ValueError as exc:
                failures.append([item['key'],str(exc)])
    return dict(items=items,rejected=failures,quotes=json.loads(Path(__file__).with_name('quotes.json').read_text('utf8')))
