"""Bind explicit quantities in the user's request to canonical calculator inputs."""

import math
import re
import unicodedata


class InputMismatch(ValueError):
    pass


# dimension, canonical unit, SI scale, unambiguous role labels
FIELDS = {
    'r_ohm': ('Ω', 'Ω', 1, r'电阻|R'),
    'pullup_ohm': ('Ω', 'Ω', 1, r'上拉(?:电阻|阻值)?|pull[- ]?up'),
    'rg_ohm': ('Ω', 'Ω', 1, r'Rg|接地电阻'),
    'rf_ohm': ('Ω', 'Ω', 1, r'Rf|反馈电阻'),
    'r_top_ohm': ('Ω', 'Ω', 1, r'上臂(?:电阻)?|Rtop'),
    'r_bottom_ohm': ('Ω', 'Ω', 1, r'下臂(?:电阻)?|Rbottom'),
    'load_ohm': ('Ω', 'Ω', 1, r'负载(?:电阻)?|Rload'),
    'c_nf': ('F', 'nF', 1e-9, r'电容|C'),
    'bus_pf': ('F', 'pF', 1e-12, r'总线电容|Cb'),
    'vin_v': ('V', 'V', 1, r'输入(?:电压)?|Vin'),
    'vout_v': ('V', 'V', 1, r'输出(?:电压)?|Vout'),
    'vpull_v': ('V', 'V', 1, r'上拉电压|供电(?:电压)?|Vpull|VDD'),
    'vol_max_v': ('V', 'V', 1, r'VOL(?:max)?|低电平上限'),
    'iol_ma': ('A', 'mA', .001, r'IOL|灌电流'),
    'rise_limit_ns': ('s', 'ns', 1e-9, r'trmax|上升时间(?:上限|限值)|时间限制'),
    'tolerance_pct': ('%', '%', 1, r'公差|容差'),
    'l_uh': ('H', 'µH', 1e-6, r'电感(?:值)?|L'),
    'frequency_khz': ('Hz', 'kHz', 1000, r'开关频率|频率|fsw'),
}
PREFIX = {'': 1, 'p': 1e-12, 'n': 1e-9, 'u': 1e-6, 'µ': 1e-6, 'μ': 1e-6,
          'm': .001, 'k': 1000, 'K': 1000, 'M': 1e6, '兆': 1e6, '千': 1000}
QUANTITY = re.compile(
    r'(?<![a-zA-Z\d.])([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*'
    r'([pnuµμmkKM兆千]?)(Ω|Ω|欧姆?|(?i:ohms?|hz|[fvah])|[s%])(?![a-zA-Z0-9])')
DIMENSION = {'ω': 'Ω', '欧': 'Ω', '欧姆': 'Ω', 'ohm': 'Ω', 'ohms': 'Ω', 'hz': 'Hz',
             'f': 'F', 'v': 'V', 'a': 'A', 'h': 'H'}
LINK = r'\s*(?:[=:：]|为|是|取|设为|为例|改为|改成|换成|换为|调整为)?\s*'


def requested_values(question, fields):
    """Return alternatives for each field; ambiguous bindings require clarification."""
    question = unicodedata.normalize('NFKC', question)
    result, cited, excluded = {}, {}, {}
    comparing = bool(re.search(r'比较|对比|分别|各自|compare|versus|\bvs\b', question, re.I))
    quantities = list(QUANTITY.finditer(question))
    starts = {match.start() for match in quantities}
    for field in fields:
        assignment = rf'(?<![A-Za-z])(?:{FIELDS[field][3]})\s*(?:[=:]|为|是|取|设为)\s*(?P<number>[+-]?(?:\d|\.\d))'
        for item in re.finditer(assignment, question, re.I):
            if item.start('number') not in starts:
                raise InputMismatch(f'请明确 {field} 的数值单位，工具使用 {FIELDS[field][1]}。')
    for match in quantities:
        number, prefix, unit = match.groups()
        dimension = DIMENSION.get(unit.lower(), unit)
        left, right = question[:match.start()], question[match.end():]
        # An output constraint cannot supply a missing input of the same dimension.
        if ('vin_v' in fields and 'vout_v' not in fields and dimension == 'V'
                and re.search(r'(?:输出(?:电压)?|Vout)\s*(?:能否|是否|必须|应|需|要)?\s*'
                              r'(?:至少|至多|[不高低小大少超于过得]+|[<>≤≥=]+|上限|下限|为)\s*$', left, re.I)):
            continue
        # A requested replacement supersedes the old value in this phrase.
        if re.match(r'\s*(?:改成|改为|换成|换为|替换为|→)', right):
            continue
        negated = re.search(r'(?:不用|不要用|而非|不是)\s*$', left)
        compatible = [f for f in fields if FIELDS[f][0] == dimension]
        labelled = [f for f in fields if re.search(
            rf'(?<![A-Za-z])(?:{FIELDS[f][3]}){LINK}$', left, re.I)]
        if not labelled:
            labelled = [f for f in compatible if re.match(
                rf'\s*(?:的)?(?:{FIELDS[f][3]})(?![A-Za-z])', right, re.I)]
        if labelled and not set(labelled).intersection(compatible):
            raise InputMismatch(f'{match.group().strip()} 的单位与 {labelled[0]} 不相符，请确认。')
        if not compatible:
            continue  # e.g. bus frequency is context, not an i2c_pullup input.
        roles = [f for f in labelled if f in compatible] or compatible
        if len(roles) != 1:
            raise InputMismatch(f'请说明 {match.group().strip()} 对应的参数（{"、".join(roles)}）。')
        field = roles[0]
        reference = re.search(r'(?:手册|资料|原先|原值)(?:中|的|给出|推荐|建议|典型值|为|是|\s)*$', left)
        target = result
        if negated:
            target = excluded
        elif reference and not comparing:
            target = cited
        numbers = [number]
        shared = re.search(r'(?<![\w.])(\d+(?:\.\d+)?)\s*(?:和|与|或|、|vs\.?)\s*$', left, re.ASCII | re.I)
        if shared:
            numbers.append(shared[1])
        target.setdefault(field, set()).update(float(n) * PREFIX[prefix] / FIELDS[field][2] for n in numbers)
    for field, values in cited.items():
        result.setdefault(field, values)
    for field, values in excluded.items():
        if field not in result or result[field] & values:
            raise InputMismatch(f'请明确 {field} 要采用的数值和单位。')
    alternatives = [f for f, values in result.items() if len(values) > 1]
    if alternatives and (len(alternatives) > 1 or not comparing):
        raise InputMismatch('请分开标明每个算例的目标值（' + '、'.join(alternatives) + '）。')
    return result


def matches(actual, value):
    return type(actual) in (int, float) and math.isclose(actual, value, rel_tol=1e-12)


def check_call(question, calculation, memory=None):
    inputs = calculation['inputs']
    targets = requested_values(question, inputs)
    # Only reuse conditions when the user explicitly continues an identified design.
    if memory and memory.get('explicit') and not memory.get('ambiguous') and calculation['method'] == 'i2c_pullup':
        for entry in memory.get('active', []):
            field = {'bus_capacitance_pf': 'bus_pf', 'pullup_ohms': 'pullup_ohm'}.get(entry['field'])
            if field and field not in targets:
                targets[field] = {entry['value']}
    for field, values in targets.items():
        if not any(matches(inputs[field], value) for value in values):
            expected = ' 或 '.join(f'{value:g}' for value in sorted(values))
            unit = FIELDS[field][1]
            raise InputMismatch(f'{field} 实际使用 {inputs[field]:g} {unit}，本轮要求 {expected} {unit}。')
