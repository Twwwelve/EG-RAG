"""Finite capability search. User constraints stay immutable between board revisions."""
from itertools import product
import math
import re

from .device_library import MODULES, REGULATORS
from ..tools.engineering_retrieval import models
from .electrical import split_request

POWER = r'稳压|降压|LDO|电源转换'
TEMP = r'测温|温度(?:传感器|采集|检测|监测|测量)'
ADC = r'ADC|模数转换|模拟(?:量|信号|电压)?采集'
AMP = r'同相放大|运放|缓冲|跟随|放大器|放大\s*\d|增益'


def functions(text):
    return [role for role,pat in [('regulate',POWER),('amplify',AMP),('sample',ADC),('temperature',TEMP)]
            if re.search(pat,text,re.I)]


def onboard(text):
    main, _ = split_request(text)
    return len(functions(main))>=2 and bool(re.search(
        r'同(?:一|张|块|板)|板载|集成|合板|一块板|单板|多器件|共板|一张板|板上|片上|一(?:块|张).{0,18}(?:PCB|电路板)',main,re.I))


def _number(text, pattern, unit, label):
    hits = re.findall(r'(?:'+pattern+r')\s*(?:为|是|=|:|：)?\s*(\d+(?:\.\d+)?)\s*'+unit,text,re.I)
    if len(set(map(float,hits)))!=1:
        raise ValueError('请明确唯一的'+label)
    return float(hits[0])


def requirements(text):
    roles = functions(text)
    if not onboard(text) or split_request(text)[1] or re.search(
            r'双路|两路|三路|四路|差分|反相|负电|双电源|滤波|分压|升压|开关电源|风扇|显示|电机|无线|不需要|不要|不用|无需|多通道|多路|SPI|MCU|USB|蓝牙|电池充电|仿真|0x|中断|ALERT',text,re.I):
        raise ValueError('板内组合支持单电源、单端放大、单路采样、温度和 I²C。指定额外功能或板外接口时请先拆分需求。')
    if re.search(r'(?<!\d)(?:\d+)\s*(?:MHz|SPS|位|mm|mA|kΩ|Ω|us|ns|℃|°C|k?欧|[unμ]F|%|路|颗)|±|双通道|负载|热插拔|断电|上电顺序|全温',text,re.I):
        raise ValueError('当前板内规划不能保证指定的封装尺寸、负载、分辨率或附加时序等要求。')
    supplies=re.sub(r'(\d+(?:\.\d+)?)\s*V\s*供电',r'供电 \1 V',text,flags=re.I)
    vin = _number(supplies,r'输入电源|电源输入|供电|VIN|输入供电|电源电压',r'V','输入供电（V）')
    g = dict(supply_v=vin)
    if 'amplify' in roles or 'sample' in roles:
        ranges = re.findall(r'(\d+(?:\.\d+)?)\s*V?\s*(?:到|至|~|～|–|-)\s*(\d+(?:\.\d+)?)\s*V',text,re.I)
        if len(ranges)!=1:
            raise ValueError('请给出单端模拟输入上下限（V）。')
        a,b = map(float,ranges[0])
        if not 0<=a<b or re.search(r'[-−]\s*\d+(?:\.\d+)?\s*V?\s*(?:到|至|~|～|–|-)',text):
            raise ValueError('仅支持非负、递增的单端输入范围。')
        gain = 1
        if re.search('跟随|缓冲',text) and re.search(r'(?:增益|放大)\s*[2-9]',text):
            raise ValueError('缓冲跟随与增益条件冲突。')
        if 'amplify' in roles and not re.search('跟随|缓冲',text):
            gain=_number(text,'增益|放大',r'倍','同相增益（倍）')
        if gain not in (1,2,3,11):
            raise ValueError('当前反馈阻值组合只覆盖 1、2、3 或 11 倍。')
        g.update(input_min_v=a,input_max_v=b,gain=gain)
    if {'sample','temperature'}.intersection(roles):
        g['speed_khz']=_number(text,r'速率|频率|时钟|I[²2]C(?:总线)?',r'kHz','I²C 速率（kHz）')
        g['bus_pf']=_number(text,'总线电容|总电容|总线总电容',r'pF','总线总电容（pF）')
        if g['speed_khz'] not in (100,400) or not 0<g['bus_pf']<=400:
            raise ValueError('当前只支持 100/400 kHz、0 至 400 pF 的总线。')
    rails = re.findall(r'(?:稳压到|稳压至|降至|降到|转|稳压输出|电源轨|板内电压|LDO\s*输出|逻辑电压)\s*(?:为|=)?\s*(\d+(?:\.\d+)?)\s*V',text,re.I)
    voltages={float(n) for n in re.findall(r'(\d+(?:\.\d+)?)\s*V\b',text,re.I|re.ASCII)}
    if voltages-{vin,g.get('input_min_v'),g.get('input_max_v'),*map(float,rails)}:
        raise ValueError('存在未绑定的电压，请分别标明供电、稳压输出和模拟输入范围。')
    if len(set(map(float,rails)))>1:
        raise ValueError('请明确板内电源轨。')
    if rails:
        g['output_v']=float(rails[0])
    if not all(math.isfinite(n) for n in g.values()):
        raise ValueError('电路条件需为有限数值。')
    known = {name for cards in MODULES.values() for c in cards for name in (c.part,*c.aliases)}
    names = models(text)
    if names-known:
        raise ValueError('板上型号尚未核定，不能用其他器件替代。')
    return roles,g,names


def select(text):
    roles,g,names = requirements(text)
    supply = g['supply_v']
    if 'regulate' not in roles and (g.get('output_v',supply)!=supply or
            any(all(supply>c.supply[1] for c in MODULES[r]) for r in roles)):
        roles.insert(0,'regulate')
    choices=[]
    for cards in product(*(MODULES[r] for r in roles)):
        by_role=dict(zip(roles,cards))
        if names-{v for c in cards for v in (c.part,*c.aliases)}:
            continue
        reg=by_role.get('regulate')
        rail=next((v for v,c in REGULATORS.items() if c==reg),supply)
        if g.get('output_v',rail)!=rail:
            continue
        if any(not c.supply[0]<=(supply if role=='regulate' else rail)<=c.supply[1]
               for role,c in by_role.items()):
            continue
        amp=by_role.get('amplify')
        if amp and g['input_min_v']<amp.input_floor:
            continue
        if g.get('input_max_v',0)*g.get('gain',1)>rail-(amp.headroom if amp else 0):
            continue
        choices.append((rail,dict(family='multi',goal=g,rail=rail,
            modules={r:c.part for r,c in by_role.items()},
            straps={r:'GND' for r,c in by_role.items() if 'address' in {pin[0] for pin in c.pins}},
            pullup=4700 if 'bus_pf' in g else None)))
    if not choices:
        raise ValueError('无满足供电、型号及模拟输出余量的组合，未修改输入范围或增益。')
    return max(choices,key=lambda x:x[0])[1]
