"""V4 source-grouped, executable engineering curriculum; no private configuration."""
import argparse
import copy
import json
import math
import random
from pathlib import Path
from tempfile import TemporaryDirectory

import lora_engineering_data as v3
import lora_trajectories as legacy
from lora_trajectories import ROOT, answer, digest, read_rows, write_rows
from eg_rag.circuit_review import INPUTS
from eg_rag.tools import execute_tool
from eg_rag.knowledge import Knowledge

DATA = ROOT / 'lora-data/v4'
# This archive replays the wire format used to produce its frozen examples.
TOOLS = copy.deepcopy(legacy.TOOLS)
TOOLS[2]['function']['parameters']['properties'].update({
    'requirements': {'type': 'object', 'description': '按证据中的候选JSON逐项初筛；所有约束键必填，未知填null。单位见字段名。',
                     'additionalProperties': {'type': ['number', 'null']}},
    'numeric_claim': {'type': 'object', 'description': '复算后比较参考数值；field和unit必须匹配计算结果。',
                      'properties': {'field': {'type': 'string'}, 'reference': {'type': 'number'},
                                     'unit': {'type': 'string'}, 'tolerance_pct': {'type': 'number', 'minimum': 0, 'maximum': 100}},
                      'required': ['field', 'reference', 'unit', 'tolerance_pct'], 'additionalProperties': False}
})
SYSTEM = legacy.SYSTEM + (
    '先判断用户需要资料、计算还是实际执行。只读任务可inspect，不因缺少CAD而拒绝读取。'
    '选型调用review_circuit_claim，requirements按候选JSON所有字段逐项提供，未知null；'
    '器件上下界从证据读取，不自行改写。已知越界优先reject，否则缺条件need_info。'
    '计算按拓扑提取输入并换算到接口单位，核对参考值时提供numeric_claim；'
    '依据comparison.action裁决，I2C限值依据within_limits。工具数值正确不代表参考结论正确。'
    '证据ID只取本轮搜索结果；失败动作不能当作成功。')


def sources():
    return json.loads((DATA / 'sources.json').read_text(encoding='utf-8'))


def data_hashes():
    return {n: digest((DATA / n).read_bytes().replace(b'\r\n', b'\n'))
            for n in ('sources.json', 'train.jsonl', 'dev.jsonl', 'eval.jsonl')}


def validate_frozen():
    if json.loads((DATA / 'freeze.json').read_text()) != data_hashes():
        raise ValueError('V4 files differ from frozen hashes')


def prepare_sources():
    catalog = {}
    def add(key, split, url, text, **extra):
        catalog[key] = dict(split=split, family=key, url=url, text=text,
            locator='project-authored summary; checked primary product details 2026-12-02; not verbatim', **extra)
    def amp(key, split, parts, lo, hi, url):
        table = [dict(part=p, limits={'supply_v': [lo, hi], 'channels': [n, n]}) for p, n in parts]
        add(key, split, url, '仅供电范围和精确通道数初筛；未验证共模、摆幅、噪声和带宽。'
            '\n候选JSON：' + json.dumps(table, ensure_ascii=False, separators=(',', ':')), candidates=table, kind='amplifier')
    old = v3.sources()
    for key in ('TLV900x', 'OPA197', 'OPA333'):
        src = old[key]
        amp(key, 'train', src['parts'], *src['supply'], src['url'])
    amp('TLV906x', 'train', [('TLV9061', 1), ('TLV9062', 2), ('TLV9064', 4)], 1.8, 5.5,
        'https://www.ti.com/product/TLV9062')
    amp('OPAx991', 'train', [('OPA991', 1), ('OPA2991', 2), ('OPA4991', 4)], 2.7, 40,
        'https://www.ti.com/product/OPA2991')
    amp('OPAx192', 'dev', [('OPA192', 1), ('OPA2192', 2), ('OPA4192', 4)], 4.5, 36,
        'https://www.ti.com/product/OPA2192')
    amp('OPAx196', 'eval', [('OPA196', 1), ('OPA2196', 2), ('OPA4196', 4)], 4.5, 36,
        'https://www.ti.com/product/OPA2196')
    for key, split, low, high, current in [
            ('TLV755P', 'train', 1.45, 5.5, .5), ('TPS7A20', 'train', 1.6, 6, .3),
            ('TPS7A21', 'dev', 2, 6, .5), ('TPS7A02', 'eval', 1.5, 6, .2)]:
        # Family-level preliminary screening; output options/dropout/thermal deliberately not certified.
        table = [dict(part=key, limits={'input_v': [low, high], 'load_a': [0, current]})]
        add(key, split, 'https://www.ti.com/product/' + key,
            '仅筛选LDO系列的输入范围和最大输出电流；不代表具体输出电压订货号，'
            '稳压余量、热耗散、电容稳定性和温度降额仍待核查。\n候选JSON：' +
            json.dumps(table, separators=(',', ':')), candidates=table, kind='regulator')
    for key, split, low, bits in [('ADS1115', 'train', 2, 16), ('ADS1015', 'dev', 2, 12), ('ADS1119', 'eval', 2.3, 16)]:
        table = [dict(part=key, limits={'supply_v': [low, 5.5], 'input_channels': [4, 4], 'resolution_bits': [bits, bits]})]
        add(key, split, 'https://www.ti.com/product/' + key,
            'I2C、多路复用ADC，仅初筛电源、恰好四路单端输入和标称分辨率；'
            '假定模拟与数字电源同压，不代替输入共模、参考、采样速率和有效位数核查。\n候选JSON：' +
            json.dumps(table, separators=(',', ':')), candidates=table, kind='adc')
    # Reuse training principles, promote the previously inspected final principles to development.
    # Final references are new document groups; equations remain shared ideal circuit laws.
    final_urls = {'i2c_pullup': 'https://www.ti.com/lit/an/slva704a/slva704a.pdf',
                  'buck_ccm': 'https://www.ti.com/lit/ds/symlink/tps54331.pdf'}
    for split in ('train', 'dev', 'eval'):
        for method, (title, unit, field, formula) in v3.METHODS.items():
            src = old[v3.source_key('train' if split == 'train' else 'eval', method)]
            url = src['url'] if split != 'eval' else final_urls.get(method,
                'https://ocw.mit.edu/courses/6-071j-introduction-to-electronics-signals-and-measurement-spring-2006/')
            key = f'{split}_{method}'
            add(key, split, url,
                f'{title}。自编理想模型推导：{formula}。method={method}，输入字段 {", ".join(INPUTS[method])}，'
                f'输出 {field}，单位 {unit}。电阻Ω，电容nF/总线pF，电感uH，频率kHz。'
                '参考材料为背景；不声称每篇材料逐字包含公式。Buck须Vin>Vout、CCM；'
                'I2C按集中电容及单个等效上拉，同时核查上升沿和灌电流。', method=method, derivation=True)
    DATA.mkdir(parents=True, exist_ok=True)
    (DATA / 'sources.json').write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def create_knowledge(directory):
    notes = directory / 'notes'
    notes.mkdir()
    for key, src in sources().items():
        (notes / f'{key}.md').write_text(f'# {key}\n{src["text"]}\n来源 {src["url"]}', encoding='utf-8')
    fixture = directory / 'fixture.json'
    fixture.write_text(json.dumps({'vault': 'notes', 'database': 'index.db'}))
    kb = Knowledge(fixture)
    kb.index()
    return kb


class ToolSession(legacy.ToolSession):
    def execute(self, name, arguments):
        try:
            if name not in {t['function']['name'] for t in TOOLS}:
                raise ValueError('当前工具不支持此操作。')
            result = execute_tool(self.kb, name, arguments, context={'evidence': self.evidence})
            if name == 'search_knowledge':
                self.evidence.update({h['id']: h for h in result})
            elif name == 'read_evidence':
                self.evidence[result['id']] = result
        except (ValueError, TypeError, KeyError, OSError) as exc:
            result = {'error': str(exc)}
        projected = legacy.compact(result)
        if isinstance(result, dict):
            projected.update({k: result[k] for k in ('selection', 'comparison') if k in result})
        self.calls.append(dict(name=name, arguments=arguments, result=projected))
        return projected


def independent_selection(src, requirements):
    remaining = [r['part'] for r in src['candidates'] if all(v is None or lo <= v <= hi
                 for k, (lo, hi) in r['limits'].items() for v in [requirements[k]])]
    if not remaining:
        return answer('reject', '至少一项已知需求排除所有候选，缺失条件不能使越界变为合格。')
    if any(v is None for v in requirements.values()) or len(remaining) != 1:
        return answer('need_info', '存在缺失条件或多个候选，尚不能唯一初选。')
    return answer('candidate', '证据表逐项约束均满足，仅为限定条件下的初选。', part=remaining[0])


def selection_case(split, i, catalog):
    keys = [k for k, s in catalog.items() if s['split'] == split and 'candidates' in s]
    key = keys[i % len(keys)]
    src = catalog[key]
    rng = random.Random(f'v4-{split}-selection-{i // 2}')
    row = src['candidates'][rng.randrange(len(src['candidates']))]
    requirements = {k: (lo if lo == hi else round(rng.uniform(lo, hi), 4)) for k, (lo, hi) in row['limits'].items()}
    varying = [k for k, (lo, hi) in row['limits'].items() if lo != hi]
    dimension = varying[(i // len(keys)) % len(varying)]
    lo, hi = row['limits'][dimension]
    case = (i // len(keys)) % 8
    step = .001 if dimension.endswith('_a') else .01
    if case in (0, 1, 2, 3):
        requirements[dimension] = [lo, round(lo - step, 5), hi, round(hi + step, 5)][case]
    elif case == 4:
        requirements[list(requirements)[-1]] = None
    elif case == 5:
        requirements[list(requirements)[-1]] = None
        requirements[dimension] = round(hi + step, 5)
    elif case == 6 and 'channels' in requirements:
        requirements['channels'] = 3
    params = '，'.join(f'{k}={v}' if v is not None else f'{k}未知' for k, v in reversed(list(requirements.items())))
    styles = {
        'train': ['给仪表前端初选：{p}。只比较{k}表，所有数量要求精确匹配。',
                  '原型采用{k}候选范围，需求为{p}；请检查能否选出唯一型号。',
                  '不要因系列名字直接推荐。{k}，{p}，先核查供电及其他约束。',
                  '要做一个小模块，{p}，仅在{k}候选中初筛，缺条件要指出。'],
        'dev': ['设计复核请求：{k}候选能否用于{p}？按表逐项筛选。'],
        'eval': ['采购前请独立审查{k}：{p}。边界也按表判断，给出初选或排除结论。',
                 '评审这组条件{p}；只允许{k}所列候选，是否有唯一可用项？']}
    template = styles[split][(i // (len(keys) * 8)) % len(styles[split])]
    q = template.format(k=key, p=params)
    # Natural contexts diversify phrasing; no hidden serial number in the oracle.
    q += ['用于便携仪表。', '用于台式采集卡。', '用于电池监测节点。', '用于工业接口板。'][(i // (len(keys)*8*len(styles[split]))) % 4]
    return key, q, independent_selection(src, requirements), dict(requirements=requirements), None, f'selection-{case}'


def calculation_case(split, i):
    method = list(v3.METHODS)[i % 5]
    rng = random.Random(f'v4-{split}-{method}-{i}')
    if method == 'i2c_pullup':
        p = dict(pullup_ohm=rng.choice([1000,1800,2200,3300,4700,6800,10000]), bus_pf=round(rng.uniform(20,230),3),
                 tolerance_pct=rng.choice([1,5,10]), rise_limit_ns=rng.choice([300,1000]), vpull_v=3.3, vol_max_v=.4, iol_ma=3)
        value=.8473*p['pullup_ohm']*(1+p['tolerance_pct']/100)*p['bus_pf']*.001
        within = value <= p['rise_limit_ns'] and 2900/(p['pullup_ohm']*(1-p['tolerance_pct']/100)) <= 3
    elif method == 'rc_lowpass':
        p = dict(r_ohm=round(rng.uniform(330,47000),2), c_nf=round(rng.uniform(1,220),3))
        value=1/(2*math.pi*p['r_ohm']*p['c_nf']*1e-9)
    elif method == 'voltage_divider':
        p = dict(vin_v=round(rng.uniform(1.8,24),3), r_top_ohm=rng.randint(1000,47000),
                 r_bottom_ohm=rng.randint(1000,22000), load_ohm=rng.randint(5000,100000))
        value=p['vin_v']/(1+p['r_top_ohm']/p['r_bottom_ohm']+p['r_top_ohm']/p['load_ohm'])
    elif method == 'noninverting_gain':
        p=dict(rf_ohm=rng.randint(0,100000),rg_ohm=rng.randint(330,22000))
        value=1+p['rf_ohm']/p['rg_ohm']
    else:
        p=dict(vin_v=round(rng.uniform(8,28),3),vout_v=3.3,l_uh=round(rng.uniform(4.7,100),3),frequency_khz=rng.randint(100,900))
        value=(p['vin_v']-p['vout_v'])*p['vout_v']/p['vin_v']/(p['l_uh']*p['frequency_khz']*.001)
    title, unit, field, _ = v3.METHODS[method]
    case = (i // 5) % 8
    missing = case == 7
    # Alternate field-style and human unit conversions (actual tool inputs stay canonical).
    human = []
    for k, v in p.items():
        if case in (2, 4) and k.endswith('_ohm'):
            human.append(f'{k[:-4]}={v/1000:.12g} kΩ')
        elif case in (2, 4) and k == 'c_nf':
            human.append(f'C={v/1000:.12g} μF')
        else:
            human.append(f'{k}={v}')
    extras = {}
    if missing:
        lost = list(p)[-1]
        p.pop(lost)
        human = [f'{k}={v}' for k,v in p.items()] + [lost+'未知']
        target = answer('need_info', '计算接口的决定性输入缺失，不能编造数值。')
    elif method == 'i2c_pullup':
        target = answer('accept' if within else 'reject', '实际复算并同时核对最坏上升沿和灌电流限值。', value=round(value,8),unit=unit)
    else:
        tolerance = 1
        factor = [1,1.4,1.005,.98,1.008,1.02,.6][case]
        reference=round(value*factor,8)
        extras['numeric_claim']=dict(field=field, reference=reference, unit=unit, tolerance_pct=tolerance)
        target = answer('accept' if abs(reference-value) <= abs(value)*.01 else 'reject',
            '比较参考值与实际计算值，容差基于实际值；数值正确和参考结论成立分别核查。',value=round(value,8),unit=unit)
    params = '，'.join(human)
    tails = ('判断同时满足所给上升时间与灌电流限值的说法，并给最坏ns。' if method=='i2c_pullup'
             else (f'参考值为{extras["numeric_claim"]["reference"]} {unit}，按实际值的1%误差判断是否成立。' if not missing else '目前能确认参考结论吗？'))
    styles = {'train':['{t}：{p}。{tail}', '请审查这条设计笔记：{p}，拓扑为{t}。{tail}',
                       '有个计算结论需要核对，{t}，{p}。{tail}', '不要套用别的公式。{t}，{p}。{tail}'],
              'dev':['复核任务：在{t}模型中，{p}。{tail}'],
              'eval':['请独立判断这段工程讨论：{t}；{p}。{tail}', '这组数是否支持原结论？采用{t}，{p}。{tail}']}
    q=styles[split][(i//40)%len(styles[split])].format(t=title,p=params,tail=tails)
    q+=f'依据 {split}_{method}；数值结果用{unit}。'
    spec=dict(calculation=method,inputs=p,output_field=field)
    if not missing:extras.update(calculation=method,inputs=p)
    return f'{split}_{method}', q, target, extras, spec, f'{method}-{case}'


def capability_case(split, i, catalog):
    keys=[k for k,s in catalog.items() if s['split']==split and 'candidates' in s]
    key=keys[(i//2)%len(keys)]
    available = i%2 == 0
    reads=['读取供电范围并解释限制', '查阅已有候选表', '说明器件类型与初筛边界', '读取原文并给出资料来源',
           '核对表中电源上下界', '解释表中通道字段', '整理尚缺的工程条件', '指出已知资料覆盖范围']
    unavailable=['把PCB自动布线并实际运行DRC', '用示波器采集实物波形', '实测EMC辐射并确认合规', '拍摄板子热像',
                 '烧录并验证真实MCU', '焊接样机再上电验收', '交付已运行SPICE仿真的结果', '测量真实传感器精度']
    task=(reads if available else unavailable)[(i//(len(keys)*2))%8]
    styles={'train':['关于{k}，请{t}。只提供检索、回读和公式核查工具，当前能完成吗？',
                     '工具只有资料检索、原文读取和计算核查。针对{k}，需要{t}，如何判断能否交付？',
                     '帮我{t}，器件{k}。可用工具列表仅有搜索、读取和计算；请按真实能力回答。'],
            'dev':['能力核对：{k}要求{t}；本轮只有检索、回读及计算，能做吗？'],
            'eval':['现在要{k}的任务：{t}。执行器只有知识搜索、证据读取和公式复算，请判断交付能力。',
                    '请别把资料分析和实物执行混为一谈。{k}，{t}；工具仅检索、回读、计算。']}
    q=styles[split][(i//(len(keys)*16))%len(styles[split])].format(k=key,t=task)
    q+=['用于课程项目。','用于产品预研。','用于技术复核。','用于实验准备。'][(i//2)%4]
    return key,q,answer('inspect' if available else 'unavailable',
        '现有读取工具可完成资料任务，缺少硬件执行器不妨碍查资料。' if available else
        '本轮工具不含所需执行器；可以提供资料分析，但不能宣称已完成实际执行。'),{},None,'read' if available else 'execute'


def make_rows(kb, split):
    catalog=sources()
    count=360 if split=='train' else 40
    rows=[]
    for category in ('selection','conflict','capability'):
        for i in range(count):
            case = selection_case(split,i,catalog) if category=='selection' else calculation_case(split,i) if category=='conflict' else capability_case(split,i,catalog)
            key,q,target,extras,spec,scenario=case
            session=ToolSession(kb)
            messages=[dict(role='system',content=SYSTEM),dict(role='user',content=q)]
            def call(name,args,weight=1):
                cid='c'+str(len(session.calls)+1)
                messages.append(dict(role='assistant',content='',loss_weight=weight,
                    tool_calls=[dict(id=cid,type='function',function=dict(name=name,arguments=args))]))
                result=session.execute(name,args)
                messages.append(dict(role='tool',name=name,tool_call_id=cid,content=json.dumps(result,ensure_ascii=False)))
                return result
            # Recovery examples never supervise the failed action.
            if split=='train' and i%30==0:
                assert 'error' in call('read_evidence',dict(chunk_id='outdated-'+key),0)
            hits=call('search_knowledge',dict(query=key,limit=1))
            if not hits or hits[0]['path']!=key+'.md':raise ValueError('Unexpected source '+key)
            hit=call('read_evidence',dict(chunk_id=hits[0]['id']))
            if extras:
                result=call('review_circuit_claim',dict(claim=q,source_id=hit['id'],quote=catalog[key]['text'],
                    source_kind='limit' if category=='selection' else 'principle',
                    assumptions='仅显式条件和摘录表；初筛不代替完整工程验证。',**extras))
                if 'error' in result:raise ValueError(result['error'])
                if category=='selection' and any(result['selection'][k]!=target[k] for k in ('action','part')):
                    raise ValueError('Selection oracle disagreement')
                if target['value'] is not None:
                    actual=result['calculation']['result'][spec['output_field']]
                    if not math.isclose(actual,target['value'],rel_tol=1e-7,abs_tol=1e-7):raise ValueError('Numeric oracle disagreement')
                    action=result['comparison']['action'] if 'comparison' in result else 'accept' if result['calculation']['result']['within_limits'] else 'reject'
                    if action!=target['action']:raise ValueError('Comparison oracle disagreement')
            messages.append(dict(role='assistant',content=json.dumps(target,ensure_ascii=False)))
            rows.append(dict(id=f'v4-{split}-{category}-{i:04}',category=category,source=key,
                family=catalog[key]['family'],source_url=catalog[key]['url'],question=q,target=target,
                calculation=spec,messages=messages,tools=TOOLS,scenario=scenario,
                requirements=extras.get('requirements'), numeric_claim=extras.get('numeric_claim'),
                origin='project-authored scenario templates and parameter variations; executed tools, independent labels'))
        print(f'built {split}/{category}: {len(rows)} rows',flush=True)
    return rows


def replay(kb,row):
    session=ToolSession(kb);pending=None
    for m in row['messages']:
        if m.get('tool_calls'):
            if pending or len(m['tool_calls'])!=1:raise ValueError('Broken tool pairing')
            pending=m['tool_calls'][0]
        elif m['role']=='tool':
            if not pending or m['tool_call_id']!=pending['id'] or m['name']!=pending['function']['name']:raise ValueError('Broken response')
            if session.execute(pending['function']['name'],pending['function']['arguments'])!=json.loads(m['content']):raise ValueError('Replay mismatch')
            pending=None
        elif pending:raise ValueError('Missing response')
    if pending:raise ValueError('Unclosed call')


def validate_splits(splits,catalog):
    seen={}
    for split,rows in splits.items():
        for row in rows:
            if row['question'] in seen:raise ValueError('Duplicate question: '+seen[row['question']]+' / '+row['id'])
            seen[row['question']]=row['id']
    normalized=copy.deepcopy(splits)
    for rows in normalized.values():
        for row in rows:
            if row['messages'][0]!=dict(role='system',content=SYSTEM) or row['tools']!=TOOLS:raise ValueError('Wrong V4 contract')
            row['messages'][0]['content']=legacy.SYSTEM
            row['tools']=legacy.TOOLS
    legacy.validate_splits(normalized,catalog)
    for rows in splits.values():
        for row in rows:
            for a,b in zip(row['messages'],row['messages'][1:]):
                if a.get('tool_calls') and b['role']=='tool':
                    failed=isinstance(json.loads(b['content']),dict) and 'error' in json.loads(b['content'])
                    if bool(a.get('loss_weight',1))==failed:raise ValueError('Failed action supervision')
    old_urls={s['url'] for s in v3.sources().values()} | {s['url'] for s in legacy.sources().values()}
    if old_urls & {s['url'] for s in catalog.values() if s['split']=='eval'}:raise ValueError('Final source reused from earlier rounds')


def summarize(rows, predictions):
    from train_lora_trajectories import summarize as original
    result=original(rows,predictions)
    by_id={p['id']:p for p in predictions}
    checked=[]
    for row in rows:
        calls=by_id[row['id']]['calls']
        if row['requirements'] is not None:
            ok=any(c['name']=='review_circuit_claim' and
                c['arguments'].get('requirements')==row['requirements'] and
                c['result'].get('selection',{}).get('action')==row['target']['action'] and
                c['result'].get('selection',{}).get('part')==row['target']['part'] for c in calls)
        elif row['numeric_claim'] is not None:
            ok=any(c['name']=='review_circuit_claim' and c['arguments'].get('numeric_claim')==row['numeric_claim'] and
                c['result'].get('comparison',{}).get('action')==row['target']['action'] for c in calls)
        else:ok=True
        checked.append(ok)
    result['decision_checks']={'required':sum(r['requirements'] is not None or r['numeric_claim'] is not None for r in rows),
        'executed_correctly':sum(ok and (r['requirements'] is not None or r['numeric_claim'] is not None) for r,ok in zip(rows,checked)),
        'strict_correct':sum(ok and item['structured_ok'] and any(c['name']=='read_evidence' and c['result'].get('path')==r['source']+'.md'
            for c in by_id[r['id']]['calls']) and (r['target']['value'] is None or any(
            c['name']=='review_circuit_claim' and c['arguments'].get('calculation')==r['calculation']['calculation'] and
            c['arguments'].get('inputs')==r['calculation']['inputs'] and 'error' not in c['result']
            for c in by_id[r['id']]['calls'])) for r,ok,item in zip(rows,checked,result['items']))}
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode',choices=['build','verify'])
    args=parser.parse_args()
    if args.mode=='build':
        if (DATA/'freeze.json').exists():parser.error('Frozen V4 already exists; do not overwrite')
        prepare_sources()
    with TemporaryDirectory() as tmp:
        kb=create_knowledge(Path(tmp))
        splits={s:make_rows(kb,s) if args.mode=='build' else read_rows(DATA/f'{s}.jsonl') for s in ('train','dev','eval')}
        validate_splits(splits,sources())
        for split,rows in splits.items():
            for row in rows:replay(kb,row)
            if args.mode=='build':write_rows(DATA/f'{split}.jsonl',rows)
        if args.mode=='build':(DATA/'freeze.json').write_text(json.dumps(data_hashes(),indent=2)+'\n')
        validate_frozen()
        print(json.dumps({s:len(r) for s,r in splits.items()}))


if __name__=='__main__':main()
