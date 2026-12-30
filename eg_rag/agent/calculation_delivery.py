"""Explain verified calculator outputs, preserving the user's acceptance criteria."""
from decimal import Decimal
import re

from ..tools.answer_checks import output_limits
from ..tools.calculation_inputs import InputMismatch, matches, requested_values
from ..tools.circuit_review import requested_methods


LABELS = {
    'r_ohm':'串联电阻', 'c_nf':'电容', 'cutoff_hz':'截止频率', 'time_constant_s':'时间常数',
    'r_top_ohm':'上臂', 'r_bottom_ohm':'下臂', 'load_ohm':'负载', 'loaded_v':'带载输出电压',
    'vin_v':'输入', 'vout_v':'输出', 'frequency_khz':'开关频率', 'l_uh':'电感',
    'duty':'占空比', 'ripple_pp_a':'电感峰峰纹波电流', 'rf_ohm':'反馈电阻', 'rg_ohm':'接地电阻',
    'gain_v_per_v':'闭环增益', 'pullup_ohm':'上拉', 'bus_pf':'总线电容', 'tolerance_pct':'公差',
    'rise_limit_ns':'上升时间上限', 'vpull_v':'上拉电压', 'vol_max_v':'低电平上限',
    'iol_ma':'灌电流限值', 'worst_rise_ns':'最慢上升时间', 'worst_sink_ma':'最大灌电流',
    'max_bus_pf':'允许的总线电容上限',
}
REASONS = {
    'rc_lowpass':'时间常数为 RC，截止频率为 1/(2πRC)。',
    'voltage_divider':'负载与下臂并联，等效下臂电阻变小，带载输出低于空载值。',
    'noninverting_gain':'同相闭环增益为 1 + Rf/Rg。',
    'buck_ccm':'先由输出与输入电压之比求占空比，再按导通期间的电感压差计算纹波。',
    'i2c_pullup':'上升时间按阻值上偏核算，灌电流按阻值下偏核算。',
}


CONTINUE = re.compile(r'不变|原(?:来)?的?(?:要求|目标|限制)|沿用|只(?:把|将|改|换)')


def previous_calculation(question, turns):
    if not turns or not CONTINUE.search(question) or turns[-1].get('delivery_error'):
        return None
    runs = [r for r in turns[-1].get('circuit_reviews', ()) if r.get('calculation')]
    return runs[0] if len(runs) == 1 and not runs[0].get('candidate') else None


def check_continuation(calc, question, turns):
    prior = previous_calculation(question, turns)
    if not prior or not re.search(r'不变|只(?:把|将|改|换)', question):
        return
    old = prior['calculation']
    if old['method'] != calc['method']:
        return
    explicit = requested_values(question, calc['inputs'])
    for name, value in old['inputs'].items():
        if name not in explicit and not matches(calc['inputs'].get(name), value):
            raise InputMismatch(f'{name} 本轮未要求更改，请沿用 {value:g} 或确认新条件。')


def repeat_arguments(prior, question):
    """Rebuild a single, explicitly requested what-if, never guess between alternatives."""
    if not prior or not re.search(r'复算|重算|重新计算', question) or not re.search(r'不变|只(?:把|将|改|换)', question):
        return None
    calc = prior['calculation']
    if set(requested_methods(question)) - {calc['method']}:
        return None
    changed = requested_values(question, calc['inputs'])
    if not changed or any(len(values) != 1 for values in changed.values()):
        return None
    inputs = {**calc['inputs'], **{name:next(iter(values)) for name,values in changed.items()}}
    return dict(claim=question, source_id=prior['source_id'], quote=prior['quote'],
                source_kind=prior['source_kind'], assumptions='按本轮明确修改的输入复算，沿用其余条件。',
                calculation=calc['method'], inputs=inputs)


def criteria(calc, question, turns):
    current = output_limits(calc, question)
    if not CONTINUE.search(question):
        return current
    for turn in reversed(turns):
        runs = [r['calculation'] for r in turn.get('circuit_reviews', ()) if r.get('calculation')]
        if turn.get('delivery_error') or len(runs) != 1 or runs[0]['method'] != calc['method']:
            break
        prior = output_limits(calc, turn['question'])
        if prior:
            return current + [c for c in prior if c['field'] not in {v['field'] for v in current}]
        if not CONTINUE.search(turn['question']):
            break
    return current


def explain(calc, question, turns, args, out, key):
    def display(f):
        if f.unit == 'boolean':
            return '同时满足上升时间和灌电流要求' if f.value else '未同时满足上升时间和灌电流要求'
        scale, unit = (1e3,'kHz') if f.unit == 'Hz' and f.value >= 1000 else (1,f.unit)
        if f.unit == 's' and 0 < f.value < .001:
            scale, unit = 1e-6, 'µs'
        if f.unit == 'Ω' and f.value >= 1000:
            return f'{LABELS[f.field]} {f.value/1000:.8g} kΩ'
        approx = f'{f.value/scale:.3g} {unit}'
        value = f'{f.value/scale:.8g} {unit}' if unit == 'µs' else f.text()
        return LABELS[f.field] + ' ' + value + (f'（约 {approx}）' if value != approx and unit != 'µs' else '')

    decisions = []
    for check in criteria(calc, question, turns):
        op = {'<':'低于','>':'高于','<=':'不超过','>=':'不低于'}[check['relation']]
        verdict = '满足' if check['passed'] else '不满足'
        decisions.append(f"{verdict}{LABELS[check['field']]}{op} {check['bound']:g} {check['unit']} 的要求。")
    return (''.join(decisions) + '，'.join(map(display,out)) + '。\n\n'
            + '，'.join(map(display,args)) + '。' + REASONS[calc['method']] + '\n\n'
            + calc['scope'] + f' 以上为计算值，背景依据 [{key}]。')


def ideal_range(question):
    """Only the ideal, zero-reference non-inverting mapping of an explicit signal interval."""
    if not re.search(r'理想|理论', question) or re.search(r'反相|偏置|偏移|平移|参考电压|差分|叠加', question):
        return ''
    gains = re.findall(r'(?:同相放大|同相增益|正向放大)\s*(?:为|是|=)?\s*(\d+(?:\.\d+)?)\s*倍', question)
    ranges = re.findall(r'(?:输入|信号|传感器输出|信号源输出|前级输出)\s*(?:电压)?\s*(?:为|是|=)?\s*([+-]?\d+(?:\.\d+)?)\s*(m?V)?\s*'
                        r'(?:至|到|~|～|–|—|-)\s*([+-]?\d+(?:\.\d+)?)\s*(m?V)', question)
    if len(gains) != 1 or len(ranges) != 1 or max(map(len, (gains[0], ranges[0][0], ranges[0][2]))) > 12:
        return ''
    lo, unit, hi, end = ranges[0]
    gain = Decimal(gains[0])
    if (unit and unit != end) or gain < 1 or Decimal(lo) >= Decimal(hi):
        return ''
    return (f'理想输出范围为 {Decimal(lo)*gain}～{Decimal(hi)*gain} {end}。'
            f'按零偏置、线性工作计算，输入两端点分别乘以增益 {gain}。')
