"""Conditioned calculations and source checks for electronic circuit questions."""
import copy
import json
import math
import re
from .calculation_inputs import FIELDS, InputMismatch, check_call, matches, requested_values
from .answer_checks import ADJUSTABLE, candidate_receipt


INPUTS = {
    'rc_lowpass': ('r_ohm', 'c_nf'),
    'noninverting_gain': ('rf_ohm', 'rg_ohm'),
    'voltage_divider': ('vin_v', 'r_top_ohm', 'r_bottom_ohm', 'load_ohm'),
    'buck_ccm': ('vin_v', 'vout_v', 'l_uh', 'frequency_khz'),
    'i2c_pullup': ('pullup_ohm', 'bus_pf', 'tolerance_pct', 'rise_limit_ns',
                   'vpull_v', 'vol_max_v', 'iol_ma'),
}

# Boolean results describe a verdict and cannot be compared to a numeric reference.
OUTPUTS = {
    'rc_lowpass': {'cutoff_hz': 'Hz', 'time_constant_s': 's'},
    'noninverting_gain': {'gain_v_per_v': 'V/V'},
    'voltage_divider': {'loaded_v': 'V'},
    'buck_ccm': {'duty': 'V/V', 'ripple_pp_a': 'A'},
    'i2c_pullup': {'worst_rise_ns': 'ns', 'worst_sink_ma': 'mA', 'max_bus_pf': 'pF', 'within_limits': 'boolean'},
}
RESULT_UNITS = {key: unit for fields in OUTPUTS.values() for key, unit in fields.items() if unit != 'boolean'}


def requested_methods(question):
    patterns = {'i2c_pullup': r'上拉|pull.?up', 'rc_lowpass': r'截止频率|cutoff|RC低通',
                'noninverting_gain': r'同相.{0,8}(?:增益|放大)|non.?inverting',
                'voltage_divider': r'分压|divider', 'buck_ccm': r'电感纹波|纹波电流|电感.{0,8}峰峰'}
    if not re.search(r'\d\s*(?:[kMmunpµμ]?[ΩFVAHs]|欧|倍)|复算|核算|计算', question, re.I):
        return []
    return [method for method, pattern in patterns.items() if re.search(pattern, question, re.I)]


def missing_review(question, reviews):
    """Require a complete matching calculator run for every requested alternative."""
    if not reviews:
        return '对应版本的资料原文与适用条件'
    for method in requested_methods(question):
        runs = [r['calculation'].get('inputs', {}) for r in reviews if r.get('calculation', {}).get('method') == method]
        if not runs:
            return '复算所需的输入、单位和结果（' + ', '.join(INPUTS[method]) + '）'
        try:
            required = requested_values(question, INPUTS[method])
        except InputMismatch as exc:
            return str(exc)
        valid = [run for run in runs if all(any(matches(run.get(f), v) for v in values)
                                            for f, values in required.items())]
        for field, values in required.items():
            for value in sorted(values):
                if not any(matches(run.get(field), value) for run in valid):
                    return f'使用 {field} = {value:g} {FIELDS[field][1]} 并符合本轮其他条件的复算记录'
    if re.search(r'这(?:次|个|块|张).{0,12}(?:网表|ERC|DRC)|(?:ERC|DRC|网表).{0,8}(?:已?通过|零错误|0错误)', question, re.I):
        if not any(r.get('recorded_design') for r in reviews):
            return '本会话对应的实际设计检查记录'
    return ''


def calculate(kind, values):
    if not isinstance(kind, str) or kind not in INPUTS:
        raise ValueError('计算类型未知。')
    if not isinstance(values, dict) or set(values) != set(INPUTS[kind]):
        raise ValueError('需要完整输入（单位见字段名）：' + ', '.join(INPUTS[kind]))
    for name, value in values.items():
        if type(value) not in (int, float) or not 0 <= value <= 1e20 or (
                not value and name not in {'tolerance_pct', 'rf_ohm', 'vol_max_v'}):
            raise ValueError('数值无效：' + name)
    if kind == 'rc_lowpass':
        tau = values['r_ohm'] * values['c_nf'] * 1e-9
        result = {'cutoff_hz': 1 / (2 * math.pi * tau), 'time_constant_s': tau}
        scope = '一阶无源低通，理想电压源、高阻负载，标称值。'
    elif kind == 'noninverting_gain':
        result = {'gain_v_per_v': 1 + values['rf_ohm'] / values['rg_ohm']}
        scope = '理想运放在线性负反馈区的低频增益；实际带宽、共模和摆幅另核对。'
    elif kind == 'buck_ccm':
        duty = values['vout_v'] / values['vin_v']
        if duty >= 1:
            raise ValueError('理想降压模型需要 Vin 大于 Vout。')
        result = {'duty': duty, 'ripple_pp_a': (values['vin_v'] - values['vout_v']) * duty /
                  (values['l_uh'] * values['frequency_khz'] * 1e-3)}
        scope = '理想稳态连续导通 Buck 的峰峰电感纹波；实际开关频率、损耗及限流另核对。'
    elif kind == 'voltage_divider':
        lower = 1 / (1 / values['r_bottom_ohm'] + 1 / values['load_ohm'])
        result = {'loaded_v': values['vin_v'] * lower / (values['r_top_ohm'] + lower)}
        scope = '理想直流电压源，上臂串联电阻，下臂与给定纯电阻负载并联；未包含 ADC 动态采样负载。'
    else:
        r = values['pullup_ohm']
        tol = values['tolerance_pct'] / 100
        drop = values['vpull_v'] - values['vol_max_v']
        if tol >= 1 or drop <= 0:
            raise ValueError('公差须小于 100%，上拉电压须大于 VOLmax。')
        high_r = r * (1 + tol)
        rise = .8473 * high_r * values['bus_pf'] * .001
        sink = 1000 * drop / (r * (1 - tol))
        result = {'worst_rise_ns': rise, 'worst_sink_ma': sink,
                  'max_bus_pf': values['rise_limit_ns'] / (.0008473 * high_r),
                  'within_limits': rise <= values['rise_limit_ns'] and sink <= values['iol_ma']}
        scope = '单电源无源等效上拉、集中总线电容和给定阻值公差；输入电容应取设计上界。'
    if any(not math.isfinite(v) for v in result.values()):
        raise ValueError('输入超出计算范围。')
    return {'method': kind, 'inputs': values, 'result': result, 'result_units': dict(OUTPUTS[kind]), 'scope': scope}


REVIEW_TOOL = {'type': 'function', 'function': {
    'name': 'review_circuit_claim',
    'description': '逐项核查手册、设计计算和工具结论。先检索本轮证据，提供逐字摘录。'
                   '计算时传明确输入和单位，缺少条件时说明。原理图/PCB检查可引用本会话实际 design_id。',
    'parameters': {'type': 'object', 'properties': {
        'claim': {'type': 'string'}, 'source_id': {'type': 'string'}, 'quote': {'type': 'string'},
        'source_kind': {'type': 'string', 'enum': ['limit', 'recommendation', 'example', 'principle']},
        'assumptions': {'type': 'string'}, 'design_id': {'type': 'string'},
        'calculation': {'type': 'string', 'enum': list(INPUTS)},
        'inputs': {'type': 'object', 'description': '每种计算的必填字段：' + str(INPUTS),
                   'properties': {key: {'type': 'number'} for keys in INPUTS.values() for key in keys},
                   'additionalProperties': False}},
        'required': ['claim', 'source_id', 'quote', 'source_kind', 'assumptions'], 'additionalProperties': False}}}

# Extend the common review schema with engineering-specific inputs.
ENGINEERING_REVIEW_TOOL = copy.deepcopy(REVIEW_TOOL)
properties = ENGINEERING_REVIEW_TOOL['function']['parameters']['properties']
properties['calculation']['description'] = '计算参数填 inputs。每种公式返回的结果字段和单位：' + json.dumps(OUTPUTS, ensure_ascii=False)
for key, spec in properties['inputs']['properties'].items():
    spec['description'] = '单位 ' + FIELDS[key][1]
ENGINEERING_REVIEW_TOOL['function']['parameters']['properties'].update({
    'candidate_inputs': {'type':'object', 'description':'建议新参数时必填。inputs 填用户原方案，candidate_inputs 仅填改动值；沿用其他原条件，复算候选和规格上下限。可调整字段：'+str(ADJUSTABLE),
                         'properties':{k:{'type':'number'} for keys in ADJUSTABLE.values() for k in keys}, 'additionalProperties':False},
    'requirements': {'type': 'object', 'description': '按证据中的候选JSON逐项初筛；所有约束键必填，未知填null。单位见字段名。',
                     'additionalProperties': {'type': ['number', 'null']}},
    'numeric_claim': {'type': 'object', 'description': '仅当问题给出待比较的参考值时填写。直接求值省略整个 numeric_claim。field 和 unit 按所选公式的返回字段，先换算参考值。',
        'properties': {'field': {'type': 'string', 'enum': list(RESULT_UNITS)}, 'reference': {'type': 'number'},
                       'unit': {'type': 'string'}, 'tolerance_pct': {'type': 'number', 'minimum': 0, 'maximum': 100}},
        'required': ['field', 'reference', 'unit', 'tolerance_pct'], 'additionalProperties': False}
})



def select_candidates(quote, requirements):
    """Read limits from quoted evidence, never from model-supplied limit values."""
    tables = re.findall(r'^候选JSON：(.*)$', quote, re.M)
    if len(tables) != 1:
        raise ValueError('摘录须包含唯一一行候选JSON，不能自行传入器件限值。')
    try:
        candidates = json.loads(tables[0])
    except ValueError:
        raise ValueError('候选JSON格式无效。') from None
    if not isinstance(candidates, list) or not 1 <= len(candidates) <= 30:
        raise ValueError('候选表须包含1至30行。')
    keys = None
    parts = set()
    for row in candidates:
        if (not isinstance(row, dict) or set(row) != {'part', 'limits'} or
                not isinstance(row['part'], str) or not row['part'] or row['part'] in parts or
                not isinstance(row['limits'], dict) or not row['limits']):
            raise ValueError('候选行或型号无效。')
        parts.add(row['part'])
        if keys is not None and keys != set(row['limits']):
            raise ValueError('候选约束字段不一致。')
        keys = set(row['limits'])
        for bounds in row['limits'].values():
            if (not isinstance(bounds, list) or len(bounds) != 2 or
                    any(type(v) not in (int, float) or not math.isfinite(v) for v in bounds) or bounds[0] > bounds[1]):
                raise ValueError('候选上下界无效。')
    if not isinstance(requirements, dict) or set(requirements) != keys or any(
            v is not None and (type(v) not in (int, float) or not math.isfinite(v)) for v in requirements.values()):
        raise ValueError('需求须逐项提供候选表全部字段，未知填null。')
    survivors, excluded = [], []
    for row in candidates:
        violations = [k for k, v in requirements.items() if v is not None and
                      not row['limits'][k][0] <= v <= row['limits'][k][1]]
        if violations:
            excluded.append({'part': row['part'], 'violations': violations})
        else:
            survivors.append(row['part'])
    missing = [k for k, v in requirements.items() if v is None]
    action = 'reject' if not survivors else 'need_info' if missing or len(survivors) != 1 else 'candidate'
    return {'action': action, 'part': survivors[0] if action == 'candidate' else None,
            'remaining': survivors, 'missing': missing, 'excluded': excluded,
            'scope': '仅对摘录候选表和所传需求进行约束初筛，不等于完整工程选型。'}


def compare_numeric(calculation, claim):
    if (not isinstance(claim, dict) or set(claim) != {'field', 'reference', 'unit', 'tolerance_pct'} or
            type(claim.get('reference')) not in (int, float) or not math.isfinite(claim['reference']) or
            type(claim.get('tolerance_pct')) not in (int, float) or not 0 <= claim['tolerance_pct'] <= 100):
        raise ValueError('数值核查须提供字段、参考值、匹配单位和0至100%的容差。')
    field = claim['field']
    if not isinstance(field, str) or field not in calculation['result'] or field not in RESULT_UNITS or claim['unit'] != RESULT_UNITS[field]:
        valid = ', '.join(f'{k} ({RESULT_UNITS[k]})' for k in calculation['result'] if k in RESULT_UNITS)
        raise ValueError('核查字段或单位不匹配。本公式可比较：' + valid + '。请换算参考值后重试；仅求值时省略 numeric_claim。')
    actual = calculation['result'][field]
    delta = abs(claim['reference'] - actual)
    allowance = abs(actual) * claim['tolerance_pct'] / 100
    if not math.isfinite(allowance):
        allowance = abs(actual) * (claim['tolerance_pct'] / 100)
    if not math.isfinite(delta) or not math.isfinite(allowance):
        raise ValueError('数值差异超出有限浮点计算范围。')
    # Only absorb floating point roundoff at the tolerance boundary, not an engineering margin.
    within = delta <= allowance or math.isclose(delta, allowance, rel_tol=2e-15, abs_tol=0)
    return {'action': 'accept' if within else 'reject', 'actual': actual,
            'reference': claim['reference'], 'unit': claim['unit'], 'absolute_error': delta,
            'allowed_error': allowance, 'tolerance_basis': 'absolute calculated value'}


def review_claim(knowledge, arguments, evidence, designs, question='', memory=None):
    schema = ENGINEERING_REVIEW_TOOL['function']['parameters']
    if (not isinstance(arguments, dict) or set(arguments) - schema['properties'].keys() or
            any(not isinstance(arguments.get(k), str) or not arguments[k].strip() for k in schema['required'])):
        raise ValueError('请提供争议、来源、摘录、来源类别和适用假设。')
    if arguments['source_kind'] not in schema['properties']['source_kind']['enum']:
        raise ValueError('来源类别无效。')
    identifier = arguments['source_id']
    if identifier not in evidence:
        raise ValueError('请先在本轮读取对应证据。')
    hit = knowledge.read(identifier)
    if arguments['quote'] not in hit['text']:
        raise ValueError('摘录与当前版本证据不匹配。')
    report = {k: arguments[k] for k in schema['required']}
    report.update(path=hit['path'], document_hash=hit['document_hash'])
    if 'calculation' in arguments or 'inputs' in arguments:
        try:
            report['calculation'] = calculate(arguments.get('calculation'), arguments.get('inputs'))
            if question:
                check_call(question, report['calculation'], memory)
        except (ZeroDivisionError, OverflowError):
            raise ValueError('输入超出计算范围。') from None
    if 'candidate_inputs' in arguments:
        if 'calculation' not in report:
            raise ValueError('请同时提供原方案 calculation 和 inputs。')
        report['candidate'] = candidate_receipt(arguments['calculation'], arguments['inputs'],
                                                arguments['candidate_inputs'], question, calculate)
    if 'requirements' in arguments:
        report['selection'] = select_candidates(arguments['quote'], arguments['requirements'])
    if 'numeric_claim' in arguments:
        if 'calculation' not in report:
            raise ValueError('比较参考值前须完成计算。')
        report['comparison'] = compare_numeric(report['calculation'], arguments['numeric_claim'])
    if 'design_id' in arguments:
        design = next((d for d in designs if d.get('design_id') == arguments['design_id']), None)
        if not design:
            raise ValueError('本会话没有对应的设计工具记录。')
        report['recorded_design'] = {k: design[k] for k in ('design_id', 'status', 'requirements', 'checks', 'pcb') if k in design}
    return report
