"""Extract only user-supplied constraints. Uncertain mappings stay read-only."""
import re

from ..design.device_library import ACTIVE
from ..design.planning import plan_signal
from ..tools.datasheet_values import AMOUNT, INTERVAL, NUMBER, amount, normalize
from ..tools.engineering_retrieval import models, package_names


STAGES = {
    'divider': r'分压|衰减到|voltage divider',
    'lowpass': r'低通|low[- ]?pass|RC\s*滤波',
    'amplifier': r'同相放大|非反相放大|跟随器?|缓冲器?|non[- ]?inverting|follower',
}
OUTPUT = r'输出|映射(?:为|至|成|到)?|转换(?:为|至|成|到)?|调理(?:为|至|成|到)?|变为|转为|放大到|衰减到|->|→|VOUT'
SUPPLY = r'供电(?:电压)?|电源(?:电压)?|VDD|VCC|VS'
EQ = r'\s*(?:为|是|=|:)?\s*'


def voltage_ranges(text):
    return [m for m in INTERVAL.finditer(text) if m[4].endswith('V') and (m[2] or 'V').endswith('V')]


def is_mapping(request):
    if not re.search(OUTPUT, request, re.I):
        return False
    text = normalize(request)
    return len(voltage_ranges(text)) >= 2 or bool(
        re.search(r'映射|转换到|转换为|调理到|调理为|放大到|→|->', text) and voltage_ranges(text))


def extract_goal(request):
    text = normalize(request)
    card = ACTIVE['amplifier']
    package = card.footprint.split(':')[-1].replace('-','')
    if models(text)-{card.part} or package_names(text)-{package}:
        raise ValueError('指定型号或封装不在当前信号链器件库内，无法代换。')
    if re.search(r'高通|带通|带阻|二阶|多阶|差分|(?<!非)反相|多运放|双运放|双电源|多电源|'
                 r'高精度|温度|全温|容差|误差|精度|±|采样|ADC|DAC|负载电流|驱动能力|'
                 r'开关稳压|升压|降压|LDO|排除|不用.{0,6}(?:运放|MCP)|禁止.{0,6}(?:运放|MCP)|'
                 r'不要.{0,6}(?:运放|MCP)|无需运放|纯无源|无源电路|低阻负载|非零源阻抗|'
                 r'带宽|峰峰|高源阻抗|共模|负电源|高阻信号源|限幅|钳位|恒流|(?<![a-z])SPI(?![a-z])|I2C',text,re.I):
        raise ValueError('目标包含当前单运放标称模型尚不能覆盖的条件，不能自动出图。')
    ranges = voltage_ranges(text)
    if len(ranges) != 2:
        raise ValueError('请明确一组输入和一组输出电压范围。')
    goal = {}
    def bind(field, value):
        if field in goal and goal[field] != value:
            raise ValueError('同一参数有多个不同约束，请确认 '+field+'。')
        goal[field] = value

    for i, m in enumerate(ranges):
        prefix = text[ranges[0].end() if i else 0:m.start()]
        labels = re.findall(r'输入|VIN|'+OUTPUT+'|'+SUPPLY, prefix, re.I)
        if re.search('(?:'+SUPPLY+r')(?:范围)?'+EQ+'$',prefix,re.I) and not re.search(r'\d\s*V\s*供电\s*$',prefix):
            raise ValueError('供电范围不能充当信号范围，请给出单一供电电压。')
        if labels and re.fullmatch(OUTPUT, labels[-1], re.I):
            role = 'output'
        elif labels and re.fullmatch(r'输入|VIN', labels[-1], re.I):
            role = 'input'
        elif not i and re.search(OUTPUT, text[m.end():ranges[1].start()],re.I):
            role = 'input'
        else:
            raise ValueError('请标明哪组是输入、哪组是输出。')
        bind(role+'_min_v', float(amount(m[1],m[2] or m[4])[1]))
        bind(role+'_max_v', float(amount(m[3],m[4])[1]))
    if 'output_min_v' not in goal or 'input_min_v' not in goal:
        raise ValueError('电压范围重复，请分别标明输入和输出。')

    for m in AMOUNT.finditer(text):
        if any(r.start() <= m.start() < r.end() for r in ranges):
            continue
        unit, n, _ = amount(*m.groups())
        left, right = text[:m.start()],text[m.end():]
        if unit=='V' and (re.search('(?:'+SUPPLY+')'+EQ+'$',left,re.I)
                          or re.match(r'\s*(?:单)?(?:供电|电源)', right)):
            bind('supply_v',float(n))
        elif unit=='Hz' and (re.search(r'(?:截止(?:频率)?|低通(?:滤波器?)?|f_?c)'+EQ+'$',left,re.I)
                             or re.match(r'\s*(?:截止|低通)',right)):
            bind('cutoff_hz',float(n))
        elif unit=='%' and re.search(r'分压(?:比|到|至)?'+EQ+'$',left):
            bind('ratio',float(n)/100)
        else:
            raise ValueError('存在未绑定的数值或不支持的负载、阻容等条件，无法按标称模型出图。')
    if 'supply_v' not in goal:
        raise ValueError('请补充电路供电电压。')
    positive = re.sub(r'(?:不要|不用|无需|禁止|不允许)(?:使用|加)?\s*(?:低通(?:滤波)?|滤波)', '', text)
    if re.search(r'滤波|低通|截止|low[- ]?pass',positive,re.I) and 'cutoff_hz' not in goal:
        raise ValueError('请补充一阶低通截止频率。')
    for label, value in re.findall(r'(总增益|整体增益|增益|放大(?!到))'+EQ+'('+NUMBER+')', text):
        bind('total_gain' if label in ('总增益','整体增益') else 'gain',float(value))
    for value, percent in re.findall(r'分压(?:比|到|至)?'+EQ+r'(\d+(?:\.\d+)?)\s*(%?)',text):
        bind('ratio',float(value)/(100 if percent else 1))
    if re.search(r'分压.{0,4}一半|二分之一',text):
        bind('ratio',.5)
    if re.search(r'跟随|缓冲|follower',text,re.I):
        bind('gain',1)
    order, exclude = [], []
    for kind, pattern in STAGES.items():
        hits = list(re.finditer(pattern, text, re.I))
        if len(hits)>1:
            raise ValueError('模块重复，请明确是否要求多级电路。')
        if hits:
            pos = hits[0].start()
            if re.search(r'(不要|不用|无需|禁止|不允许)(?:使用|加)?\s*$',text[:pos]):
                exclude.append(kind)
            else:
                order.append((pos,kind))
    if re.search(r'不要放大|禁止放大|不放大',text) and (
            goal['output_max_v']>goal['input_max_v'] or goal.get('gain',1)>1):
        raise ValueError('目标要求增益大于 1，与禁止放大冲突。')
    goal.update(order=[kind for _,kind in sorted(order)], exclude=exclude)
    return goal


def proposal(request):
    if not is_mapping(request):
        return None
    try:
        return plan_signal(extract_goal(request))
    except ValueError as exc:
        return {'error':str(exc)}


def followup(previous, question):
    """Only a narrow, explicit continuation may carry over prior electrical conditions."""
    old = previous.get('chain_plan',{})
    if not old:
        return None
    text = normalize(question).strip(' 。!')
    if old.get('error') and re.fullmatch(r'(?:供电|电源|截止频率)'+EQ+NUMBER+r'\s*(?:m?V|[kM]?Hz)',text):
        return proposal(previous['question']+'，'+text)
    if not old.get('selected'):
        return None
    goal = old['goal'].copy()
    change = re.fullmatch(r'(?:将|把)?(供电|电源|截止频率)\s*(?:改成|调整为|改为|换成)\s*('+NUMBER+
                          r')\s*(m?V|[kM]?Hz)(?:,\s*(?:重新)?(?:规划|生成\s*PCB|仿真))?',text,re.I)
    if change:
        param = 'cutoff_hz' if change[1]=='截止频率' else 'supply_v'
        m = AMOUNT.fullmatch(change[2]+change[3])
        if not m:
            return {'error':'请核对供电或截止频率的单位。'}
        unit,n,symmetric = amount(*m.groups())
        if symmetric or unit != ('Hz' if param=='cutoff_hz' else 'V'):
            return {'error':'请核对供电或截止频率的单位。'}
        goal[param] = float(n)
    elif not re.fullmatch(r'(?:按|沿用|使用)(?:上面|刚才|这个|此|上一个)(?:的)?方案[, ]*'
                          r'(?:生成|制作|画)(?:一块)?\s*(?:PCB|电路板|KiCad\s*工程)',text,re.I):
        return None
    try:
        return plan_signal(goal)
    except ValueError as exc:
        return {'error':str(exc)}


def resolve_arguments(plan, supplied):
    if 'error' in plan:
        raise ValueError(plan['error'])
    expected = plan['selected']['arguments']
    if supplied != {'family':'signal_chain'} and (supplied != expected or any(type(v) is bool for v in supplied.values())):
        raise ValueError('工具参数与本轮目标推导不符，请只传 family=signal_chain。')
    return expected.copy()


def plan_summary(plan):
    if 'error' in plan:
        return '暂时无法按此目标生成电路。'+plan['error']
    choice = plan['selected']
    args = choice['arguments']
    labels = {'lowpass':'一阶 RC 低通','divider':'分压',
              'amplifier':'电压跟随' if args['gain']==1 else '同相放大'}
    path = ' → '.join(labels[key] for key in args['stages'])
    gain = choice['gain']
    text = (f"建议采用 **{path}**，运放选用 {plan['device']['part']}。"
            f"标称总增益 {gain:.6g}，输出约 {args['input_min_v']*gain:.6g}～{args['input_max_v']*gain:.6g} V。")
    if choice['cutoff_hz']:
        text += f"截止频率约 {choice['cutoff_hz']:.6g} Hz。"
    return text + '\n\n'+plan['device']['scope']+'。本轮只做了规划和计算。'
