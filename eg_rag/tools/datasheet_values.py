"""Normalize quantities from claims, table cells and cited conditions."""

import re
import unicodedata
from decimal import Decimal

from .calculation_inputs import PREFIX

NUMBER = r'[±+\-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+\-]?\d{1,3})?'
UNIT = r'(?:°\s*[CF]|%|dB|SPS|[fpnuµμmkKMGT]?(?:Hz|ohms?|Ω|Ω|V|A|F|H|s|W))'
BOUNDARY = r'(?![a-zA-Z0-9]|[/·][a-zA-Z])'
AMOUNT = re.compile(rf'(?<![a-zA-Z\d.])({NUMBER})\s*({UNIT}){BOUNDARY}')
INTERVAL = re.compile(
    rf'(?<![a-zA-Z\d.])({NUMBER})\s*({UNIT})?\s*(?:到|至|\bto\b|~|-)\s*'
    rf'({NUMBER})\s*({UNIT}){BOUNDARY}'
)
INEQUALITY = re.compile(
    rf'(?<![a-zA-Z\d.])({NUMBER})\s*({UNIT})?\s*(?:≤|<=)\s*[A-Za-z_+][\w+ ]{{0,19}}\s*(?:≤|<=)\s*'
    rf'({NUMBER})\s*({UNIT}){BOUNDARY}'
)
SCALES = {**PREFIX, 'f': 1e-15, 'G': 1e9, 'T': 1e12}
BASE_UNITS = re.compile(r'Hz|ohms?|Ω|V|A|F|H|s|W')
LIMIT_LABELS = {'最小': 'min', '下限': 'min', 'min': 'min', 'minimum': 'min',
                '最大': 'max', '上限': 'max', 'max': 'max', 'maximum': 'max',
                '典型': 'typical', 'typ': 'typical', 'typical': 'typical', '标称': 'nominal', 'nom': 'nominal'}
LABELED_LIMIT = re.compile(
    rf'(?<![A-Za-z])((?i:{"|".join(LIMIT_LABELS)}))\s*(?:值\s*)?(?:为|是|=|:)?\s*'
    rf'({NUMBER})\s*({UNIT}){BOUNDARY}'
)
CONDITION_KEY = r'V_?(?:IN|CC|DD|OUT|ON|CM|EN|S|O|I)|V\+|T_?[AJ]|I_?(?:OUT|LOAD|OH|OL|O)|C_?L|R_?[LP]|PGA|EN|环境温度|结温'
ASSIGNED = re.compile(
    rf'(?<![A-Za-z0-9_])(?i:({CONDITION_KEY}))'
    rf'(?:\s*(?:范围|range))?\s*(?:=|:|为|在|换成|改为|设为|扩到|拉(?=高|低))\s*'
    rf'(?:({NUMBER})\s*(?:({UNIT}){BOUNDARY})?(?:\s*(?:to\b|至|到|~|-)\s*({NUMBER})\s*({UNIT}){BOUNDARY})?'
    rf'|((?i:High|Low)(?![a-z])|高|低|/\d+|÷\s*\d+))'
)
DETACHED = re.compile(r'(?<!\d\s)\b(?:CC|DD|IN|OUT|ON|EN|OH|OL|CM|S|A|J|I|O)(?:\s+(?:CC|DD|IN|OUT|ON|EN|OH|OL|CM|S|A|J|I|O))*'
                      r'(?=\s*(?:[,;)]|$))')
BARE_SYMBOL = re.compile(r'(?<![A-Za-z0-9])([VIT])(?=\s*(?:=|\bor\s+[VI]\s*=))')
SUBSCRIPTS = {'V':{'CC','DD','IN','OUT','ON','EN','OH','OL','CM','S','I','O'},
              'I':{'OUT','OH','OL','O'}, 'T':{'A','J'}}


def normalize(text):
    # Keep an en dash distinct from a minus when it stands between two values.
    text = unicodedata.normalize('NFKC', text)
    text = re.sub(r'(?<=\d)[–—](?=\s*[+\-]?\d)', '~', text)
    text = text.translate(str.maketrans({'−': '-', '–': '-', '—': '-', '⁻': '-'}))
    return re.sub(r'([+±-])\s+(?=\d)', r'\1', text)


def amount(number, unit):
    """Return a signed Decimal in base units, preserving explicit ±."""
    if not re.fullmatch(NUMBER, number):
        raise ValueError('无法识别手册数值。')
    base = BASE_UNITS.search(unit)
    if base:
        scale = Decimal(str(SCALES[unit[:base.start()]]))
        dimension = 'Ω' if base[0].startswith('ohm') else base[0]
    else:
        scale, dimension = Decimal(1), unit.replace(' ', '')
    return dimension, Decimal(number.lstrip('±')) * scale, number.startswith('±')


def quantities(text):
    """Return scalar/range tokens and keep the order of each range's endpoints."""
    text = normalize(text)
    result, covered = set(), set()
    for match in [*INTERVAL.finditer(text), *INEQUALITY.finditer(text)]:
        start, start_unit, end, end_unit = match.groups()
        first, last = amount(start, start_unit or end_unit), amount(end, end_unit)
        result.add((first, last))
        covered.update(range(*match.span()))
    for match in AMOUNT.finditer(text):
        if match.start() not in covered:
            result.add(amount(*match.groups()))
    return result


def condition_assignments(text):
    """Read explicitly named operating points and closed intervals."""
    values = {}
    text = restore_condition_symbols(normalize(text))
    text = re.sub(r'(环境温度|结温|(?<![A-Za-z0-9_])T[AJ])\s*(?:范围\s*)?(?:覆盖|扩展到|扩展至|从)?\s*(?=[+\-\d])',
                  r'\1 = ', text)
    # PDF text extraction can place the subscript after a numeric cell.
    text = re.sub(rf'\b([VTI])\s*(=\s*{NUMBER}\s*{UNIT})\s+(CC|DD|IN|ON|EN|OUT|OH|OL|A|J)\b', r'\1\3 \2', text)
    # Equal supply pins are common in enable tests.
    text = re.sub(rf'\b(V_?EN)\s*=\s*(V_?IN)\s*=\s*({NUMBER}\s*{UNIT}){BOUNDARY}',
                  r'\1 = \3, \2 = \3', text, flags=re.I)
    for match in ASSIGNED.finditer(text):
        key, number, unit, end, end_unit, state = match.groups()
        suffix = {'环境温度':'TA','结温':'TJ'}.get(key, key.upper().replace('_', ''))
        if number:
            if not (unit or end_unit):
                continue
            value = amount(number, unit or end_unit)
            if end:
                last = amount(end, end_unit)
                if value[0] != last[0] or value[2] or last[2] or value[1] > last[1]:
                    continue
                value = (value, last)
            elif re.match(r'\s*(?:to\b|至|到|~|-(?=\s*\d))', text[match.end():]):
                continue
        else:
            value = {'高':'high','低':'low'}.get(state, state.casefold().replace('÷', '/').replace(' ', ''))
        values[suffix] = value
    return values


def restore_condition_symbols(text):
    """Restore electrical subscripts extracted after one or more PDF cells."""
    previous = 0
    replacements = []
    for suffix in DETACHED.finditer(text):
        # A recognized subscript has a numeric assignment immediately ahead.
        window = text[previous:suffix.start()]
        if not re.search(rf'{NUMBER}\s*{UNIT}\s*$', window):
            continue
        symbols = list(BARE_SYMBOL.finditer(window))
        labels = suffix[0].split()
        if len(symbols) != len(labels) or any(label not in SUBSCRIPTS[symbol[0]] for symbol,label in zip(symbols,labels)):
            continue
        replacements.extend((previous+symbol.start(),previous+symbol.end(),symbol[0]+label)
                            for symbol,label in zip(symbols,labels))
        replacements.append((suffix.start(),suffix.end(),''))
        previous = suffix.end()
    for start,end,word in reversed(replacements):
        text = text[:start] + word + text[end:]
    return re.sub(r'\s+([,;])', r'\1', text).strip()


def condition_covers(spec, required):
    """Whether one stated test condition covers the requested operating condition."""
    if spec == required:
        return True
    if not isinstance(spec, tuple) or len(spec) != 2 or not isinstance(required, tuple):
        return False
    low, high = spec
    start, end = required if len(required) == 2 else (required, required)
    return low[0] == start[0] == end[0] and not (start[2] or end[2]) and low[1] <= start[1] <= end[1] <= high[1]


def parameter_symbols(spec):
    parameter = spec['parameter'].split('(')[0]
    symbols = re.findall(r'(?<![a-zA-Z])[A-Z][A-Z0-9_]+\b', parameter)
    if compact := re.match(r'^[A-Z](?:off|on|pk|rms|pp)\b', parameter):
        symbols.append(compact[0])
    primary = parameter.split(',')[0].strip()
    letter = re.fullmatch(r'([A-Z])\s+.+\s+([A-Z]{1,3})', primary) or re.match(
        r'^([A-Z])\s+([A-Z]{1,3}|off)(?=[\s,;]|$)', primary)
    if letter:
        symbols.append(''.join(letter.groups()))
    return [symbol.replace('_', '') for symbol in symbols if symbol not in {'DC', 'AC', 'GND'}]

def tagged_limits(text):
    return [(LIMIT_LABELS[label.casefold()], amount(value, unit))
            for label, value, unit in LABELED_LIMIT.findall(normalize(text))]


def supported_quantities(text, source, conditions='', user_text=''):
    values = quantities(text)
    evidence = quantities(source) | quantities(conditions)
    # Plain tables may split a range into MIN and MAX cells. Two unrelated
    # magnitudes cannot establish its direction or its endpoints.
    evidence |= {
        (amount(first, unit), amount(second, unit))
        for first, second, unit in re.findall(
            rf'(?<![\w.])({NUMBER})[ \t]{{2,}}({NUMBER})[ \t]+({UNIT}){BOUNDARY}', normalize(source)
        )
    }
    for value in list(evidence):
        if len(value) == 2:
            evidence.update(value)
    if user_text and re.search(r'实测|实板|本板|题设|用户给|你(?:的|给)|超过|落在|低于|\bboard\b', text, re.I):
        evidence.update(quantities(user_text))
    tags = tagged_limits(source)
    labels = {label for label, _ in tags}
    return values <= evidence and all(label not in labels or (label, value) in tags
                                      for label, value in tagged_limits(text))
