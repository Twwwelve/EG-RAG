"""Identify parallel specification requests and retain their shared context."""

import re

from ..tools.datasheet_values import AMOUNT, ASSIGNED, amount, condition_assignments, normalize
from ..tools.engineering_retrieval import models

SEPARATOR = re.compile(r'[，,]?\s*(?:以及|和|与|而(?=\s*(?:在|[A-Z]|有|正常|断|无))|\band\b|；|;)\s*')
PARALLEL = re.compile(r'分别|各自|各是|并列|对比|区分|分开|两种工况|两档|\b(?:respectively|compare)\b', re.I)
SPEC_ASK = re.compile(r'上限|下限|最大|最小|典型|标称|测试工况|测试条件|规格|含义|\b(?:min|max|typical)\b', re.I)
CHECK_ACTION = re.compile(r'(?:请)?(?:分别|一并)(?:给出|列出|提供|查阅?|核对|说明)?\s*')
PART_SYMBOL = re.compile(r'(?<![\w])(?:[A-Z][A-Z0-9_]{1,7}|[A-Z][a-z]{2,5})(?![A-Za-z0-9_])', re.ASCII)
MODE = re.compile(r'断电|掉电|无供电|有供电|正常供电|通电|高阻|关断|启用|使能|开启|禁用|\b(?:powered|unpowered|disabled|enabled)\b', re.I)
VOLTAGE_RAIL = {'VIN', 'VCC', 'VDD', 'VS'}


def symbols_in(text):
    text = re.sub(r'https?://\S+', ' ', ASSIGNED.sub(' ', normalize(text)))
    return {match[0].casefold().replace('_', '') for match in PART_SYMBOL.finditer(text)
            if match[0] not in {'TI', 'ADC', 'MCU', 'PDF', 'VCC', 'VIN', 'VS', 'GND', 'TA', 'TJ'}
            and not models(match[0])}


def parallel_branches(clause, *, nested=False):
    """Only split when the sides identify distinct conditions or parameters."""
    text = normalize(clause)
    for separator in SEPARATOR.finditer(text):
        left, right = text[:separator.start()].strip(' ，,'), text[separator.end():].strip(' ，,')
        if not left or not right:
            continue
        lead = AMOUNT.match(right)
        if lead and PARALLEL.search(text):
            prior = next((match for match in ASSIGNED.finditer(left) if match.end() == len(left) and match[3]), None)
            if prior and amount(prior[2], prior[3])[0] == amount(*lead.groups())[0]:
                right = f'{prior[1]} = {right}'
        conditions = condition_assignments(left), condition_assignments(right)
        repeated = {key for key in conditions[0].keys() & conditions[1].keys()
                    if conditions[0][key] != conditions[1][key]}
        names = symbols_in(left), symbols_in(right)
        distinct = names[0] and names[1] and names[0].isdisjoint(names[1])
        different_power = {power_state(left), power_state(right)} == {True, False}
        if not (repeated or different_power or (distinct and (PARALLEL.search(text) or MODE.search(text)))):
            continue
        if not (nested or PARALLEL.search(text) or SPEC_ASK.search(text)):
            continue
        prefix = ''
        if repeated:
            # A leading statement such as TA = 25°C applies to both load branches.
            first = next((m.start() for m in ASSIGNED.finditer(left)
                          if m[1].upper().replace('_', '') in repeated), None)
            if first is not None and (cut := max(left.rfind(mark, 0, first) for mark in '，,:：')) >= 0:
                head, tail = left[:cut].strip(), left[cut+1:].strip()
                if not conditions[0].keys() & conditions[1].keys() & condition_assignments(head).keys():
                    prefix, left = head, tail
        branches = []
        for side in (left, right):
            children, local = parallel_branches(side, nested=True)
            if children:
                branches.extend('，'.join(filter(None, (local, child))) for child in children)
            else:
                branches.append(CHECK_ACTION.sub('', side, count=1).strip())
        return branches, prefix
    return [], ''


def question_groups(question):
    sentences = [text.strip() for text in re.split(r'[。！？?]', question) if text.strip()]
    groups = [(text, *parallel_branches(text)) for text in sentences]
    if not any(branches for _,branches,_ in groups):
        # Separate sentences may supply two distinct operating points too.
        for i,(left,right) in enumerate(zip(sentences,sentences[1:])):
            if not (SPEC_ASK.search(left) and SPEC_ASK.search(right)
                    and condition_assignments(left) and condition_assignments(right)):
                continue
            combined = left + '；' + right
            branches, prefix = parallel_branches(combined)
            if branches:
                groups[i:i+2] = [(combined,branches,prefix)]
                break
    return groups


def shared_conditions(groups):
    return '。'.join(prefix if branches else text for text,branches,prefix in groups)


def power_state(text):
    if re.search(r'无供电|(?<!关)断电|掉电|\bunpowered\b', text, re.I):
        return False
    if re.search(r'有供电|正常供电|通电|\bpowered\b', text, re.I):
        return True
    return None


def scoped_conditions(shared, local, mode_text):
    """An explicit alternative power state overrides a shared rail condition."""
    category = power_state(mode_text)
    if category is not None:
        shared = {key:value for key,value in shared.items()
                  if key not in VOLTAGE_RAIL or not isinstance(value, tuple) or len(value) != 3
                  or (value[1] != 0) == category}
    return shared | local
