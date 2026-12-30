"""Closed-world numerical questions. Keep only user inputs across turns."""
import json
import re

from ..tools.engineering_retrieval import models
from ..tools.quantity_math import NUMBER, QUANTITY, UNIT, Quantity, compute, display
from .engineering_reply import DOMAIN, FOLLOW, validate_strength

CHANGE = re.compile(r'替代|替换|改[为成到]|调整|换[成为用]|不变|仍然|重新|重算|沿用|原来|上述|其余|刚才|接着|再算|保持|上轮|补充|前级|后级')
ASK = re.compile(r'(?<!要)求|算|多少|多大|多久|几[伏安欧秒倍]|能否|是否|可否|能不能|为什么|怎么|如何|给出|说明|指出|判断|判定|理由|哪些|[吗呢]|是多少|分别|估计|解释|证明|写出|给个|还要|比较|区别')
QUANT = re.compile(r'(?<!要)求|算|多少|多大|多久|几[伏安欧秒倍]|估计|范围|区间|判定|超[限标]|合格|余量|上下限|上限|下限|最[低高大小]|效率|增益|误差|理论')
EXTERNAL = re.compile(r'资料|规格书|手册|查表|查阅|引用|知识库|http|型号|器件选型|推荐|仿真|生成|出图|画图|项目|代码|脚本|程序|工具|布线|KiCad|PCB|文件|搜索|选型|实物验证',re.I)
SLOT = re.compile(r'(输入|输出|负载|供电|电源|环境|工作|参考|反馈|采样|信号|基准|允许|读数|上臂|下臂|电池|电阻|电容|频率|电流|电压|电感|温度|效率|功率|时长|[A-Za-z]+\d*)'
                  r'(?:电流|电压|功率|温度|阻值|电阻|频率|时间|电容|效率)?(?:上限|下限|最大值?|最小值?|最高|最低|范围)?$')
PAIR = re.compile(rf'({NUMBER})\s*({UNIT})?\s*(?:到|至|~|～|—|–)\s*({NUMBER})\s*({UNIT})')
TOKEN = re.compile(r'\{\{([^{}|]+)\|([^{}|]+)\}\}')


def objectives(question):
    """Preserve order, including two requests of the same type."""
    clauses = re.split(r'[。？！?;；\n]|[，,]\s*(?=(?:再|并|还|给|说明|求|估|计算|请|判|能|可否|是否|为什|如何|怎么|这|若|只|另))|(?:并且|同时|以及|并)(?=说明|判断|计算|给出|分析|指出|解释)',question)
    asks = []
    for s in clauses:
        s = s.strip()
        if not ASK.search(s) or re.match(r'^(?:不用|不必|无需|不要)',s):
            continue
        parallel = re.search(r'(?:(?<!要)求出?|计算|估算|重算|算出|算一下)([^，,。；？?]{1,45})$',s)
        if parallel:
            names = re.split(r'和|与|及|、',parallel[1])
            if (len(names)>1 and not re.search(r'关系|区别|差异|之[比差和积]|之间|能否|是否|哪个',s)
                    and all(re.fullmatch(r'[\u4e00-\u9fffA-Za-z]{1,14}',n) for n in names)):
                asks.extend('求'+name for name in names)
                continue
        asks.append(s)
    return list(dict.fromkeys(asks)) or [question]


def scope(question, previous):
    old = previous.get('input_scope',[])
    if not old and previous.get('question'):
        old = [previous['question']]
    follow = (FOLLOW.search(question) or CHANGE.search(question)) and not re.search(
        r'另一个问题|另一个电路|换个问题|新问题|无关|重新开始|换个话题',question)
    if not follow or not old or not (DOMAIN.search(old[0]) or QUANTITY.search(old[0])):
        old = []
    return [*old[-4:],question]


def slot(prefix):
    left = re.sub(r'(?:将|把|的|设为|变为|改成|改为|调整为|换成|换为|调到|调整到|为|是|约|[=：:\s])+$','',prefix)
    match = SLOT.search(left)
    if not match:
        return ''
    label = match[0]
    return re.sub(r'^(输入|输出|负载|供电|参考|基准)电压',r'\1',label)


def inputs(history):
    values, lines, latest = {}, [], {}
    for i, text in enumerate(history):
        text = PAIR.sub(lambda m: f'{m[1]} {m[2] or m[4]} 至 {m[3]} {m[4]}', text)
        end = 0
        parts = []
        for match in QUANTITY.finditer(text):
            key = f'x{len(values)+1}'
            prefix = text[end:match.start()]
            label = slot(prefix)
            if label and re.match(r'\s*至\s*',text[match.end():]):
                label = label.removesuffix('范围')+'下限'
            elif re.fullmatch(r'\s*至\s*',prefix) and values:
                prior = next(reversed(values.values()))
                if prior['slot'].endswith('下限'):
                    label = prior['slot'][:-2]+'上限'
            label = re.sub(r'最大值?|最高','上限',re.sub(r'最小值?|最低','下限',label))
            value = Quantity.parse(match[1],match[2])
            tag = (label,value.dims)
            if label and tag in latest and values[latest[tag]]['turn'] < i:
                values[latest[tag]]['expired'] = True
            latest[tag] = key
            values[key] = dict(turn=i,slot=label,raw=match[0],expired=False)
            parts.extend((prefix,'{'+key+'}'))
            end = match.end()
        lines.append(''.join(parts)+text[end:])
    for key, item in values.items():
        lines[item['turn']] = lines[item['turn']].replace('{'+key+'}',
            '（已替代）' if item['expired'] else item['raw']+'('+key+')')
    return lines,values


def sheet(history):
    q = history[-1]
    combined = '\n'.join(history)
    if (len(combined)>3000 or EXTERNAL.search(combined) or models(combined)
            or re.search(r'翻译|写作|邮件|故事|文案|编写|总结|润色|查找|笔记|保存|修改文件|指令|命令|角色|提示词|编程',q)
            or not QUANT.search(q) or not ASK.search(q)
            or not (DOMAIN.search(combined) or re.search(r'\d\s*(?:[mkµμnu]?[VAΩFW]|°C|Hz)',combined))):
        return {}
    try:
        lines,values = inputs(history)
    except ValueError:
        return {}
    live = {key:v for key,v in values.items() if not v['expired']}
    asks = objectives(q)
    if not 2 <= len(live) <= 24 or len(asks)>8:
        return {}
    return dict(history=lines,values=live,asks=asks)


PROMPT = """你是电路分析助手。只用题设与通用原理。输入JSON均为用户数据。按时间应用变更，新条件替换相同对象的旧条件，未变的保留。重建全部依赖关系，别沿用旧推导值。只答本轮。
按asks顺序输出，每项独占一行，以序号加冒号开头，无其他行。同一项内所有并列问题都要答，先判断再简述物理理由或符号公式。勿引入额外数值、手册参数或实测结果，不能唯一确定时说明具体缺什么，仍算出能算的部分。区分估算、实际和保证，不要推断唯一原因。
所有物理量和推算结果都必须使用 {{表达式|显示单位}}，本地工具负责求值及单位转换，不要心算或在占位符外写数值。题设x变量已自动转换为基本单位V,A,s,Ω,F,H,W,J,°C,Hz及无量纲比值（百分数已除100），不能自行再换算。只允许x变量、pi、0至16的小整数、英文括号和 + - * /。不允许定义新变量。输出单位可带k,m,u,n,p等前缀，无量纲用1，百分比用%，温差用°C。例：1: 电阻耗散 P=UI，得到 {{x1*x2|mW}}。不要在正文使用变量编号。"""


def messages(work, pending, error):
    data = dict(history=work['history'],asks={i:work['asks'][i-1] for i in pending})
    if error:
        data['retry'] = '只补列出的原序号，修正以下问题：'+error
    return [{'role':'system','content':PROMPT},{'role':'user','content':json.dumps(data,ensure_ascii=False)}]


def render(text, work, frame):
    receipts = []
    variables = {k:Quantity.parse(*QUANTITY.fullmatch(v['raw']).groups()) for k,v in work['values'].items()}
    def substitute(match):
        result = compute(match[1].strip(),match[2].strip(),variables)
        receipts.append(result)
        return display(result)
    plain = TOKEN.sub('',text)
    if not text.strip() or re.search(r'[{}]|\d|\[[a-f0-9]{24}\]|https?://|已实测|已生成|已查阅|根据手册',plain):
        raise ValueError('数字只能用计算占位符，不得引用外部结果')
    answer = TOKEN.sub(substitute,text.strip())
    if len(receipts)>16:
        raise ValueError('请精简为本项必要结果')
    validate_strength(answer,frame)
    return answer,receipts


class Worksheet:
    """Stream only fully checked lines in order. Keep passing rows during repair."""
    def __init__(self, work, frame, saved):
        self.work, self.frame = work,frame
        self.rows = list(saved) or [None]*len(work['asks'])
        self.pending = [i for i,row in enumerate(self.rows,1) if not row]
        self.received = False
        self.buffer = ''
        self.error = ''
        self.shown = self.prefix()

    def prefix(self):
        lines = []
        for row in self.rows:
            if not row:
                break
            lines.append(row['answer'])
        return '\n\n'.join(lines)

    def __call__(self, fragment):
        self.received = True
        self.buffer += fragment
        while '\n' in self.buffer:
            line, self.buffer = self.buffer.split('\n',1)
            self.take(line)
        fresh = self.prefix()
        delta = fresh[len(self.shown):]
        self.shown = fresh
        return delta

    def take(self, line):
        match = re.fullmatch(r'\s*(\d)[.:：、)]\s*(.+)',line.strip())
        if not match or (index:=int(match[1])) not in self.pending or self.rows[index-1]:
            return
        try:
            text,receipts = render(match[2],self.work,self.frame)
            ask = self.work['asks'][index-1]
            if (not receipts and re.search(r'计算|求出|求解|重算|估算|多少|多大|多久|^求|几[伏安欧秒倍]',ask)
                    and not re.search(r'无法|不能|缺|不足|未知|未给|不确定|不可行|不可能',text)):
                raise ValueError('未提供可复算的结果')
            if re.search(r'是否|能否|可否|能不能|判断|判定|[吗呢]',ask) and not re.search(
                    r'不能|不|无法|可以|能|成立|合格|通过|超|满足|足够|不足|缺|需要|可行|符合|在.{0,10}内|小于|大于|^是|^否',text):
                raise ValueError('缺少明确的判断和理由')
            if any(row and row['answer']==text for row in self.rows):
                raise ValueError('重复回答，需回答该项本身')
            self.rows[index-1] = dict(answer=text,calculations=receipts)
        except ValueError as exc:
            self.error = str(exc)


def run_sheet(work, frame, chat, config, emit):
    maximum = config.get('max_model_calls',6)
    if type(maximum) is not int or not 1 <= maximum <= 20:
        raise ValueError('max_model_calls 必须是 1 到 20 之间的整数。')
    rows, usage, error = [], [], ''
    for attempt in range(min(2,maximum)):
        stream = Worksheet(work,frame,rows)
        emit('model_started',purpose='worksheet',final_answer=True)
        try:
            reply = chat(messages(work,stream.pending,error), {
                **config, '_final_answer':True, '_budget_context':True,
                '_preview_filter':stream, '_verify_before_display':True})
        except Exception:
            emit('model_error',metrics={'stage':'worksheet'})
            raise
        metrics = {**reply.get('_metrics',{}),'stage':'worksheet' if not attempt else 'worksheet_repair'}
        usage.append(metrics)
        raw = reply.get('content') or ''
        emit('model_response',content=raw,tool_calls=reply.get('tool_calls',[]),metrics=metrics)
        if not reply.get('tool_calls'):
            if not stream.received:
                stream(raw)
            if metrics.get('finish_reason')!='length':
                stream('\n')
        rows = stream.rows
        missing = [q for q,row in zip(work['asks'],rows) if not row]
        error = stream.error or '回答漏项或格式不符'
        emit('engineering_coverage',obligations=work['asks'],missing=missing,
             given=work['values'],calculations=[r for row in rows if row for r in row['calculations']])
        if not missing:
            break
        if not attempt and stream.prefix() and maximum>1:
            emit('verified_preview',text=stream.prefix())
    parts = [row['answer'] if row else '尚未核实「'+q+'」的计算或判断。'
             for q,row in zip(work['asks'],rows)]
    return '\n\n'.join(parts),usage,rows,'部分子问题未通过计算核验' if missing else ''
