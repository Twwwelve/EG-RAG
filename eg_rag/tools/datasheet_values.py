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
ASSIGNED = re.compile(rf'(?<![A-Za-z0-9_])(?i:(VIN|VCC|VDD|V\+|VOUT|TA|TJ|IOUT|ILOAD|CL|RL|RP|PGA|EN))'
                      rf'\s*(?:=|:|为|换成|改为|设为|拉(?=高|低))\s*'
                      rf'(?:({NUMBER})\s*({UNIT}){BOUNDARY}|((?i:High|Low)|高|低|/\d+|÷\s*\d+))')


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
    """Read explicit equalities. Ranges and unspecified values are handled as source text."""
    values = {}
    text = normalize(text)
    # PDF text extraction can place the subscript after a numeric cell.
    text = re.sub(rf'\b([VTI])\s*(=\s*{NUMBER}\s*{UNIT})\s+(CC|DD|IN|OUT|A|J)\b', r'\1\3 \2', text)
    for match in ASSIGNED.finditer(text):
        key, number, unit, state = match.groups()
        suffix = key.upper()
        if number:
            # In an interval, the first endpoint is not a fixed condition.
            if re.match(r'\s*(?:to\b|至|到|~|-(?=\s*\d))', text[match.end():]):
                continue
            value = amount(number, unit)
        else:
            value = {'高':'high','低':'low'}.get(state, state.casefold().replace('÷', '/').replace(' ', ''))
        values[suffix] = value
    return values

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
