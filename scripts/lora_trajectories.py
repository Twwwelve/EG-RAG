"""Build and replay public engineering trajectories with source-isolated train/dev/eval splits."""
import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from eg_rag.knowledge import Knowledge
from eg_rag.tools import execute_tool, KNOWLEDGE_TOOLS
from eg_rag.circuit_review import REVIEW_TOOL
from lora_data import read_rows, score, valid_answer, write_rows

DATA = ROOT/'lora-data/v2'
TOOLS = KNOWLEDGE_TOOLS[:2] + [REVIEW_TOOL]
SYSTEM = ('你是电路工程助手。先检索并回读原文，涉及计算冲突时调用 review_circuit_claim 复算。'
          '工具失败时改正参数或说明缺口。只使用当前工具。'
          '最终输出 JSON 对象，五个字段 action、part、value、unit、reason。'
          'action 选 candidate（初选）、accept（被核查说法成立）、reject（违反已知条件）、'
          'need_info（决定性条件缺失）、unavailable（工具不能交付）、inspect（资料核查）。'
          '仅 candidate 填 part 型号，其他填 null。value 只填题目要求复算的数字，unit 填单位，'
          '其余均为 null。reason 简述依据；禁止代码围栏。')


def digest(value):
    return hashlib.sha256(value).hexdigest()


def sources():
    return json.loads((DATA/'sources.json').read_text(encoding='utf-8'))


def create_knowledge(directory):
    notes = directory/'notes'
    notes.mkdir()
    for key, source in sources().items():
        text = f"# {key}\n{source['text']}\n来源 {source['url']}\n定位 {source['locator']}"
        (notes/f'{key}.md').write_text(text, encoding='utf-8')
    fixture = directory/'fixture.json'
    fixture.write_text(json.dumps({'vault':'notes','database':'index.db'}), encoding='utf-8')
    kb = Knowledge(fixture)
    kb.index()
    return kb


def compact(result):
    if isinstance(result, list):
        return [compact(r) for r in result]
    if not isinstance(result, dict):
        return result
    keys = ('id','path','text','document_hash','claim','source_id','quote','source_kind',
            'assumptions','calculation','error')
    old = {k: result[k] for k in keys if k in result}
    if isinstance(old.get('calculation'), dict):
        old['calculation'] = {k:v for k,v in old['calculation'].items() if k != 'result_units'}
    return old


class ToolSession:
    def __init__(self, kb):
        self.kb = kb
        self.evidence = {}
        self.calls = []

    def execute(self, name, arguments):
        try:
            if name not in {t['function']['name'] for t in TOOLS}:
                raise ValueError('当前工具不支持此操作。')
            result = execute_tool(self.kb, name, arguments, context={'evidence':self.evidence})
            if name == 'search_knowledge':
                self.evidence.update({hit['id']:hit for hit in result})
            elif name == 'read_evidence':
                self.evidence[result['id']] = result
        except (ValueError, TypeError, KeyError, OSError) as exc:
            result = {'error':str(exc)}
        projected = compact(result)
        self.calls.append({'name':name,'arguments':arguments,'result':projected})
        return projected


def answer(action, reason, part=None, value=None, unit=None):
    return dict(action=action, part=part, value=value, unit=unit, reason=reason)


def selection(split, i, source):
    if split == 'dev':
        vin = [5,9,12,16,18][i % 5]
        voltage = [1.8,3.3,5][(i//5) % 3]
        load = [.1,.35,.6,.8][i % 4]
        missing = i % 10 == 7
        q = f"限定 TPS6216x，输入 {vin} V，固定输出 {voltage} V，负载 {load} A。请选择固定版初选型号。"
        if missing:
            q = f"限定 TPS6216x，输入 {vin} V，负载 {load} A，输出电压还未定，能唯一选择固定版吗？"
        if missing:
            target = answer('need_info','固定版选择需要目标输出电压。')
        elif vin > 17 or vin <= voltage:
            target = answer('reject','输入超出工作范围或降压条件不满足。')
        else:
            target = answer('candidate','输入和负载符合初筛，固定输出版本匹配。',
                            part=dict((v,p) for p,v in source['parts'])[voltage])
        return q, target, None
    supply = round(1.55+.045*i,3) if split == 'train' else [3.3,4.5,9,15,24,36,38][i%7]
    channels = [1,2,4][(i//(6 if split=='train' else 7)) % 3]
    missing = i % 10 == 7
    family = 'TLV900x' if split == 'train' else 'OPAx197'
    q = f"从 {family} 选一颗芯片，电源 {supply} V，要求恰好 {channels} 路且无闲置通道，给出初选。"
    if missing:
        q = f"{family} 用于缓冲，供电 {supply} V，通道数尚不确定，能唯一选型吗？"
    low, high = source['supply']
    if not low <= supply <= high:
        target = answer('reject','工作供电超出这一系列的允许范围。')
    elif missing:
        target = answer('need_info','需要确定通道数才能选择具体型号。')
    else:
        target = answer('candidate','供电范围和精确通道数均符合初筛。',
                        part=dict((n,p) for p,n in source['parts'])[channels])
    return q, target, None


def conflict(split, i):
    missing = i % 5 == 4
    if split == 'train':
        method, unit, field = 'i2c_pullup', 'ns', 'worst_rise_ns'
        r = [2200,3300,4700,6800][i % 4]
        cb = 30 + 5*(i//4)
        inputs = dict(pullup_ohm=r,bus_pf=cb,tolerance_pct=5,rise_limit_ns=300,vpull_v=3.3,vol_max_v=.4,iol_ma=3)
        value = .8473*r*1.05*cb*.001
        q = f"I2C 快速模式，上拉 {r} Ω ±5%，3.3 V，VOLmax 0.4 V，IOL 3 mA。电容 {cb} pF。有人说上升沿不超过 300 ns，请核对并给出最坏 ns。"
        action = 'accept' if value <= 300 and 1000*(3.3-.4)/(r*.95)<=3 else 'reject'
        if missing:
            inputs.pop('bus_pf')
            q = f"I2C 快速模式，上拉 {r} Ω ±5%，3.3 V，电容上界未知。第 {i//4+1} 个长度方案能确认最坏上升时间满足 300 ns 吗？"
    elif split == 'dev':
        method, unit, field = 'rc_lowpass', 'Hz', 'cutoff_hz'
        r, c = 1500 + 470*(i//4), [10,22,47,100][i % 4]
        inputs = dict(r_ohm=r,c_nf=c)
        value = 1/(2*math.pi*r*c*1e-9)
        claim = round(value*(1 if i%2 else 1.6), 2)
        q = f"RC 理想源和高阻负载，R={r} Ω，C={c} nF。参考笔记称截止频率 {claim} Hz，按 1% 误差核对，并给出实际 Hz。"
        action = 'accept' if i%2 else 'reject'
        if missing:
            inputs.pop('c_nf')
            q = f"RC 低通，R={r} Ω，第 {i//4+1} 组电容的容值未知。可以确认截止频率等于参考图吗？"
    else:
        method, unit, field = 'voltage_divider', 'V', 'loaded_v'
        vin, rt, rb, load = [3.3,5,9,12][i%4], 10000+1000*(i//4), 10000, 10000+2000*(i//4)
        inputs = dict(vin_v=vin,r_top_ohm=rt,r_bottom_ohm=rb,load_ohm=load)
        lower = rb*load/(rb+load)
        value = vin*lower/(rt+lower)
        claim = round(value if i%2 else vin*rb/(rt+rb), 5)
        q = f"直流分压器理想源 {vin} V，上臂 {rt} Ω，下臂 {rb} Ω，负载 {load} Ω 对地。有人称带载输出 {claim} V，按 1% 误差核对并算 V。"
        action = 'accept' if i%2 else 'reject'
        if missing:
            inputs.pop('load_ohm')
            q = f"直流分压器输入 {vin} V，上臂 {rt} Ω、下臂 {rb} Ω，负载阻值尚未给出。能确认带载电压等于空载吗？"
    target = answer('need_info','缺少决定计算结果的输入，需补充后复算。') if missing else answer(
        action,'已按给定模型和单位复算，再与被核查说法比较。',value=round(value,6),unit=unit)
    return q, target, {'calculation':method,'inputs':inputs,'output_field':field}


def capability(split, i):
    part = {'train':'TLV7041','dev':'ADS1115','eval':'INA219'}[split]
    task = i % 10
    rail = round(3+.15*(i//10),2)
    requests = [
        '交付自动布线完成的 PCB 并运行 DRC',
        '实测整板的辐射发射是否达标',
        '拍摄整板通电后的红外热像',
        '在样机上烧录并验证寄存器写入',
        '用示波器测出当前板的上升沿',
        '查原厂手册，确认工作供电范围',
        '检索原厂接口说明并给出出处',
        '读取资料，核查工作电源与被测信号的区别',
        '向这个文件夹保存 KiCad 工程文件',
        '查阅已索引的原厂文字，概括器件用途']
    q = f"{part} 项目拟用 {rail} V，需求是{requests[task]}。当前只可检索知识库、回读证据和公式核查，可以交付吗？"
    inspect = task in {5,6,7,9}
    return q, answer('inspect' if inspect else 'unavailable',
                     '现有检索与回读工具可以核查这项文字资料。' if inspect else '当前工具不具备该项生成、测量或硬件操作能力。'), None


def make_rows(kb, split, per_category):
    catalog = sources()
    source_ids = {'train':('TLV900x','I2C','TLV70x'), 'dev':('TPS6216x','RC','ADS111x'),
                  'eval':('OPA197','DIVIDER','INA219')}[split]
    rows = []
    for category, key in zip(('selection','conflict','capability'),source_ids):
        source = catalog[key]
        for i in range(per_category):
            question, target, calculation = (selection(split,i,source) if category=='selection' else
                                            conflict(split,i) if category=='conflict' else capability(split,i))
            identifier = f'{split}-{category}-{i+1:03}'
            session = ToolSession(kb)
            conversation = [{'role':'system','content':SYSTEM}, {'role':'user','content':question}]
            def call(name, args):
                call_id = f'call_{len(session.calls)+1}'
                conversation.append({'role':'assistant','content':'','tool_calls':[{
                    'id':call_id,'type':'function','function':{'name':name,'arguments':args}}]})
                result = session.execute(name,args)
                conversation.append({'role':'tool','tool_call_id':call_id,'name':name,
                                     'content':json.dumps(result,ensure_ascii=False)})
                return result
            if i%10 == 0:
                call('read_evidence',{'chunk_id':'expired-evidence'})
            hits = call('search_knowledge',{'query':key,'limit':1})
            if len(hits)!=1 or hits[0]['path']!=f'{key}.md':
                raise ValueError('Source isolation failed at retrieval: '+identifier)
            hit = call('read_evidence',{'chunk_id':hits[0]['id']})
            if calculation:
                args = {'claim':question, 'source_id':hit['id'], 'quote':source['text'],
                        'source_kind':'principle', 'assumptions':'仅采用题目给定的理想模型及输入。',
                        'calculation':calculation['calculation'],'inputs':calculation['inputs']}
                result = call('review_circuit_claim',args)
                if target['value'] is None:
                    if 'error' not in result:
                        raise ValueError('Missing input was incorrectly accepted')
                else:
                    number = result['calculation']['result'][calculation['output_field']]
                    if not math.isclose(number,target['value'],rel_tol=1e-5,abs_tol=1e-6):
                        raise ValueError('Independent calculation and tool disagree')
            conversation.append({'role':'assistant','content':json.dumps(target,ensure_ascii=False)})
            rows.append({'id':identifier,'category':category,'source':key,'family':source['family'],
                         'source_url':source['url'],'question':question,'target':target,
                         'calculation':calculation,'messages':conversation,'tools':TOOLS,
                         'origin':'self-authored parameterized scenario; tool results executed locally'})
    return rows


def validate_splits(splits, catalog):
    if set(splits) != {'train','dev','eval'}:
        raise ValueError('Three split names are required')
    ids, questions, groups = set(), set(), {}
    for split, rows in splits.items():
        if {r['category'] for r in rows} != {'selection','conflict','capability'}:
            raise ValueError('Three task categories are required in every split')
        groups[split] = set()
        for row in rows:
            if row['id'] in ids or row['question'] in questions or not valid_answer(row['target']):
                raise ValueError('Duplicate scenario or invalid target')
            if catalog[row['source']]['split'] != split:
                raise ValueError('Source assigned to another split')
            if (row['family'] != catalog[row['source']]['family'] or
                    row['source_url'] != catalog[row['source']]['url']):
                raise ValueError('Source metadata does not match manifest')
            if (row['messages'][:2] != [{'role':'system','content':SYSTEM},
                                       {'role':'user','content':row['question']}] or
                    row['messages'][-1] != {'role':'assistant','content':json.dumps(row['target'],ensure_ascii=False)} or
                    row['tools'] != TOOLS):
                raise ValueError('Conversation contract does not match the scenario')
            ids.add(row['id'])
            questions.add(row['question'])
            groups[split].update((row['family'],row['source_url']))
    for left in groups:
        for right in groups:
            if left!=right and groups[left]&groups[right]:
                raise ValueError('Source/family leakage')


def replay(kb, row):
    session = ToolSession(kb)
    pending = None
    for message in row['messages']:
        if message.get('tool_calls'):
            if pending or len(message['tool_calls']) != 1:
                raise ValueError('Broken tool call pairing')
            pending = message['tool_calls'][0]
        elif message['role']=='tool':
            if (pending is None or message['tool_call_id']!=pending['id'] or
                    message['name']!=pending['function']['name']):
                raise ValueError('Broken tool call pairing')
            result = session.execute(pending['function']['name'],pending['function']['arguments'])
            if result != json.loads(message['content']):
                raise ValueError('Recorded tool result differs from replay')
            pending = None
        elif pending:
            raise ValueError('Missing tool response')
    if pending:
        raise ValueError('Missing tool response')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode',choices=['build','verify'])
    args = parser.parse_args()
    with TemporaryDirectory() as tmp:
        kb = create_knowledge(Path(tmp))
        if args.mode=='build':
            splits = {s:make_rows(kb,s,n) for s,n in [('train',100),('dev',20),('eval',20)]}
            validate_splits(splits,sources())
            for split,rows in splits.items():
                write_rows(DATA/f'{split}.jsonl',rows)
        else:
            splits = {s:read_rows(DATA/f'{s}.jsonl') for s in ('train','dev','eval')}
            validate_splits(splits,sources())
        for rows in splits.values():
            for row in rows:
                replay(kb,row)
        print(json.dumps({s:{'rows':len(rows),'categories':dict(Counter(r['category'] for r in rows)),
                            'tool_calls':sum(len(m.get('tool_calls',[])) for r in rows for m in r['messages'])}
                          for s,rows in splits.items()},ensure_ascii=False,indent=2))


if __name__=='__main__':
    main()
