"""Model-selected functional blocks. Ground physical values before creating any files."""
import math
import re

from ..integrations.lcsc import requested

BLOCKS = ('regulate','amplify','sample','temperature')
PRIORITIES = ('cost','accuracy','power','margin')
FIELDS = ('supply_v','output_v','input_min_v','input_max_v','gain','min_bits','speed_khz','bus_pf')
TOOL = {'type':'function','function':{
    'name':'build_topology_project',
    'description':'按需求选择同板功能模块并提交可核验的工程计划。由工具查原厂手册、选料、连线、创建专业版原理图和 PCB。',
    'parameters':{'type':'object','additionalProperties':False,'required':['family','intent'],'properties':{
        'family':{'type':'string','enum':['multi']},
        'intent':{'type':'object','additionalProperties':False,
            'required':['blocks','priorities','supply_v','speed_khz','bus_pf'],
            'properties':{
                'blocks':{'type':'array','items':{'type':'string','enum':list(BLOCKS)}},
                'priorities':{'type':'array','items':{'type':'string','enum':list(PRIORITIES)}},
                **{k:{'type':'number'} for k in FIELDS}}}}}}}

PROMPT = """你负责嘉立创 EDA 专业版新工程的功能规划。理解用户的场景，自主选择必要模块和优先级。
有实际出图需求且条件齐备时，只调用一次 build_topology_project，family=multi，传 intent 对象。
blocks 按供电和信号流选择，regulate 为板上固定 LDO，amplify 为同相运放或缓冲，
sample 为单端电压数字化 ADC，temperature 为数字测温，至少两个不同模块，后两者可共用 I²C。
从较高电源获得低压轨时可以主动加入稳压器。只指定外部供电时不要自填内部轨电压。
supply_v 外部电源，output_v 仅限用户指定的稳压输出，ADC 前原始输入范围用 input_min_v 和 input_max_v，
均换算到 V。运放增益 gain 只支持 1（跟随）、2、3、11。min_bits 仅填用户要求的最低 ADC 位数。
speed_khz 为 I²C 时钟 kHz，bus_pf 为总线电容 pF。priorities 依次列出用户关心的成本 cost、精度 accuracy、
功耗 power、余量 margin，无偏好用空数组。未指定的可选字段省略，不用零或 null 占位。
缺少外部供电、模拟输入范围、放大倍数或总线条件时只问缺项。禁止擅自增加功能、猜测参数、忽略额外需求。
如果只是咨询、条件不符或超出能力，直接简短说明，不调用出图工具。不能自行宣称已经出图。"""

def continue_request(question,turns):
    # Only resume a pending request for conditions in this same conversation.
    previous=turns[-1] if turns else {}
    pending=previous.get('pending_pro')
    if (not pending or requested(question) or not _VALUES.search(question)
            or re.search(r'取消|另外|新项目|先别|先不|不要|改为|改成|为什么|如何|[?？]',question)):
        return question
    return pending+'\n'+question


def candidate(text):
    return requested(text) and not re.search(
        r'标准版|(?:不要|不用|无需|禁止|先不|暂不).{0,12}(?:生成|出图|画|制板|嘉立创)|只(?:要|需|给)?(?:方案|解释|分析)|'
        r'(?:怎么|如何|是否|能否|可以吗|为什么).{0,12}(?:生成|画|出图|设计|做)|(?:支持|能做|可以做).{0,16}(?:吗|[?？])|(?:导入|修改|编辑|重布线).{0,8}(?:原有|已有|现有)', text,re.I
    ) and bool(re.search(r'生成|出图|画|绘制|帮.{0,5}做|做[个一张块出成]|出[个一张块]|请.{0,20}做|想.{0,14}板|落板|设计|布线|交付|导出|给我|需要|想要|build|design|draw|create',text,re.I))


_NUM=r'(?:\d+(?:\.\d+)?|\.\d+)'
_UNIT=r'mV|毫伏|伏特?|V|kHz|千赫兹?|MHz|兆赫兹?|Hz|赫兹|pF|皮法|nF|纳法|倍|位|bits?'
_VALUES=re.compile(r'(?<![\d.])('+_NUM+r')\s*(?:('+_UNIT+r')\s*)?(?:[~～—–至到-]\s*('+_NUM+r')\s*('+_UNIT+r'))(?![A-Za-z])|(?<![\d.])('+_NUM+r')\s*('+_UNIT+r')(?![A-Za-z])',re.I)
_UNITS={'v':('voltage',1),'伏':('voltage',1),'伏特':('voltage',1),'mv':('voltage',.001),'毫伏':('voltage',.001),
        'pf':('bus_pf',1),'皮法':('bus_pf',1),'nf':('bus_pf',1000),'纳法':('bus_pf',1000),
        'khz':('speed_khz',1),'千赫':('speed_khz',1),'千赫兹':('speed_khz',1),'hz':('speed_khz',.001),
        '赫兹':('speed_khz',.001),'mhz':('speed_khz',1000),'兆赫':('speed_khz',1000),'兆赫兹':('speed_khz',1000),
        '倍':('gain',1),'位':('min_bits',1),'bit':('min_bits',1),'bits':('min_bits',1)}


def bind(text,intent):
    """Return typed inputs shared by candidate ranking and independent acceptance."""
    from .board_planner import functions
    if not isinstance(intent,dict) or set(intent)-{'blocks','priorities',*FIELDS}:
        raise ValueError('请用受支持的 intent 字段规划专业版电路')
    blocks=intent.get('blocks')
    priorities=intent.get('priorities')
    for seq,allowed in ((blocks,BLOCKS),(priorities,PRIORITIES)):
        if (not isinstance(seq,list) or any(x not in allowed for x in seq) or len(set(seq))!=len(seq)):
            raise ValueError('模块或选型优先级无效')
    if len(blocks)<2 or not {'sample','temperature'}.intersection(blocks):
        raise ValueError('专业版当前支持至少两个模块，包含采样或测温')
    if re.search(r'负电|双电源|双路|多路|多通道|差分|反相|升压|滤波|分压|开关电源|电机|无线|蓝牙|显示屏|'
                 r'仿真|中断|SPI|USB|MCU|ALERT|0x|\d\s*(?:SPS|mm|mA|Ω|℃|°C|%|[μu]F)|±|负载|热插拔|全温',text,re.I):
        raise ValueError('存在当前板内规划未覆盖的接口、负载或额外要求，请先确认范围')
    demanded=set(functions(text))
    for role,pattern in {'sample':r'数字化|变成数字|采样|模数转换',
                         'temperature':r'测温|温度|气温',
                         'amplify':r'放大|缓冲|跟随',
                         'regulate':r'稳压|降到|降至'}.items():
        if re.search(pattern,text):
            demanded.add(role)
    if demanded-set(blocks):
        raise ValueError('规划遗漏了用户要求的功能模块')
    roles=[r for r in BLOCKS if r in blocks]
    g={k:intent[k] for k in FIELDS if k in intent}
    if any(type(v) not in (int,float) or not math.isfinite(v) for v in g.values()):
        raise ValueError('数值字段需为有限数字')
    required={'supply_v','bus_pf','speed_khz'}
    if {'sample','amplify'}.intersection(roles):
        required.update(('input_min_v','input_max_v'))
    if 'amplify' in roles:
        required.add('gain')
    optional=({'min_bits'} if 'sample' in roles else set()) | ({'output_v'} if 'regulate' in roles else set())
    if required-g.keys() or g.keys()-required-optional:
        raise ValueError('缺少必要实参或存在多余实参 '+','.join(sorted((required-g.keys())|(g.keys()-required-optional))))
    if g['speed_khz'] not in (100,400) or not 0<g['bus_pf']<=400 or g.get('gain',1) not in (1,2,3,11):
        raise ValueError('请核对 I²C 速率、总电容和增益')
    if 'input_min_v' in g and not 0<=g['input_min_v']<g['input_max_v']:
        raise ValueError('模拟输入范围需非负且递增')
    found={}
    for m in _VALUES.finditer(text):
        if re.search(r'[-−负]\s*$',text[:m.start()]):
            raise ValueError('负数或含糊的范围不支持')
        a,u,b,v,c,w=m.groups()
        for n,unit in ([(a,u or v),(b,v)] if a else [(c,w)]):
            key,scale=_UNITS[unit.lower()]
            found.setdefault(key,set()).add(round(float(n)*scale,10))
        if not a and key=='voltage':
            before=text[max(0,m.start()-14):m.start()]
            for field,pat in [('input_min_v',r'(?:最低|下限|最小值)\s*(?:是|为|约)?\s*$'),
                              ('input_max_v',r'(?:最高|上限|最大值)\s*(?:是|为|约)?\s*$'),
                              ('supply_v',r'(?:供电|输入电源|外部电源|电源有)\s*(?:是|为|只有|约)?\s*$'),
                              ('output_v',r'(?:稳压到|稳压至|降到|降至)\s*$')]:
                if re.search(pat,before) and g.get(field)!=round(float(c)*scale,10):
                    raise ValueError(field+' 与用户给出的电压不符')
        if a and (key!='voltage' or (round(float(a)*_UNITS[(u or v).lower()][1],10),round(float(b)*scale,10))
                  !=(g.get('input_min_v'),g.get('input_max_v'))):
            raise ValueError('模拟范围与原文不一致')
    if 'gain' in g and g['gain']==1 and re.search('跟随|缓冲|隔离源阻抗',text):
        found.setdefault('gain',set()).add(1)
    expected={}
    for k,value in g.items():
        expected.setdefault('voltage' if k.endswith('_v') else k,set()).add(value)
    if found!=expected:
        raise ValueError('输入数值与原文不一致，请核对单位、上下限及遗漏值。已识别 '+str(found))
    if 'output_v' in g and g['output_v']>=g['supply_v']:
        raise ValueError('稳压输出必须低于输入电源')
    if 'sample' in roles:
        g.setdefault('gain',1)
    return roles,g,priorities
