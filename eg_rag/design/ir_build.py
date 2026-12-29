"""Resolve real parts and bind the model graph to both CAD export receipts."""
from collections import Counter
import json

from .board_checks import collect
from .catalog import discover
from .circuit_ir import BITS,DEVICES,OUTPUT,compile_spec,require
from .ir_checks import audit
from ..integrations import lcsc,pro


def pricing_hint(directory,text):
    # One part per board for planning only. Reprice the actual BOM and quantities before CAD.
    quotes=lcsc.catalog_quotes(dict(items=[dict(part=k) for k in DEVICES]),[],text,directory)
    return {key:dict(unit_cny=o['unit'],minimum=o['minimum'],stock=o['stock'],
                     snapshot=bool(o.get('snapshot')),checked=o['checked']) for key,o in quotes['parts'].items()}


def build(store,ir,text,session,approved=None):
    from .admission import bind_manual
    audit(ir,text,approved=approved)
    approved={k:v for k,v in (approved or {}).items() if any(p['value']==k for p in ir['parts'])}
    compile_spec(ir,approved=approved)
    modules={p['ref']:p['value'] for p in ir['parts'] if p['ref'].startswith('U')}
    catalog=discover(store,{DEVICES[key][0] for key in modules.values() if key not in approved})
    entries={item['part']:item for item in catalog['items']}
    docs,proofs,evidence={},{},{}
    cache={}
    for ref,key in modules.items():
        if key in approved:
            if key not in cache:
                doc,proof,hits=bind_manual(store,approved[key])
                cache[key]=(doc,proof)
                evidence.update(hits)
            docs[ref],proofs[ref]=cache[key]
            continue
        role,card=DEVICES[key]
        if key not in cache:
            bindings={}
            if role in ('sample','regulate'):
                entry=entries.get(key)
                require(entry and (entry['symbol'],entry['footprint'])==(card.symbol,card.footprint)
                        and entry.get('bits')==BITS.get(key) and entry.get('output_v')==OUTPUT.get(key),
                        key+' 缺少匹配的手册或 KiCad 符号')
                bindings[role]=entry
            limits,pins,hits=collect(store,dict(modules={role:key},bindings=bindings))
            cache[key]=(limits[role],pins[role])
            evidence.update(hits)
        docs[ref],proofs[ref]=cache[key]
    audit(ir,text,docs,approved=approved)
    quotes=lcsc.catalog_quotes(dict(items=[dict(part=k) for k in cache]),[],text,
                               store.knowledge.config_directory,counts=Counter(modules.values()),
                               bindings={k:v['native'] for k,v in approved.items()})
    require(not quotes['excluded'],'商城缺少符合用量的库存或报价 '+','.join(quotes['excluded']))
    from ..tools.retrieval import release_for_cad
    if release_for_cad() and store.emit:
        store.emit('retrieval_cache_released',reason='cad_memory_pressure')
    state=dict(ir=ir,approved=approved,text=text,docs=docs,proofs=proofs,evidence=evidence,quotes=quotes)
    for layout in range(2):
        result=store._attempt(dict(family='circuit_ir',ir=ir,layout=layout,approved=approved),session,multi=state)
        if result['status']=='verified':
            return result
        if not (result.get('pcb',{}).get('violations') or result.get('pcb',{}).get('unconnected_count')):
            break
    raise ValueError(result.get('error') or 'Circuit IR 工程核验失败')


def deliver(directory,record,state,spec,entries,lock):
    ir=state['ir']
    facts=json.loads((directory/'reports/engineering-facts.json').read_text('utf8'))
    checked=audit(ir,state['text'],state['docs'],facts,approved=state['approved'])
    for doc in state['docs'].values():
        state['evidence'].update(doc.used)
    record['fact_sources']['manuals']=state['proofs']
    record.update(admitted=state['approved'],circuit_ir=ir,electrical=checked,evidence=list(state['evidence'].values()),
                  selection={'purchase':state['quotes']['parts']})
    with lock:
        result=pro.generate(spec)
        pro.archive(result,spec,directory)
    record['pro']=result
    for key,name,data in [('admission','器件来源',state['approved']),('ir','Circuit IR',ir),('electrical','电气核验',checked),
                          ('selection','芯片采购',record['selection'])]:
        (directory/(key+'.json')).write_text(json.dumps(data,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf8')
        entries[key]=(key+'.json',name,'application/json')
    entries.update(pro=('pro.json','专业版核验','application/json'),
                   pro_project=('JLCEDA-Pro.zip','嘉立创专业版工程','application/zip'))
