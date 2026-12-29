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


def requirements(text, library=MODULES):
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
    known = {name for cards in library.values() for c in cards for name in (c.part,*c.aliases)}
    names = models(text)
    if names-known:
        raise ValueError('板上型号尚未核定，不能用其他器件替代。')
    return roles,g,names


def catalog_roles(text):
    roles=functions(text)
    if 'regulate' not in roles and ('temperature' in roles or re.search('电源轨|逻辑电压|板内电压',text)):
        roles.append('regulate')
    return roles


def select(text,catalog=None,report=None):
    from .catalog import card
    entries={e['part']:e for e in (catalog or {}).get('items',[])}
    library=MODULES.copy()
    if catalog is not None:
        for role in ('sample','regulate'):
            library[role]=tuple(card(e) for e in entries.values() if e['role']==role)
    intent=(catalog or {}).get('intent')
    if intent is not None:
        from .pro_planning import bind
        roles,g,priorities=bind(text,intent)
        names=models(text)
    else:
        bits=re.findall(r'(?:ADC\s*)?(?:分辨率)?\s*(?:至少|最低|不低于|≥)?\s*(\d+)\s*(?:位|bits?\b)',text,re.I)
        if bits and (len(set(bits))!=1 or 'sample' not in functions(text) or not catalog
                     or re.search('最多|至多|不得超过|必须是|不高于',text)):
            raise ValueError('请明确 ADC 最低分辨率。')
        clean=re.sub(r'\d+\s*(?:位|bits?\b)','',text,flags=re.I)
        roles,g,names = requirements(clean,library)
        if bits:
            g['min_bits']=int(bits[0])
    if re.search(r'(?:预算|不超过|低于|小于|≤)\s*[\d.]+\s*(?:美?元|USD|[μum]?W)|[¥$￥]|[\d.]+\s*(?:μA|uA|mW|μW)',text,re.I):
        raise ValueError('选型仅支持相对优先级，暂不能保证指定预算或整板功耗。')
    supply = g['supply_v']
    if 'regulate' not in roles and (g.get('output_v',supply)!=supply or
            any(all(supply>c.supply[1] for c in library[r]) for r in roles)):
        roles.insert(0,'regulate')
    if any(not library[r] for r in roles):
        raise ValueError('手册及本机封装未能确认所需器件，无法选型。')
    metrics=[('cost',r'低成本|成本优先|便宜|最省钱|价格优先|最低成本|成本最低'),
             ('power',r'低功耗|省电|功耗优先|功耗最低'),
             ('accuracy',r'高精度|精度优先|精度最高|高分辨率'),
             ('margin',r'余量优先|裕量优先|最大余量|余量最大')]
    matches=[(m.start(),key) for key,pat in metrics if (m:=re.search(pat,text))]
    if intent is None:
        priorities=[key for _,key in sorted(matches)]
    if 'accuracy' in priorities and 'sample' not in roles:
        raise ValueError('精度比较目前需要板载 ADC。')
    if 'power' in priorities and 'bus_pf' not in g:
        raise ValueError('缺少可比的功耗工况。')
    quotes=(catalog or {}).get('quotes',{}).get('parts',{})
    local=(catalog or {}).get('quotes',{}).get('currency')=='CNY'
    choices=[]
    missing_quotes=set()
    floor_errors=set()
    for cards in product(*(library[r] for r in roles)):
        by_role=dict(zip(roles,cards))
        if names-{v for c in cards for v in (c.part,*c.aliases)}:
            continue
        reg=by_role.get('regulate')
        bindings={r:entries[c.part] for r,c in by_role.items() if c.part in entries}
        rail=bindings.get('regulate',{}).get('output_v',next((v for v,c in REGULATORS.items() if c==reg),supply))
        if g.get('output_v',rail)!=rail:
            continue
        if any(not c.supply[0]<=(supply if role=='regulate' else rail)<=c.supply[1]
               for role,c in by_role.items()):
            continue
        amp=by_role.get('amplify')
        if amp and g['input_min_v']<amp.input_floor:
            floor_errors.add(f"{amp.part} 当前设计规则要求输入下限至少 {amp.input_floor:g} V，实际要求为 {g['input_min_v']:g} V")
            continue
        if g.get('input_max_v',0)*g.get('gain',1)>rail-(amp.headroom if amp else 0):
            continue
        adc=bindings.get('sample',{})
        if adc.get('bits',0)<g.get('min_bits',0):
            continue
        plan=dict(family='multi',goal=g,rail=rail,
            modules={r:c.part for r,c in by_role.items()},
            straps={r:'GND' for r,c in by_role.items() if 'address' in {pin[0] for pin in c.pins}},
            pullup=4700 if 'bus_pf' in g else None)
        if bindings:
            plan['bindings']=bindings
        prices=[quotes.get(item['part'],{}).get('unit') for item in bindings.values()]
        if local:
            unavailable={c.part for c in cards if c.part not in quotes}
            if unavailable:
                missing_quotes.update(unavailable)
                continue
            prices=[quotes[c.part]['total'] for c in cards]
        cost=round(sum(prices),5) if prices and all(type(x) in (int,float) and math.isfinite(x) and x>0 for x in prices) else None
        if local and not cost:
            continue
        # Compare the same two asserted pull-ups for every rail. Actual R follows the bus audit.
        power=round(2000*rail**2/4700,5) if plan['pullup'] else None
        margin=round(rail-g.get('input_max_v',0)*g.get('gain',1)-(amp.headroom if amp else 0),6)
        row=dict(parts=plan['modules'],rail=rail,cost_usd=cost,pullups_mw=power,headroom_v=margin,
                 bits=adc.get('bits'),gain_error_pct=adc.get('gain_error_pct'),adc_mw=adc.get('power_mw'))
        if local:
            row.update(cost_usd=None,cost_cny=cost)
        rank=dict(cost=(cost if cost is not None else math.inf,),power=(power or 0,adc.get('power_mw',0)),
                  accuracy=(adc.get('gain_error_pct',0),-adc.get('bits',0)),margin=(-margin,))
        score=tuple(rank[k] for k in priorities+['margin','accuracy','cost'])
        choices.append((score,plan,row))
    if not choices:
        if missing_quotes:
            raise ValueError('电气条件匹配，但以下器件未取得符合采购数量的立创商城报价与库存，未生成工程。'+'、'.join(sorted(missing_quotes)))
        if floor_errors:
            raise ValueError('；'.join(sorted(floor_errors))+'。请更换前端方案，不能擅自提高输入下限。')
        raise ValueError('无满足供电、分辨率、型号及模拟输出余量的组合，未修改输入范围或增益。')
    choices.sort(key=lambda v:v[0])
    if not local and 'cost' in priorities and not any(row['cost_usd'] is not None for _,_,row in choices):
        raise ValueError('无同一采购口径的有效报价，无法比较成本。')
    if report is not None:
        report.update(priorities=priorities or ['margin','accuracy','cost'],candidates=[c[2] for c in choices])
        if intent is not None:
            report['intent']=intent
        if local:
            report['purchase']={name:quotes[name] for name in choices[0][1]['modules'].values()}
    return choices[0][1]
