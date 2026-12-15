"""Render selected datasheet rows and compare them with supplied conditions."""

import re

from ..tools.datasheet_values import AMOUNT, ASSIGNED, amount, condition_assignments, condition_covers, normalize, parameter_symbols, quantities
from ..tools.engineering_retrieval import models
from .operating_questions import VOLTAGE_RAIL, power_state, question_groups, scoped_conditions, shared_conditions, symbols_in

LABELS = {'min':'最小值', 'typical':'典型值', 'nominal':'标称值', 'max':'最大值'}
DECISION = re.compile(r'能否|能不能|是否|还能|可否|能继续|能(?:直接|据此|保证)|'
                      r'(?:能|可以).{0,14}吗|(?<!使)能[^，。；！？]{0,24}(?:保证|覆盖)[^，。；！？]{0,12}吗|'
                      r'(?:能|可以|可)沿用[^，。；！？]{0,50}吗|\b(?:can|does)\b', re.I)
REUSE = re.compile(r'沿用|继续用|继续按|套用|同一(?:限值|规格)|reuse', re.I)
COMPARISON = re.compile(r'范围内|超(?:限|过|出)|低于|高于|达标|满足.{0,8}(?:范围|限值)|within|exceed', re.I)
FOLLOWUP = re.compile(r'沿用|上(?:一|次)轮?|刚才|接着|换成|改为|扩到|这档|该数值|该典型值|该器件|不变|同一(?:款|个)')
SUBSTITUTION = re.compile(r'作为|当作|替代|代替|\bas\b', re.I)
FULL_TEMPERATURE = re.compile(r'全温|整个.{0,8}(?:结温|温度)范围|full.{0,25}temperature range', re.I)
TEMPERATURE = {'TA', 'TJ'}
TYPICAL_ONLY = re.compile(r'(?:all\s+)?typical values (?:are|apply)[^;。]*', re.I)
RATING_SECTION = ((re.compile(r'绝对最大|absolute maximum', re.I), 'absolute maximum'),
                  (re.compile(r'推荐(?:工作|供电|范围)|recommended operating', re.I), 'recommended operating'))
REQUIREMENT = re.compile(r'(?:至少|不低于|不得低于|≥|至多|不超过|不得高于|≤)\s*$')
GUARANTEE = re.compile(r'保证|达标|满足.{0,8}(?:要求|门限|预算)|guarantee', re.I)
# Exact names for distinct electrical parameters. Similar power states such as
# standby and shutdown deliberately have separate names.
PARAMETER_NAMES = {
    'quiescent current': ('静态电流',),
    'ground current': ('地电流', '静态地电流'),
    'shutdown current': ('关断电流', '关闭电流'),
    'standby current': ('待机电流',),
    'sleep current': ('睡眠电流', '休眠电流'),
    'operating current': ('工作电流', '运行电流'),
    'input leakage current': ('输入漏电流',),
    'output leakage current': ('输出漏电流',),
    'input voltage': ('输入电压',),
    'output voltage': ('输出电压',),
    'reference voltage': ('基准电压', '参考电压'),
    'input offset voltage': ('输入失调电压', '输入偏移电压'),
    'common-mode input voltage': ('输入共模电压', '共模输入电压', '输入共模范围', '共模输入范围'),
    'common-mode input range': ('输入共模范围', '共模输入范围'),
    'common-mode voltage range': ('输入共模范围', '共模输入范围'),
    'output capacitor': ('输出电容',),
    'input capacitor': ('输入电容',),
    'high level output voltage': ('高电平输出电压', '输出高电平'),
    'low level output voltage': ('低电平输出电压', '输出低电平'),
    'voltage output swing': ('输出距电源轨', '输出摆幅', '输出余量'),
}
SYMBOL_ALIASES = {
    'ioff': ('断电漏电', '掉电漏电', '断电时的漏电', '掉电时的漏电'),
    'ioz': ('高阻漏电', '高阻态漏电', '高阻态输出漏电', '高阻态的漏电'),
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
    defaults = TYPICAL_ONLY.sub('', spec['defaults'])
    return condition_assignments(defaults) | condition_assignments(spec['conditions'])


def request_parts(request):
    if scope := request.get('operating_scope'):
        if parts := models(scope['branch']):
            return parts
    parts = models(request['question'])
    if not parts and FOLLOWUP.search(request['question']):
        history = [*request.get('user_conditions', ()), request.get('previous_question', '')]
        return next((parts for text in reversed(history) if (parts := models(text))), set())
    return parts


def question_conditions(request, target=''):
    question = request['question']
    prior = request.get('previous_question', '')
    inherited = {}
    if prior and FOLLOWUP.search(question) and not (models(question) and models(prior) and models(question).isdisjoint(models(prior))):
        for text in [*request.get('user_conditions', ()), prior]:
            # A previous turn can contain multiple operating points. Only
            # truly shared qualifiers can carry into a later question.
            inherited.update(condition_assignments(shared_conditions(question_groups(text))))
    if scope := request.get('operating_scope'):
        shared = inherited | condition_assignments(scope['shared'])
        return scoped_conditions(shared, condition_assignments(scope['branch']), scope['branch'])
    explicit = condition_assignments(question)
    local = condition_assignments(target)
    if FULL_TEMPERATURE.search(target):
        inherited = {key:value for key,value in inherited.items() if key not in TEMPERATURE}
        explicit = {key:value for key,value in explicit.items() if key not in TEMPERATURE or len(value) == 2}
    return inherited | explicit | local


def relevant_row(spec, part_text, operating_conditions):
    parts = models(part_text)
    variants = models(spec['parameter'] + ' ' + spec['conditions'])
    if parts and variants and parts.isdisjoint(variants):
        return False
    applicable = row_conditions(spec)
    return all(condition_covers(applicable[key], operating_conditions[key])
               for key in applicable.keys() & operating_conditions.keys())


def names_parameter(text, spec, *, described_in=''):
    """Match the requested parameter name, independently of its device."""
    parameter = spec['parameter'].casefold()
    text = ASSIGNED.sub(' ', normalize(text)).casefold()
    variants = [' '.join(re.findall(r'[a-z][a-z0-9-]+', parameter))]
    symbols = parameter_symbols(spec)
    if any(re.search(r'(?<![a-z0-9])' + re.escape(symbol.casefold()) + r'(?![a-z0-9])', text.replace('_', ''))
           for symbol in symbols):
        return True
    variants.extend(alias for symbol in symbols for alias in SYMBOL_ALIASES.get(symbol.casefold(), ()))
    for name, aliases in PARAMETER_NAMES.items():
        if re.search(r'\b' + re.escape(name) + r'\b', parameter):
            variants.extend((name, *aliases))
            # A follow-up can shorten a name after explicitly asking for
            # that parameter elsewhere in the same turn.
            variants.extend(re.sub(r'(?:电流|电压)$', '', alias) for alias in aliases
                            if alias in described_in and alias not in text)
    return any(name and re.search(r'(?<![a-z0-9])' + re.escape(name) + r'(?![a-z0-9])', text) for name in variants)


def parameter_query(text):
    return ' '.join(name for name, aliases in (PARAMETER_NAMES | SYMBOL_ALIASES).items()
                    if any(alias in text for alias in aliases))


def requested_columns(text):
    return {kind for kind, label in [('min', r'最小|下限|\bmin(?:imum)?\b'), ('typical', r'典型|\btypical\b'),
                                      ('nominal', r'标称|\bnominal\b'), ('max', r'最大|上限|\bmax(?:imum)?\b')]
            if re.search(label, text, re.I)}


def applicable_table(spec, request, target):
    question = request['question']
    part_text = ' '.join(sorted(request_parts(request)))
    required = question_conditions(request, target)
    if not relevant_row(spec, part_text, required):
        return False
    applicable = row_conditions(spec)
    if FULL_TEMPERATURE.search(target):
        if not any(len(applicable[key]) == 2 for key in TEMPERATURE & applicable.keys()):
            return False
    # In a default-condition lookup, an alternate row that explicitly changes
    # one of the table's default variables cannot supply the default value.
    if re.search(r'表头默认|默认工况|default conditions', question, re.I):
        for key in ('VCM', 'VS', 'VCC', 'RL', 'CL', 'VOUT'):
            if (key not in required and re.search(rf'\b{key}\s*=', spec['defaults'], re.I)
                    and re.search(rf'\b{key}\s*=', spec['conditions'], re.I)):
                return False
    return all(not pattern.search(target) or section in spec['section'].casefold()
               for pattern, section in RATING_SECTION)


def available_columns(spec, request, target):
    columns = set(spec['limits'])
    if 'typical' in columns:
        notes = TYPICAL_ONLY.findall(spec['defaults'] + '; '.join(['', *spec['footnotes']]))
        required = question_conditions(request, target)
        typical = condition_assignments('; '.join(notes))
        if any(not condition_covers(typical[key], required[key]) for key in typical.keys() & required.keys()):
            columns.remove('typical')
        if FULL_TEMPERATURE.search(target) and any(key in typical and len(typical[key]) == 3 for key in TEMPERATURE):
            columns.discard('typical')
    return columns


def scoped_request(request, block):
    if block.get('part'):
        ids = block['ids']
        request = {**request, 'sources':{key:request['sources'][key] for key in ids},
                   'source_info':{key:request['source_info'][key] for key in ids},
                   'previous_specs':[key for key in request.get('previous_specs', ()) if key in ids]}
    return {**request, 'operating_scope':block['scope']} if block.get('scope') else request


def matches_scope(spec, request, target):
    if not (scope := request.get('operating_scope')):
        return True
    # Inherit the parameter only in an elliptical arm. A missing named row
    # cannot turn the other arm's parameter into a substitute.
    explicit = bool(symbols_in(target) or parameter_query(target))
    if not names_parameter(target if explicit else scope['focus'], spec):
        return False
    local = condition_assignments(scope['branch'])
    observed = row_conditions(spec)
    state = power_state(scope['branch'])
    rails = [value for key, value in observed.items() if key in VOLTAGE_RAIL and isinstance(value, tuple)
             and len(value) == 3]
    if state is not None and len(rails) == 1 and (rails[0][1] != 0) != state:
        return False
    return all(key in observed and condition_covers(observed[key], value) for key,value in local.items())


def broader_matching_row(selected, info, columns):
    """Use an encompassing region only when all evidenced limits agree."""
    if len(selected) < 2:
        return None
    items = [info[key] for key in selected]
    baseline = items[0]
    first = baseline['spec']
    if 'group' not in first:
        return None
    if any(not same_manual(baseline, item) or
           any(first.get(field) != item['spec'].get(field)
               for field in ('page','table','row','section','parameter','unit','defaults','footnotes')) or
           any(first['limits'][col] != item['spec']['limits'][col] for col in columns)
           for item in items[1:]):
        return None
    contexts = [row_conditions(item['spec']) for item in items]
    dominant = [key for key,context in zip(selected, contexts)
                if all(context.keys() == other.keys()
                       and all(condition_covers(context[axis], other[axis]) for axis in context)
                       for other in contexts)]
    return dominant[0] if len(dominant) == 1 else None


def choose_table(request, block, columns):
    """Find one supported row for the requested parameter, columns and scope."""
    request = scoped_request(request, block)
    question = request['question']
    target = block['text']
    info = request.get('source_info', {})
    eligible = [(key, info[key]) for key in block['ids'] or request['sources']
                if info.get(key, {}).get('spec')]
    names = {item['spec']['parameter'] for _, item in eligible if names_parameter(question, item['spec'])}
    scope = request.get('operating_scope')
    local_names = {item['spec']['parameter'] for _, item in eligible if names_parameter(target, item['spec'])}
    if scope and not local_names:
        local_names = {item['spec']['parameter'] for _,item in eligible if names_parameter(scope['focus'], item['spec'])}
    previous = request.get('previous_question', '')
    if not names and previous and FOLLOWUP.search(question):
        names = {item['spec']['parameter'] for _, item in eligible if names_parameter(previous, item['spec'])}
    required = question_conditions(request, target)
    parts = request_parts(request)
    matches = {}
    for key, item in eligible:
        spec = item['spec']
        if spec['parameter'] not in (local_names or names) or not columns <= available_columns(spec, request, target):
            continue
        provenance = models(' '.join(str(item.get(field) or '') for field in ('title', 'path', 'source_url')))
        if not parts or not parts & provenance or not applicable_table(spec, request, target) or not matches_scope(spec,request,target):
            continue
        conditions = row_conditions(spec)
        if not all(key in conditions for key in required.keys() & TEMPERATURE
                   if conditions.keys() & TEMPERATURE):
            continue
        if FULL_TEMPERATURE.search(target) and not any(key in required for key in TEMPERATURE):
            # A sampled interval is sufficient for “full temperature” only
            # when the table declares the operating interval.
            defaults = condition_assignments(TYPICAL_ONLY.sub('', spec['defaults']))
            ranges = {key:defaults[key] for key in TEMPERATURE & defaults.keys() if len(defaults[key]) == 2}
            for _, other in eligible:
                temp = other['spec']
                axes = TEMPERATURE & set(parameter_symbols(temp))
                if (same_manual(item, other) and len(axes) == 1 and temp['unit'] == '°C'
                        and 'recommended operating' in temp['section'].casefold()
                        and {'min','max'} <= temp['limits'].keys()):
                    axis, = axes
                    ranges[axis] = tuple(amount(temp['limits'][bound], temp['unit']) for bound in ('min','max'))
            if not any(conditions.get(key) == value for key, value in ranges.items()):
                continue
        exact = sum(conditions.get(key) == value for key, value in required.items())
        covered = sum(key in conditions for key in required)
        signature = (item.get('document_hash') or item.get('path'), spec['section'], spec['parameter'], spec['unit'],
                     spec['conditions'], spec['defaults'], tuple(spec['footnotes']),
                     tuple(sorted((col, spec['limits'][col]) for col in columns)))
        matches.setdefault(signature, (key, (exact, covered)))
    if not matches:
        return None
    best = max(rank for _, rank in matches.values())
    selected = [key for key, rank in matches.values() if rank == best]
    if len(selected) == 1:
        return selected[0]
    return broader_matching_row(selected, info, columns) if scope else None


def table_receipt(request, block):
    target = block['text']
    columns = requested_columns(target)
    if not DECISION.search(target):
        if not columns:
            if not block.get('scope') or not re.search(r'测试条件|测试工况|含义', target):
                return None
            # The numeric columns provide the concrete specification behind
            # a request to describe and distinguish the test conditions.
            columns = {'max'}
        source = choose_table(request, block, columns)
        if source:
            return {'block':block['block'], 'verdict':'table','source':source,'columns':sorted(columns)}
    elif COMPARISON.search(target) and re.search(r'实测|测得|测量|本板|measured', request['question'], re.I):
        matches = list(AMOUNT.finditer(normalize(target)))
        if len(matches) == 1:
            columns = {'min'} if '低于' in target else {'max'} if re.search(r'上限|高于', target) else {'min','max'}
            source = choose_table(request, block, columns)
            if source:
                return {'block':block['block'], 'verdict':'table','source':source,
                        'operation':'compare','value':matches[0][0]}
    if DECISION.search(target) and GUARANTEE.search(target) and (criterion := required_limit(request)):
        column, _ = criterion
        source = choose_table(request, block, {column})
        if source:
            return {'block':block['block'],'verdict':'table','source':source,'operation':'requirement'}
    return None


def parameter_description(spec):
    return next((SYMBOL_ALIASES[symbol][0] for raw in parameter_symbols(spec)
                 if (symbol := raw.casefold()) in SYMBOL_ALIASES), '')


def required_limit(request):
    question = normalize(request['question'])
    if not re.search(r'要求|门限|预算|限额|requirement', question, re.I) and not FOLLOWUP.search(question):
        return None
    texts = [question]
    if FOLLOWUP.search(question):
        texts.extend(normalize(text) for text in reversed([*request.get('user_conditions', ()), request.get('previous_question','')]))
    for text in texts:
        if not re.search(r'要求|门限|预算|限额|requirement', text, re.I):
            continue
        limits = set()
        for value in AMOUNT.finditer(text):
            prefix = REQUIREMENT.search(text[max(0, value.start()-10):value.start()])
            if prefix:
                column = 'min' if prefix[0].strip() in {'至少','不低于','不得低于','≥'} else 'max'
                limits.add((column, value[0]))
        if limits:
            return next(iter(limits)) if len(limits) == 1 else None
    return None


def prior_temperature_limit(request, target):
    """An old bound alone cannot establish a guarantee over an added temperature range."""
    if not DECISION.search(target) or not (REUSE.search(target) or GUARANTEE.search(target)):
        return None
    required = {key:value for key,value in condition_assignments(request['question']).items()
                if key in TEMPERATURE and len(value) == 2}
    kinds = requested_columns(target) & {'min', 'max'}
    if len(required) != 1 or len(kinds) != 1:
        return None
    axis, = required
    column, = kinds
    quoted = quantities(target)
    matches = []
    for key in request.get('previous_specs', ()):
        spec = request['source_info'][key]['spec']
        bound = spec['limits'].get(column)
        tested = row_conditions(spec).get(axis)
        if not bound or tested is None or condition_covers(tested, required[axis]):
            continue
        if not (names_parameter(target, spec) or amount(bound, spec['unit']) in quoted):
            continue
        scoped_target = f'{spec["parameter"]} {target}'
        if choose_table(request, {'text':scoped_target,'ids':list(request['sources'])}, {column}):
            return None
        matches.append((key, column))
    return matches[0] if len(matches) == 1 else None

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
        if old.get('path') and current.get('path') and not same_manual(old, current):
            raise ValueError('旧规格属于其它手册')
        previous = row_conditions(old['spec'])
    else:
        previous = condition_assignments(request.get('previous_question', ''))
    keys = explicit.keys() & applicable.keys() & previous.keys()
    if not any(previous[key] != explicit[key] and condition_covers(applicable[key], explicit[key]) for key in keys):
        raise ValueError('未核实旧规格与当前已改变的工况')
    citations = f' [{current_id}]' + (f' [{old_id}]' if old_id else '')
    if old_id and old['spec']['parameter'] != current['spec']['parameter']:
        return '不能直接沿用。旧值与当前值对应不同的规格参数及工况，应采用当前参数对应的数值。' + citations
    if old_id:
        columns = requested_columns(request['question']) or old['spec']['limits'].keys()
        old_limits, current_limits = old['spec']['limits'], current['spec']['limits']
        if columns <= old_limits.keys() & current_limits.keys() and all(old_limits[k] == current_limits[k] for k in columns):
            return '可以沿用这一数值。手册给出的当前工况规格与旧值相同。' + citations
    return '不能直接沿用。题设改变了这条规格的适用工况，请采用当前工况对应的数值。' + citations


def same_manual(left, right):
    return bool(left.get('path') and left['path'] == right.get('path')
                or left.get('document_hash') and left['document_hash'] == right.get('document_hash'))


def operating_point_support(request, source):
    """Cite the recommended limits that establish supplied operating conditions."""
    info = request['source_info']
    item = info[source]
    if 'recommended operating' not in item['spec']['section'].casefold():
        return ''
    parts = ' '.join(sorted(request_parts(request)))
    required = question_conditions(request)
    matches = {}
    for key, other in info.items():
        spec = other.get('spec')
        if (key == source or not spec or not same_manual(item, other) or spec['section'] != item['spec']['section']
                or not {'min','max'} <= spec['limits'].keys() or not relevant_row(spec, parts, required)):
            continue
        for axis in set(parameter_symbols(spec)) & required.keys():
            value = required[axis]
            if not isinstance(value, tuple) or len(value) != 3 or value[2]:
                continue
            # State only limits backed by the same manual and matching the supplied operating point.
            bounds = tuple(amount(spec['limits'][bound], spec['unit']) for bound in ('min','max'))
            if not any(bound[2] for bound in bounds) and condition_covers(bounds, value):
                matches.setdefault(axis, []).append((key, value[1], value[0], spec['limits']))
    checks = [f'{axis} = {value:f} {unit} 位于推荐的 {limits["min"]} 至 {limits["max"]} {unit} 内 [{key}]'
              for axis, rows in sorted(matches.items()) if len(rows) == 1 for key,value,unit,limits in rows]
    return '供给工况核对　' + '；'.join(checks) if checks else ''


def changed_row(request, target=''):
    """Find one row for an explicitly changed condition or named substitution."""
    info = request.get('source_info', {})
    parts = request['question'] if models(request['question']) else request.get('previous_question', '')
    explicit = condition_assignments(request['question'])
    required = question_conditions(request, target)
    transition = SUBSTITUTION.split(target, maxsplit=1)
    same_parameter, different_parameter = set(), set()
    for old_id in request.get('previous_specs', ()):
        old = info[old_id]
        for current_id, current in info.items():
            spec = current.get('spec')
            if (current_id == old_id or not spec or not same_manual(old, current)
                    or spec['section'] != old['spec']['section'] or spec['unit'] != old['spec']['unit']
                    or not relevant_row(spec, parts, required)):
                continue
            same = spec['parameter'] == old['spec']['parameter']
            if not same and (len(transition) != 2 or not names_parameter(transition[0], old['spec'])
                             or not names_parameter(transition[1], spec, described_in=request['question'])
                             or not explicit.keys() <= row_conditions(spec).keys()):
                continue
            if same and len(transition) == 2 and not names_parameter(transition[1], spec):
                continue
            if same and any(names_parameter(target, item['spec']) for item in info.values() if item.get('spec')) and not names_parameter(target, spec):
                continue
            try:
                reuse_decision(request, current_id, old_id)
            except ValueError:
                continue
            (same_parameter if same else different_parameter).add((current_id, old_id))
    matches = different_parameter or same_parameter
    exact = {pair for pair in matches if all(row_conditions(info[pair[0]]['spec']).get(key) == value
                                             for key, value in required.items() if key in TEMPERATURE)}
    if not different_parameter:
        matches = exact or matches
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
    if block.get('part'):
        check = dict(check)
        for field in ('source', 'previous'):
            if field in check:
                check[field] = selected_id(check[field], request['sources'])
    request = scoped_request(request, block)
    sources = request['sources']
    source = selected_id(check['source'], sources)
    spec = request.get('source_info', {}).get(source, {}).get('spec')
    if not spec or source not in (block['ids'] or sources):
        raise ValueError('所选证据缺少结构化规格行')
    operation = check.get('operation')
    if operation == 'prior_scope':
        prior = prior_temperature_limit(request, block['text'])
        if not prior or prior[0] != source:
            raise ValueError('未定位到可用于核对适用范围的旧规格')
        return (f'旧规格的温区没有覆盖新增范围，不能用旧值作为新工况的保证值。'
                f'本轮证据尚不足以确认新温区的保证值。 [{source}]'), [prior[1]]
    question = request['question']
    if not applicable_table(spec, request, block['text']) or not matches_scope(spec, request, block['text']):
        raise ValueError('规格行的型号或工况与题设不一致')
    limits = spec['limits']
    columns = check.get('columns', list(limits))
    if operation == 'compare':
        columns = [key for key in ('min', 'max') if key in limits]
    elif operation == 'reuse':
        columns = list(reuse_columns(check, request))
    elif operation == 'requirement':
        criterion = required_limit(request)
        if not criterion or not GUARANTEE.search(block['text']) or not DECISION.search(block['text']):
            raise ValueError('该子问题没有明确的保证值比较要求')
        column, threshold = criterion
        if column not in limits or 'absolute maximum' in spec['section'].casefold():
            raise ValueError('缺少可用于比较需求的保证值')
        unit = spec['unit']
        boundary = amount(limits[column], unit)
        needed, = quantities(threshold)
        if len(needed) != 3 or boundary[0] != needed[0] or boundary[2] or needed[2]:
            raise ValueError('手册限值与给定需求的量纲或符号不同')
        margin = (boundary[1] - needed[1]) * (1 if column == 'min' else -1)
        status = (f'满足 {threshold} 的给定门限，静态余量 {margin.normalize():f} {needed[0]}。'
                  if margin >= 0 else f'无法保证满足 {threshold} 的给定门限，保证值相差 {abs(margin).normalize():f} {needed[0]}。')
        return f'按该行工况，手册{LABELS[column]} {limits[column]} {unit}，{status} [{source}]', [column]
    if not isinstance(columns, list) or not columns or any(col not in limits for col in columns):
        raise ValueError('选择的规格列不存在')
    columns = [col for col in columns if col in available_columns(spec, request, block['text'])]
    if not columns:
        raise ValueError('所选列的测试条件无法覆盖题设')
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
