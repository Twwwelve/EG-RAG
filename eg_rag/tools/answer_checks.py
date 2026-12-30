"""Delivery checks for source-backed answers and computed design alternatives."""
import math
import re
import unicodedata

from .calculation_inputs import FIELDS


LOOKUP = re.compile(r'(?:查(?:一下|下|阅|找|询)?|找找|(?:自己|自行|请|帮我)找|给出|提供|参照|搜索|检索|回读|核对|根据|依据|引用|参考|读取).{0,22}(?:知识库|资料|笔记|手册|文献|来源|原文|数据表)|(?:知识库|手册|资料).{0,12}(?:查|检索)|(?:look\s*up|search|consult|cite|according to).{0,32}(?:source|datasheet|knowledge base|notes?|manual)', re.I)
ADVICE = re.compile(r'建议|推荐|可改|改[成为]|调整[为到]|选[用择取]|换[成为]|可用|宜取|应取|可取|设为|替换|减[小至到]|增[大至到]|不妨|recommend|suggest|replace|choose|change to|use\s+(?:a\s+)?\d', re.I)
AMOUNT = re.compile(r'\d\s*(?:[mkMnuµμp千兆]?(?:Ω|欧|ohms?\b|Hz|[FVAHs](?![a-z]))|k\b|倍|%)', re.I)
ELECTRICAL_AMOUNT = re.compile(r'\d\s*[mkMnuµμp千兆]?(?:Ω|欧|ohms?\b|[FVH](?![a-z]))', re.I)
TAG = re.compile(r'\[([^\[\]\n]+)\](?:\(([^)\n]+)\))?')
PARAMETER = re.compile(r'阻值|电阻|电容|电感|参数|上拉|取值|反馈|resistor|capacit|induct', re.I)
RATING = re.compile(r'推荐(?:的)?(?:(?:工作|操作|运行)(?:条件|范围|电压|电源)|(?:供电|电源)(?:电压)?范围)|recommended operating (?:conditions?|range|voltage)', re.I)


def asks_for_candidate(question):
    # A request to check a handbook recommendation is a baseline calculation.
    text = re.sub(r'(?:手册|资料|厂商)(?:中|的)?(?:建议|推荐)(?:值)?|(?:建议|推荐)值', '', RATING.sub('',question))
    if LOOKUP.search(question) and re.search(r'区分|区别|分清|差异', question):
        text = re.sub(r'推荐的?(?=标称|典型|最小|最大|工作范围)', '', text)
    # "如何选择器件和电阻" requests selection criteria; a numeric offer is still checked on delivery.
    text = re.sub(r'(?:如何|怎样|怎么)选[择取]?(?!\s*\d)', '', text)
    # Asking about a trend is not an instruction to pick a new component value.
    # Numeric proposals in an answer still go through offers_candidate.
    if (re.search(r'是否|会不会|吗|会怎样|影响|代价|变化|趋势|优缺点|取舍', text)
            and not re.search(r'推荐|建议|给[出我]|请.{0,8}(?:调整|修改|设计)|选取|选用|多少|取值|计算|复算', text)):
        text = re.sub(r'(?:减小|增大)(?!至|到|\s*\d)', '', text)
    text = re.sub(r'(?:不要|不用|别|无需|不必|不需要|不)(?:再)?(?:推荐|建议|指定|给出|调整|改动)[^，,。；;\n]*', '', text)
    supplied_change = re.search(r'如果|假设|现(?:在)?把|已经|换成|换为|改为|改成|设为|调整为', text)
    explicit_choice = re.search(r'推荐|建议|请.{0,6}选择|给.{0,6}(阻值|取值|方案)', text)
    if supplied_change and not explicit_choice and re.search(r'复算|核算|不变|满足|能否|是否|能.{0,5}吗|能据此|能直接', text):
        return False
    return bool(PARAMETER.search(text) and ADVICE.search(text))


def offers_candidate(answer, question=''):
    # An operating point explicitly supplied by the user may be repeated as a condition.
    for match in re.finditer(r'(?:改为|设为|调整为|换成)\s*(\d+(?:\.\d+)?(?:\s*(?:[kMmunpµμ]?(?:Ω|Hz|V|A|F)|倍))?)', question):
        condition = re.escape(match[1].strip())
        answer = re.sub(r'(?:改为|设为|调整为|换成)\s*'+condition+r'\s*(?:时|后|的情况下)', '', answer)

    # A supply in a heading and "选择运放" in the next sentence are not a
    # recommendation to change the supply. Keep actual component choices intact.
    answer = re.sub(r'\[([a-f0-9]{24})\]', '', answer)
    answer = re.sub(r'[*_\x60]', '', answer)
    for clause in re.split(r'[。，,；;！？]|\n\s*\n', answer):
        if not AMOUNT.search(clause):
            continue
        clause = re.sub(r'选[用择](?=(?:合适的?|适合的?)?(?:运放|器件|芯片|模块|放大器|传感器|比较器|转换器|稳压器))', '', clause)
        clause = re.sub(r'(?<=[Vv])\s*(?:下|时)?可用(?=\s*(?:$|[，,）)]))', '', clause)
        component_clause = re.sub(r'[+−-]?\d+(?:\.\d+)?\s*(?:°\s*[CF]|℃|℉)', '', clause)
        action = RATING.sub('',clause)
        action = re.sub(r'可用(?=的?(?:闭环)?带宽)|建议(?:按|先|检查|核对|确认|查看)|选用了', '', action)
        if any(re.match(r'\s*(?:[:：]|把|将|使用|用|采用|加|增加|更换为|换用)?\s*(?:(?:反馈|定时|负载|上拉|下拉|去耦|供电|电源|电阻|阻值|电容|电压|电流|频率|增益|[RCL]\d*)\s*)*'
                        r'(?:[=:：]|取|取值|为|至少|不小于|不超过|[≤≥<>])?\s*[±+-]?\d', action[m.end():], re.I)
               and AMOUNT.search(action[m.end():]) for m in ADVICE.finditer(action)) or re.search(
            r'(?:建议|推荐|改用|增大到|减小到|选用|换用|recommend|suggest|use)\s*(?:一[个只颗]|a\s+)?\s*\d', action, re.I
        ) or re.search(
            r'(?:电阻|电容|电感|上拉|阻值|\b[RC]\d*)\s*(?:宜|应|可)?(?:取|设为|至少|至多|[<>≤≥])', component_clause, re.I
        ):
            return True
    return False


def citation_gap(answer, hits):
    """Verify complete chunk IDs and linked source addresses against this turn."""
    cited = set()
    links = set()
    for token, link in TAG.findall(answer):
        if token in hits and re.fullmatch(r'[0-9a-f]{24}', token):
            cited.add(token)
        elif not link or re.fullmatch(r'[a-f0-9]{6,32}', token, re.I):
            return '引用需要使用本轮查到的完整片段 ID：[' + token + ']'
        if link:
            links.add(link)
    if not cited:
        return '请先查资料，再用本轮命中的完整 [24位片段ID] 引用原文。'
    urls = r'https?://[^\s)\]）。，；]+'
    sources = set()
    for key in cited:
        hit = hits[key]
        for item in [hit, *hit.get('source_context', [])]:
            if isinstance(item, dict):
                sources.update(str(item.get(k) or '') for k in ('url', 'source_url', 'path'))
                sources.update(re.findall(urls, str(item.get('text') or '')))
    links.update(url.rstrip('.') for url in re.findall(urls, answer))
    if links - sources:
        return '引用链接没有出现在对应的本轮资料中。'
    return ''


# Only components that may be selected by the designer, not operating limits.
ADJUSTABLE = {'i2c_pullup': ('pullup_ohm',), 'rc_lowpass': ('r_ohm','c_nf'),
              'voltage_divider': ('r_top_ohm','r_bottom_ohm'), 'noninverting_gain': ('rf_ohm','rg_ohm'),
              'buck_ccm': ('l_uh',)}
LIMITS = {
    'cutoff_hz': (r'截止频率', r'(?:kHz|Hz)', 'Hz'), 'loaded_v': (r'(?:带载)?输出(?:电压)?', r'(?:mV|V)', 'V'),
    'time_constant_s': (r'时间常数', r'(?:[umnμ]?s)', 's'),
    'gain_v_per_v': (r'(?:闭环)?增益', r'(?:倍|V/V)', 'V/V'), 'ripple_pp_a': (r'(?:电感)?纹波(?:电流)?', r'(?:mA|A)', 'A')
}


def output_limits(calc, question):
    limits = []
    for field, (label, units, unit) in LIMITS.items():
        if field not in calc['result']:
            continue
        pattern = label + r'\s*(?:能否|是否|应|须|必须|需|要|要求)*\s*(不超过|不得超过|不高于|至多|上限(?:为)?|<=|≤|低于|小于|<|不低于|不小于|不少于|至少|下限(?:为)?|>=|≥|高于|大于|>)\s*(\d+(?:\.\d+)?)\s*(' + units + ')'
        for op, value, raw_unit in re.findall(pattern, unicodedata.normalize('NFKC',question), re.I):
            relation = '<' if op in ('低于','小于','<') else '>' if op in ('高于','大于','>') else '>=' if op in ('不低于','不小于','不少于','至少','下限','下限为','>=','≥') else '<='
            scale = {'khz':1000,'mv':.001,'ma':.001,'ms':.001,'μs':1e-6,'us':1e-6,'ns':1e-9}.get(raw_unit.lower(),1)
            limits.append((field,relation,float(value)*scale,unit))
    return check_bounds(calc, limits)


def check_bounds(calc, limits):
    checks = []
    for field, op, bound, unit in limits:
        value = calc['inputs'][field] if field in calc['inputs'] else calc['result'][field]
        passed = {'<=':value<=bound, '>=':value>=bound, '<':value<bound, '>':value>bound}[op]
        checks.append(dict(field=field, relation=op, bound=bound, unit=unit, passed=passed))
    return checks


def candidate_receipt(method, baseline, changes, question, calculate):
    if not isinstance(changes, dict) or not changes or set(changes) - set(ADJUSTABLE[method]):
        raise ValueError('可调整字段：' + ', '.join(ADJUSTABLE[method]))
    for field, value in changes.items():
        label = '(?:' + FIELDS[field][3] + ')'
        fixed = rf'(?:保持|固定)\s*{label}(?![a-z])|{label}\s*(?:保持不变|固定|不变)'
        other_fields = [FIELDS[key][3] for key in ADJUSTABLE[method] if key != field]
        exclusive = r'只(?:能|允许)?(?:调整|改动|修改|改变|换|调|改)\s*(?:' + '|'.join(other_fields) + r')(?![a-z])'
        if value != baseline[field] and (re.search(fixed, question, re.I)
                                         or other_fields and re.search(exclusive, question, re.I)):
            raise ValueError(f'{field} 是用户要求保持的条件。')
    calc = calculate(method, {**baseline, **changes})
    limits = []
    if method == 'i2c_pullup':
        tol = baseline['tolerance_pct'] / 100
        low = 1000*(baseline['vpull_v']-baseline['vol_max_v']) / (baseline['iol_ma']*(1-tol))
        high = baseline['rise_limit_ns'] / (.0008473*baseline['bus_pf']*(1+tol))
        limits.extend([('pullup_ohm','>=',low,'Ω'), ('pullup_ohm','<=',high,'Ω')])
    else:
        return {'changes': changes, 'calculation': calc, 'limits': output_limits(calc, question)}
    checks = check_bounds(calc, limits)
    return {'changes': changes, 'calculation': calc, 'limits': checks}


def recommendation_text(reviews):
    blocks = []
    for r in reviews:
        lines = []
        if 'candidate' not in r:
            continue
        c = r['candidate']
        def values(calc):
            return '，'.join(f"{k} = {v:.8g} {calc['result_units'][k]}" for k,v in calc['result'].items() if type(v) is not bool)
        changed = '，'.join(f'{k} = {v:g} {FIELDS[k][1]}' for k,v in c['changes'].items())
        lines.append(f"原方案：{values(r['calculation'])}。[{r['source_id']}]")
        lines.append(f"候选方案 {changed}：{values(c['calculation'])}。")
        for check in c['limits']:
            # Round closed component intervals inward when displaying whole ohms.
            bound = check['bound']
            if check['field']=='pullup_ohm':
                bound = math.ceil(bound*1000)/1000 if check['relation']=='>=' else math.floor(bound*1000)/1000
            lines.append(f"{check['field']} {check['relation']} {bound:.12g} {check['unit']}（{'通过' if check['passed'] else '不通过'}）。")
        if c['limits']:
            lines.append('该候选通过上述限值核验。' if all(t['passed'] for t in c['limits']) else '该候选超出上述限值，请勿采用。')
        else:
            lines.append('以上为候选值的复算结果，尚未确认它满足设计限值。')
        blocks.append('\n'.join(lines))
    return '\n\n'.join(dict.fromkeys(blocks))
