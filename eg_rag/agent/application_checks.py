"""Closed engineering comparisons that require application text as well as numeric tables."""
import re

from ..tools.application_evidence import cached_passages, documents, rails, signal_ranges, stability_minimum
from ..tools.datasheet_values import AMOUNT, INTERVAL, amount, normalize
from ..tools.engineering_retrieval import MODEL, models
from .claim_support import document_parts
from .datasheet_delivery import FOLLOWUP, request_parts


def topic_for(question):
    if re.search(r'并(?:要求|判断|验证|核对|说明|给|分析)|同时|以及(?:给出|计算|判断|说明)|还[有要]|另外|还需[要做]|再(?:问|查|比较|判断|核对|给|分析)|寿命|功耗|可靠性',question):
        return None
    if re.search(r'设计|计算|生成|推荐.{0,5}型号|如何|为什么|波形|仿真|顺便|选型|替换',question):
        return None
    topics = []
    if '电容' in question and '有效' in question and '稳定' in question:
        topics.append('capacitance')
    if re.search(r'模拟开关|信号范围|信号电压',question) and re.search('覆盖|通过|超限',question):
        topics.append('signal')
    if re.search('共模',question) and re.search('ADC',question,re.I) and re.search('仅凭|只凭|只看',question):
        topics.append('swing')
    return topics[0] if len(topics)==1 else None


def capacitance(question, prior, hits):
    if '输出' not in question and not (FOLLOWUP.search(question) and '输出' in prior):
        return None
    if re.search('输入电容|最大允许|上限|ESR|纹波|漏电|串联|并联',question,re.I):
        return None
    minima = {}
    for text,cites in documents(hits):
        for value,label,_ in stability_minimum(text):
            minima[value] = label,cites
    if len(minima)!=1:
        return None
    minimum, (label,cites) = next(iter(minima.items()))
    actual = re.findall(r'(?:保证|实测|核算|最小|折算|实际|测得).{0,8}?有效(?:电容|容量|值)'
                        r'(?:只有|仅为|为|是|约为|=|有|达到)?\s*([\d.]+\s*[pnuμm]?F)\b',question,re.ASCII)
    if len(actual)==1 and sum(1 for m in AMOUNT.finditer(question) if amount(*m.groups())[0]=='F')==1 and not re.search(r'假如|如果|大概|约为|典型|标称|BOM',question,re.I):
        match = AMOUNT.fullmatch(actual[0])
        if not match or not re.search('满足|达标|合格|低于|符合',question):
            return None
        value = amount(*match.groups())[1]
        if value==minimum:
            # Some footnotes use strict > while the application text says >=.
            return None
        verdict = '低于' if value<minimum else '高于'
        status = '不满足' if value<minimum else '满足'
        return f'{status}这项下限要求。题设有效电容 {actual[0]} {verdict}应用章节给出的输出电容下限 {label}。{cites}'
    if (not re.search('标称|BOM',question,re.I) or not re.search('能|保证|能否|是否',question) or actual
            or re.search(r'有效(?:电容|容量|值)\s*(?:只有|为|是|=)?\s*[\d.]',question)):
        return None
    nominal = {}
    for hit in hits:
        spec = hit.get('spec') or {}
        if (re.search('recommended operating',spec.get('section',''),re.I)
                and re.search('output capacitor|output capacitance',spec.get('parameter',''),re.I)
                and 'min' in spec['limits'] and not spec.get('conditions') and not spec.get('footnotes')):
            value = f"{spec['limits']['min']} {spec['unit']}"
            match = AMOUNT.fullmatch(normalize(value))
            if match and amount(*match.groups())[0]=='F':
                nominal[value] = hit['id']
    if len(nominal)!=1:
        return None
    value,source = next(iter(nominal.items()))
    return (f'仅凭标称容量不能保证满足稳定性要求。推荐工作条件表中输出电容的最小值为 {value} [{source}]。'
            f'应用章节要求输出端实际可用电容至少为 {label} {cites}。'
            '\n\n请提供工作直流偏置、温度和容差下的最小有效容量，或提供电容料号和降额资料以便核对。')


def swing(question, prior, hits):
    if not re.search('缺|没定|未定|未知|没给',question) or re.search('多少|上限|下限|公式|选哪',question):
        return None
    evidence = [refs for text,refs in documents(hits)
                if re.search(r'output swing',text,re.I) and re.search(r'R\s*SENSE|sense resistor',text,re.I)
                and re.search(r'gain',text,re.I)]
    if not evidence:
        return None
    known = normalize((prior if FOLLOWUP.search(question) else '')+' '+question)
    fields = [
        ('分流电阻',r'(?:分流电阻|R_?sense)\s*(?:为|=)?\s*[\d.]+\s*[mμ]?(?:Ω|ohm)'),
        ('正负峰值电流',r'(?:电流|峰值)\s*(?:为|=)?\s*±\s*[\d.]+\s*m?A'),
        ('增益档',r'(?:增益|gain)\s*(?:为|=)?\s*\d+'),
        ('参考电平',r'(?:参考电平|V_?REF)\s*(?:为|=)?\s*[\d.]+\s*m?V'),
        ('ADC 线性输入范围',r'ADC.{0,12}?[\d.]+\s*V?\s*(?:到|至|~|-)\s*[\d.]+\s*V'),
        ('输出负载',r'(?:负载|R_?L)\s*(?:为|=)?\s*[\d.]+\s*[km]?(?:Ω|ohm|A)')]
    missing = [name for name,pattern in fields if not re.search(pattern,known,re.I)]
    if not missing:
        return None
    return ('不能。输入共模范围不能证明输出满足 ADC 线性输入范围。手册还要求结合采样电阻与增益检查输出摆幅。'
            + ' '.join(evidence[:2]) + '\n\n请补充' + '、'.join(missing)
            + '，再对照带载输出摆幅和 ADC 输入上下限核对。')


def signals(question, by_part):
    intervals = list(INTERVAL.finditer(question))
    if len(intervals)!=1 or re.search('带宽|电阻|电流|导通|漏电|温度|断电|掉电|时序|失真|精度|供电范围',question):
        return None
    a,u,b,v = intervals[0].groups()
    low,high = amount(a,u or v),amount(b,v)
    if low[0]!='V' or high[0]!='V' or low[2] or high[2] or low[1]>high[1]:
        return None
    mentions = [m for m in MODEL.finditer(question) if m[0].upper() in by_part]
    if len(mentions)!=len(by_part) or len({m[0].upper() for m in mentions})!=len(by_part):
        return None
    kept,gaps = [],[]
    for i,m in enumerate(mentions):
        part = m[0].upper()
        local = question[m.end():mentions[i+1].start() if i+1<len(mentions) else None]
        supply = rails(local)
        if not supply or not ('VDD' in supply or 'VCC' in supply):
            return None
        ranges = {}
        for text,refs in documents(by_part[part]):
            for start,end,_ in signal_ranges(text,supply):
                ranges[start,end] = refs
        conditions = '、'.join(f'{k}={v:g} V' for k,v in supply.items())
        if len(ranges)!=1:
            gaps.append(dict(block=i+1,part=part,bound_part=part,need='spec',
                             target=f'{part} 在 {conditions} 时是否覆盖 {intervals[0][0]}',
                             missing='该供电下的模拟信号范围',
                             query=f'{part} analog signal range signal path input/output voltage {conditions}'))
            continue
        (start,end),refs = next(iter(ranges.items()))
        verdict = '可覆盖' if start<=low[1]<=high[1]<=end else '不能覆盖'
        kept.append(dict(block=i+1,decision=True,verdict='conditional',
                         text=f'**{part}** 在 {conditions} 时，信号范围 {start:g} 至 {end:g} V，{verdict} {intervals[0][0]}。{refs}'))
    return dict(kept=kept,gaps=gaps,rejected=[]) if kept else None


def check_application(knowledge, question, prior, hits, emit):
    """Use only documents read this turn. Reopen matching pages by immutable digest."""
    topic = topic_for(question)
    parts = request_parts({'question':question,'previous_question':prior})
    if not topic or not 1<=len(parts)<=4 or (topic!='signal' and len(parts)!=1):
        return None
    grouped = {part:{} for part in parts}
    for key,hit in hits.items():
        named = document_parts(hit) & parts
        if len(named)==1 and hit.get('page'):
            grouped[next(iter(named))][key] = hit
    for part,items in grouped.items():
        versions = {(item.get('path'),item.get('document_hash')) for item in items.values()}
        if len(versions)!=1:
            return None
        path,digest = next(iter(versions))
        if path and digest:
            extra = cached_passages(knowledge,path,digest,topic)
            if extra:
                emit('tool_result',name='search_knowledge',arguments={'part':part,'query':topic,'path':path},
                     result=extra,purpose='application_check')
                items.update((item['id'],item) for item in extra)
                hits.update(items)
    question = normalize(question)
    if topic=='signal':
        return signals(question,{k:list(v.values()) for k,v in grouped.items()})
    scoped = list(next(iter(grouped.values())).values())
    answer = (capacitance if topic=='capacitance' else swing)(question,prior,scoped)
    if answer:
        return dict(kept=[dict(block=1,decision=True,verdict='conditional',text=answer)],gaps=[],rejected=[])
