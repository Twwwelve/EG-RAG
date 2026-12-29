"""Match real CAD capabilities against the user's words, never the planner's draft."""
import re

from ..design.device_library import ACTIVE
from ..design.electrical import split_request
from ..design.board_planner import onboard
from .analog_goal import STAGES, is_mapping, proposal, resolve_arguments
from .harness import NO_CAD, requested_cad, tmp117_only
from ..tools.engineering_retrieval import models
from ..tools.calculation_inputs import matches
from ..tools.datasheet_values import AMOUNT, INTERVAL, amount, normalize

FAMILIES = {
    'amplifier': (r'(?<!反)同相放大|非反相放大|non[- ]?inverting', {ACTIVE['amplifier'].part, *ACTIVE['amplifier'].aliases}),
    'ldo': (r'\bLDO\b|低压差|线性稳压', {ACTIVE['ldo'].part, *ACTIVE['ldo'].aliases}),
    'i2c_temperature': (r'I[²2]C.{0,10}(?:温度|测温)|(?:温度|测温).{0,10}I[²2]C', {ACTIVE['i2c_temperature'].part, *ACTIVE['i2c_temperature'].aliases}),
}
CAD_KINDS = {'tmp117_schematic','tmp117_pcb','topology_pcb','kicad_revision'}
MODIFY = re.compile(r'修改|改线|重布线|重新布线|替换|移动|改为|改成|调整|编辑|更改|更新|改到|换成|改接|改阻值|重连|reroute|edit|modify', re.I)


PIN_CLAIM = re.compile(
    r'(?:引脚|管脚|脚位|\bpin\s*#?|[UJ]\d+\.)\s*\d+|\d+\s*(?:号\s*)?(?:引?脚|管脚)|'
    r'(?<![\w.])\d+\s*(?:[=→:：(（]|接)\s*(?:V[A-Z]|GND|OUT|IN\b)|'
    r'(?:VDD|VSS|VCC|GND)\s*(?:[=→:(（]|接)\s*\d+(?![.\d]|\s*[umμ]?V)', re.I)


def bind_pin_networks(answer, designs):
    """Replace freehand pin assignments with this build's checked connections."""
    boards = [d for d in designs if d.get('status') == 'verified' and d.get('pin_networks')]
    if not boards:
        return answer
    # Keep Markdown tables together so a removed header cannot leave unsafe rows behind.
    blocks = re.findall(r'(?:^[ \t]*\|.*(?:\n|$))+|^.+(?:\n|$)|^\n', answer, re.M)
    kept = []
    for block in blocks:
        text = re.sub(r'[*`_]', '', block)
        if PIN_CLAIM.search(text) or (text.lstrip().startswith('|') and
                re.search(r'引脚|管脚|脚位|\bpin\b|\|\s*\d+\s*\|\s*(?:VDD|VSS|GND|VCC)',text,re.I)):
            continue
        kept.append(block)
    if len(kept) == len(blocks):
        return answer
    for board in boards:
        pins = '，'.join(f'`{pin}` 接 `{net}`' for pin,net in sorted(board['pin_networks'].items()))
        kept.append(f"\n\n**{board['title']} · 已核验的工程连接**\n\n{pins}。")
    return ''.join(kept).strip()


def simulation_requested(request):
    """An execution request, not an explanation of SPICE or a negative constraint."""
    if re.search(r'(?:不需要|无需|不用|不要|不做|不再|不要求|如何|怎么|什么是|解释)\s*(?:做|进行|运行|用)?\s*(?:ngspice|仿真)|仿真(?:原理|是什么|方法)', request, re.I):
        return False
    return bool(re.search(r'仿真|(?:运行|用|跑)\s*ngspice|\bsimulate\b', request, re.I))


def simulation_gap(request, family):
    if re.search(r'环路|稳定性|相位|纹波|频响|带宽|失真|噪声|PSRR|ESR|厂商模型|温漂|饱和|过冲|降额|摆率|时序',request,re.I):
        return '当前简化仿真只核对同相增益、输出电容短时压降或总线上升时间，无法验证要求的器件动态特性。'
    if family == 'ldo':
        for m in AMOUNT.finditer(normalize(request)):
            unit,n,symmetric = amount(*m.groups())
            if unit=='F' and (symmetric or not matches(float(n)*1e6,2.2)):
                return '当前 LDO 模板采用 2.2 μF 标称电容，无法用它验证指定的其他容值。'
            if unit=='s' and (symmetric or not matches(float(n)*1e6,1)):
                return '当前 LDO 模板只模拟输出电容独立供电 1 μs。'
    return ''


def chain_stages(text):
    order = []
    for stage,pattern in STAGES.items():
        match = re.search(pattern,text,re.I)
        if match:
            order.append((match.start(),stage))
    if not any(stage=='amplifier' for _,stage in order):
        part = re.search(r'MCP6001R',text,re.I)
        if part:
            order.append((part.start(),'amplifier'))
    return [stage for _,stage in sorted(order)]


def topology_family(request):
    from ..design.pro_planning import candidate
    if candidate(request) or onboard(request):
        return 'multi'
    request = split_request(request)[0] or request
    parts = models(request)
    named = {family for family,(pattern,_) in FAMILIES.items() if re.search(pattern,request,re.I|re.ASCII)}
    stages = chain_stages(request)
    if re.search(r'高通|带通|带阻|二阶|多阶|差分放大|(?<!非)反相放大|high[- ]?pass|band[- ]?pass',request,re.I):
        return None
    if is_mapping(request):
        return 'signal_chain' if parts <= FAMILIES['amplifier'][1] and not named-{'amplifier'} else None
    if 'divider' in stages or 'lowpass' in stages:
        if ('amplifier' in stages and parts <= FAMILIES['amplifier'][1] and not named-{'amplifier'}
                and not re.search(r'排除|不要用|不用这个|不要分压|不要低通|不要放大|buck|boost|开关稳压',request,re.I)):
            return 'signal_chain'
        return None
    candidates = [family for family,(_,aliases) in FAMILIES.items()
                  if (not parts or parts <= aliases) and (not named or family in named)]
    if len(candidates) != 1 or re.search(r'(?<!非)反相放大|开关稳压|降压型开关|buck|boost|排除|不要用|不用这个', request, re.I):
        return None
    return candidates[0]


def existing_project(request):
    return bool(re.search(r'KiCad|原理图|PCB|电路板|网表|DRC|ERC|改线|布线|续做.{0,12}工程|导入.{0,8}工程',request,re.I)
                and re.search(r'导入|续做|已有|现有|原工程|已绑定|\.kicad_(?:sch|pcb|pro)|(?:修改|编辑|继续).{0,12}(?:KiCad|工程)', request,re.I))


def cad_kind(request, explicit='auto'):
    if explicit in {'text','project_files'}:
        return None
    if NO_CAD.search(request):
        return 'unsupported_cad' if explicit != 'auto' else None
    revision = existing_project(request) and (MODIFY.search(request) or
                re.search(r'导入|续做|重跑|重新跑|核验|运行|检查|校验|import|rerun', request, re.I))
    if explicit == 'kicad_revision' or revision:
        return 'kicad_revision' if explicit in {'auto','kicad_revision'} else 'unsupported_cad'
    if explicit.startswith('tmp117_'):
        return explicit if not models(request) or tmp117_only(request) else 'unsupported_cad'
    from ..design.pro_planning import candidate
    if candidate(request):
        return 'topology_pcb'
    if explicit == 'auto' and not requested_cad(request):
        return None
    if explicit == 'auto' and tmp117_only(request):
        return 'tmp117_pcb' if re.search(r'PCB|电路板|布线|板图|DRC',request,re.I) else 'tmp117_schematic'
    return 'topology_pcb' if topology_family(request) else 'unsupported_cad'


def check_topology_inputs(request, arguments, approved=None):
    """Compare unambiguous physical values before launching EDA, independent of planner text."""
    if arguments.get('family')=='multi':
        from ..design.pro_planning import bind,candidate
        if candidate(request):
            if set(arguments)!={'family','intent'}:
                raise ValueError('请在 intent 中提交完整 Circuit IR，包括所有器件和引脚网络。')
            if isinstance(arguments['intent'],dict) and 'version' in arguments['intent']:
                from ..design.ir_checks import audit
                audit(arguments['intent'],request,approved=approved)
                return
            bind(request,arguments['intent'])
            return
        if not onboard(request) or set(arguments)!={'family'}:
            raise ValueError('同板需求只能提交 family=multi，器件和网络由规划器按原始要求选择。')
        return
    text = normalize(split_request(request)[0] or request)
    family = arguments['family']
    if family == 'signal_chain' and is_mapping(request):
        resolve_arguments(proposal(request), arguments)
        return
    expected = {}
    def bind(key,value):
        if key in expected and expected[key] != value:
            raise ValueError(f'{key} 有多组条件，请先确认本次使用的数值。')
        expected[key] = value
    if family == 'signal_chain':
        order = chain_stages(text)
        proposed = arguments.get('stages')
        if (not isinstance(proposed,list) or not all(isinstance(s,str) for s in proposed)
                or sorted(order)!=sorted(proposed)):
            raise ValueError('工具模块与要求不一致，请逐项核对分压、低通和运放。')
        if proposed != order:
            raise ValueError('模块连接顺序与题设不符，请按信号从输入到输出的顺序列出各级。')
        if re.search(r'跟随|缓冲|follower',text,re.I):
            bind('gain',1)
        if re.search(r'总增益|整体增益|全链路增益',text) and 'divider' in order:
            raise ValueError('分压比和运放级增益需要分别确认，请标出运放级增益。')
        for value,percent in re.findall(r'(?:分压(?:比|到|至|为)?|衰减到)\s*(?:为|=|:)?\s*(\d+(?:\.\d+)?)\s*(%?)',text):
            bind('ratio',float(value)/(100 if percent else 1))
        if re.search(r'分压.{0,4}一半|二分之一',text):
            bind('ratio',.5)
    if family in {'amplifier','signal_chain'}:
        for interval in INTERVAL.finditer(text):
            if re.search(r'输入(?:信号|范围|电压)*\s*[=:为]?\s*$',text[:interval.start()]):
                a,u,b,v = interval.groups()
                low,high = amount(a,u or v),amount(b,v)
                if low[0]==high[0]=='V':
                    bind('input_min_v',float(low[1]))
                    bind('input_max_v',float(high[1]))
        for gain in re.findall(r'(?:增益|放大)\s*[=:为]?\s*(\d+(?:\.\d+)?)\s*倍?',text):
            bind('gain',float(gain))
    for m in AMOUNT.finditer(text):
        unit,n,symmetric = amount(*m.groups())
        if symmetric:
            continue
        left,right = text[:m.start()],text[m.end():]
        if unit=='V':
            if re.search(r'(?:供电|电源|VDD|VCC|VS)\s*[=:为]?\s*$',left,re.I) or re.match(r'\s*(?:供电|电源)',right):
                bind('supply_v',float(n))
            elif family=='ldo':
                if re.search(r'(?:输入|VIN)\s*[=:为]?\s*$',left,re.I) or re.match(r'\s*(?:转|降到|降至|→|->)',right):
                    bind('supply_v',float(n))
                elif re.search(r'(?:输出|VOUT|转|降到|降至|→|->)\s*[=:为]?\s*$',left,re.I) or re.match(r'\s*输出',right):
                    bind('output_v',float(n))
        elif family=='signal_chain' and unit=='Hz':
            if 'lowpass' in order and (re.search(r'(?:截止(?:频率)?|低通(?:滤波器?)?|f_?c)\s*[=:为]?\s*$',left,re.I)
                                       or re.match(r'\s*(?:截止|低通)',right)):
                bind('cutoff_hz',float(n))
        elif family=='signal_chain' and unit in {'Ω','F'}:
            raise ValueError('当前组合电路自动选取阻容值，不能保证指定的元件值或外接负载。')
        elif family=='ldo' and unit=='A':
            bind('load_ma',float(n*1000))
        elif family=='i2c_temperature' and unit in {'F','Hz'}:
            if unit=='Hz':
                bind('speed_khz',float(n/1000))
            elif re.search(r'总线电容|Cb',left[-12:],re.I):
                bind('bus_pf',float(n*10**12))
    if family=='i2c_temperature' and any(int(address,16)!=0x48 for address in re.findall(r'0x[\da-f]+',text,re.I)):
        raise ValueError('当前温度外设生成器的地址固定为 0x48。')
    if family=='signal_chain':
        required = {'supply_v','input_min_v','input_max_v','gain'}
        if 'divider' in order:
            required.add('ratio')
        if 'lowpass' in order:
            required.add('cutoff_hz')
        missing = required-set(expected)
        if missing:
            labels = dict(supply_v='供电',input_min_v='输入下限',input_max_v='输入上限',
                          ratio='分压比',gain='运放级增益',cutoff_hz='截止频率')
            raise ValueError('请明确组合电路的'+'、'.join(labels[k] for k in sorted(missing))+'，不使用推测值。')
    for field,value in expected.items():
        if not matches(arguments.get(field),value):
            raise ValueError(f'工具参数 {field} 与题设不符，要求 {value:g}。')


SET_VALUE = re.compile(
    r'(?<![A-Za-z0-9])([RCL]\d+)\s*(?:阻值|容值|的值)?\s*(?:改为|改成|换成|调整为|设为|设置为|=)\s*'
    r'(\d+(?:\.\d+)?\s*[pnuμmkKM]?(?:Ω|F|H|欧姆)?)(?![A-Za-z0-9.])')


def component_value(ref, text):
    raw = normalize(text).replace('欧姆','Ω').replace(' ','')
    if ref.startswith('R') and re.fullmatch(r'\d+(?:\.\d+)?[mkKM]?',raw):
        raw += 'Ω'
    match = AMOUNT.fullmatch(raw)
    return amount(*match.groups()) if match else raw


def check_revision_inputs(request, arguments):
    """Block an unrelated component edit before an incorrect revision can be promoted."""
    values = {ref:component_value(ref,value) for ref,value in SET_VALUE.findall(normalize(request))}
    if not values:
        return
    changed = {}
    for operation in arguments.get('operations',[]):
        if not isinstance(operation,dict):
            raise ValueError('修改操作格式不正确。')
        if operation.get('op')=='set_value':
            ref = operation['ref']
            if not isinstance(ref,str) or not isinstance(operation.get('value'),str):
                raise ValueError('位号和元件值必须为文本。')
            changed[ref] = component_value(ref,operation['value'])
    if changed != values:
        raise ValueError('元件位号或新值与要求不符，请检查 '+'、'.join(values)+'。')
