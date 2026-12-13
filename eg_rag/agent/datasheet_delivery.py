"""Render selected datasheet rows and compare them with supplied conditions."""

import re

from ..tools.datasheet_values import AMOUNT, amount, condition_assignments, normalize, quantities
from ..tools.engineering_retrieval import models

LABELS = {'min':'最小值', 'typical':'典型值', 'nominal':'标称值', 'max':'最大值'}
DECISION = re.compile(r'能否|是否|还能|可否|能继续|能(?:直接|据此|保证)|可以.{0,10}吗|\b(?:can|does|is)\b', re.I)
REUSE = re.compile(r'沿用|继续用|继续按|套用|同一(?:限值|规格)|reuse', re.I)
COMPARISON = re.compile(r'范围内|超(?:限|过|出)|达标|满足.{0,8}(?:范围|限值)|within|exceed', re.I)
FOLLOWUP = re.compile(r'沿用|上一轮|刚才|接着|换成|改为|这档|该数值|该典型值|该器件')
SUBSTITUTION = re.compile(r'作为|当作|替代|代替|\bas\b', re.I)
# Exact names for distinct electrical parameters. Similar power states such as
# standby and shutdown deliberately have separate names.
PARAMETER_NAMES = {
    'quiescent current': ('静态电流',),
    'shutdown current': ('关断电流', '关闭电流'),
    'standby current': ('待机电流',),
    'sleep current': ('睡眠电流', '休眠电流'),
    'operating current': ('工作电流', '运行电流'),
    'input leakage current': ('输入漏电流',),
    'output leakage current': ('输出漏电流',),
    'input voltage': ('输入电压',),
    'output voltage': ('输出电压',),
    'reference voltage': ('基准电压', '参考电压'),
}


def selected_id(value, sources):
    if isinstance(value, str) and value.isdigit() and len(value) <= 2:
        value = int(value)
    if type(value) is int and 1 <= value <= len(sources):
        value = list(sources)[value - 1]
    if not isinstance(value, str) or value not in sources:
        raise ValueError('没有定位到所选证据')
    return value


def row_conditions(spec):
    return condition_assignments(spec['defaults']) | condition_assignments(spec['conditions'])


def relevant_row(spec, part_text, operating_conditions):
    parts = models(part_text)
    variants = models(spec['parameter'] + ' ' + spec['conditions'])
    if parts and variants and parts.isdisjoint(variants):
        return False
    applicable = row_conditions(spec)
    return all(applicable[key] == operating_conditions[key] for key in applicable.keys() & operating_conditions.keys())


def names_parameter(text, spec, *, described_in=''):
    """Match the requested parameter name, independently of its device."""
    parameter = spec['parameter'].casefold()
    text = text.casefold()
    variants = [' '.join(re.findall(r'[a-z][a-z0-9-]+', parameter))]
    for name, aliases in PARAMETER_NAMES.items():
        if re.search(r'\b' + re.escape(name) + r'\b', parameter):
            variants.extend((name, *aliases))
            # A follow-up can shorten a name after explicitly asking for
            # that parameter elsewhere in the same turn.
            variants.extend(re.sub(r'(?:电流|电压)$', '', alias) for alias in aliases
                            if alias in described_in and alias not in text)
    return any(name and re.search(r'(?<![a-z0-9])' + re.escape(name) + r'(?![a-z0-9])', text) for name in variants)


def requested_columns(text):
    return {kind for kind, label in [('min', '最小|下限|\bmin(?:imum)?\b'), ('typical', '典型|\btypical\b'),
                                      ('nominal', '标称|\bnominal\b'), ('max', '最大|上限|\bmax(?:imum)?\b')]
            if re.search(label, text, re.I)}


def row_text(spec, source, columns):
    section = spec['section']
    title = '绝对最大额定' if 'absolute maximum' in section.lower() else (
        '推荐工作条件' if 'recommended operating' in section.lower() else section)
    limits = spec['limits']
    unit = spec['unit']
    values = '，'.join(f'{LABELS[key]} {limits[key]} {unit}' for key in LABELS if key in columns)
    conditions = [spec['conditions'], spec['defaults'], *spec['footnotes']]
    context = '；'.join(dict.fromkeys(condition for condition in conditions if condition))
    line = f'{title} · {spec["parameter"]}　{values} [{source}]'
    return line + (f'\n手册工况（行内条件优先）　{context}' if context else '')


def reuse_decision(request, current_id, old_id=None):
    """Identify a changed, explicitly stated condition on which a row depends."""
    explicit = condition_assignments(request['question'])
    current = request['source_info'][current_id]
    applicable = row_conditions(current['spec'])
    if old_id:
        old = request['source_info'][old_id]
        if old.get('path') and current.get('path') and old['path'] != current['path']:
            raise ValueError('旧规格属于其它手册')
        previous = row_conditions(old['spec'])
    else:
        previous = condition_assignments(request.get('previous_question', ''))
    keys = explicit.keys() & applicable.keys() & previous.keys()
    if not any(previous[key] != explicit[key] == applicable[key] for key in keys):
        raise ValueError('未核实旧规格与当前已改变的工况')
    citations = f' [{current_id}]' + (f' [{old_id}]' if old_id else '')
    if old_id and old['spec']['parameter'] != current['spec']['parameter']:
        return '不能直接沿用。旧值与当前值对应不同的规格参数及工况，应采用当前参数对应的数值。' + citations
    return '不能直接沿用。题设改变了这条规格的适用工况，请采用当前工况对应的数值。' + citations


def changed_row(request, target=''):
    """Find one row for an explicitly changed condition or named substitution."""
    info = request.get('source_info', {})
    parts = request['question'] if models(request['question']) else request.get('previous_question', '')
    explicit = condition_assignments(request['question'])
    transition = SUBSTITUTION.split(target, maxsplit=1)
    same_parameter, different_parameter = set(), set()
    for old_id in request.get('previous_specs', ()):
        old = info[old_id]
        for current_id, current in info.items():
            spec = current.get('spec')
            if (current_id == old_id or not spec or not current.get('path') or current['path'] != old.get('path')
                    or spec['section'] != old['spec']['section'] or spec['unit'] != old['spec']['unit']
                    or not relevant_row(spec, parts, explicit)):
                continue
            same = spec['parameter'] == old['spec']['parameter']
            if not same and (len(transition) != 2 or not names_parameter(transition[0], old['spec'])
                             or not names_parameter(transition[1], spec, described_in=request['question'])
                             or not explicit.keys() <= row_conditions(spec).keys()):
                continue
            if same and len(transition) == 2 and not names_parameter(transition[1], spec):
                continue
            try:
                reuse_decision(request, current_id, old_id)
            except ValueError:
                continue
            (same_parameter if same else different_parameter).add((current_id, old_id))
    matches = different_parameter or same_parameter
    if len(matches) == 1:
        return next(iter(matches))
    # Two rows can differ only in the range of a limit while agreeing on the
    # requested typical value. Use the common condition row only when this is
    # directly reflected in the rows and every requested value agrees.
    if different_parameter and len({old_id for _, old_id in matches}) == 1:
        columns = requested_columns(request['question'])
        candidates = [(pair, info[pair[0]]['spec']) for pair in matches]
        common = [pair for pair, spec in candidates if columns and columns <= spec['limits'].keys()
                  and all(spec['parameter'] == other['parameter'] and spec['defaults'] == other['defaults']
                          and (other_pair == pair or other['conditions'].startswith(spec['conditions'] + ' '))
                          and all(spec['limits'][key] == other['limits'].get(key) for key in columns)
                          for other_pair, other in candidates)]
        if len(common) == 1:
            return common[0]
    return None


def deliver_table(check, block, request):
    """Validate the selected columns and return them separately from any judgment."""
    sources = request['sources']
    source = selected_id(check['source'], sources)
    spec = request.get('source_info', {}).get(source, {}).get('spec')
    if not spec or source not in (block['ids'] or sources):
        raise ValueError('所选证据缺少结构化规格行')
    question = request['question']
    previous = request.get('previous_question', '')
    part_text = question if models(question) else previous
    explicit = condition_assignments(question)
    if not relevant_row(spec, part_text, explicit):
        raise ValueError('规格行的型号或工况与题设不一致')
    if re.search(r'全温|整个.{0,8}(?:结温|温度)范围|full.{0,25}temperature range', question, re.I):
        fixed = condition_assignments(spec['conditions'])
        if fixed.keys() & {'TA', 'TJ'}:
            raise ValueError('该行限定在单一测试温度，无法用于全温范围')
    limits = spec['limits']
    operation = check.get('operation')
    columns = check.get('columns', list(limits))
    if operation == 'compare':
        columns = [key for key in ('min', 'max') if key in limits]
    elif operation == 'reuse':
        columns = list(reuse_columns(check, request))
    if not isinstance(columns, list) or not columns or any(col not in limits for col in columns):
        raise ValueError('选择的规格列不存在')
    if operation == 'compare':
        if not COMPARISON.search(block['text']):
            raise ValueError('该子问题未要求比较实测值')
        value = check.get('value')
        if not isinstance(value, str) or not any(
            match[0] == normalize(value) for match in AMOUNT.finditer(normalize(question))
        ):
            raise ValueError('比较值须逐字来自当前题设')
        measured = quantities(value)
        unit = spec['unit']
        lower = amount(limits['min'], unit) if 'min' in limits else None
        upper = amount(limits['max'], unit) if 'max' in limits else None
        if len(measured) != 1 or not (lower or upper):
            raise ValueError('比较缺少实测量或限值')
        item, = measured
        if len(item) != 3 or item[2] or any(item[0] != bound[0] or bound[2] for bound in (lower, upper) if bound):
            raise ValueError('实测值与手册限值的量纲或符号不匹配')
        if upper and item[1] > upper[1]:
            decision = f'{value} 高于上限 {limits["max"]} {unit}，超出该规格。'
        elif lower and item[1] < lower[1]:
            decision = f'{value} 低于下限 {limits["min"]} {unit}，超出该规格。'
        elif lower and upper:
            decision = f'{value} 落在 {limits["min"]}–{limits["max"]} {unit} 范围内。'
        elif upper:
            decision = f'{value} 未超过上限 {limits["max"]} {unit}。'
        else:
            decision = f'{value} 未低于下限 {limits["min"]} {unit}。'
        if 'absolute maximum' in spec['section'].lower():
            decision += '绝对最大额定仅用于检查应力边界，无法据此保证正常功能。'
        return f'{decision} [{source}]', columns
    if operation == 'reuse':
        if not REUSE.search(block['text']):
            raise ValueError('该子问题未要求核对旧值')
        old_id = selected_id(check['previous'], sources)
        old = request.get('source_info', {}).get(old_id, {}).get('spec')
        if not old or old_id not in request.get('previous_specs', ()):
            raise ValueError('缺少已重新读取的上轮规格')
        return reuse_decision(request, source, old_id), columns
    if operation is not None:
        raise ValueError('无法识别规格核验操作')
    if DECISION.search(block['text']):
        raise ValueError('该子问题还需要明确的判断')
    return '', columns


def reuse_columns(check, request):
    source = selected_id(check['source'], request['sources'])
    spec = request['source_info'][source]['spec']
    old_id = selected_id(check['previous'], request['sources'])
    old = request['source_info'].get(old_id, {}).get('spec')
    if not old or old['parameter'] == spec['parameter']:
        return set(spec['limits'])
    return requested_columns(request['question']) or set(spec['limits'])
