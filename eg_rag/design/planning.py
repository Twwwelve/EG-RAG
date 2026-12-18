"""Bounded search over qualified signal paths. All values are in V and Hz."""
from itertools import permutations
from math import isclose, isfinite, pi, sqrt

from .device_library import ACTIVE, qualification
from .topologies import specification


def verify_transfer(goal, values, *, measured=False):
    """Check actual selected values (or measurements), not just requested gain."""
    for end in ('min', 'max'):
        output = 'output_'+end+'_v'
        actual = values[output] if measured else values['gain'] * goal['input_'+end+'_v']
        if not isclose(actual, goal[output], rel_tol=.01, abs_tol=1e-9):
            raise ValueError('实际输出端点偏离目标超过 1%。')
    if 'cutoff_hz' in goal and not abs(values['cutoff_hz']/goal['cutoff_hz'] - 1) <= .05:
        raise ValueError('截止频率偏离目标超过 5%。')


def verify_components(goal, spec):
    """Recompute transfer from actual R/C values using cascaded Thevenin equivalents."""
    parts = {p['ref']:p['value'] for p in spec['components']}

    def transfer(hz):
        gain, impedance = 1., 0.
        for block in spec['blocks']:
            refs = block['refs']
            if block['kind'] == 'amplifier':
                if len(refs) == 4:
                    gain *= 1 + float(parts[refs[3]])/float(parts[refs[2]])
                if not hz and (abs(gain)*goal['input_max_v'] > goal['supply_v']-ACTIVE['amplifier'].headroom):
                    raise ValueError('复算发现运放输出余量不足。')
                impedance = 0.
            else:
                series = impedance + float(parts[refs[0]])
                if block['kind'] == 'divider':
                    admittance = 1/float(parts[refs[1]])
                else:
                    admittance = 2j*pi*hz*float(parts[refs[1]].removesuffix('nF'))*1e-9
                gain /= 1 + series*admittance
                impedance = series/(1 + series*admittance)
        return abs(gain)

    dc = transfer(0)
    if 'cutoff_hz' in goal:
        fc = goal['cutoff_hz']
        if not transfer(.95*fc) >= dc/sqrt(2) >= transfer(1.05*fc):
            raise ValueError('由实际阻容复算的半功率点不在目标范围内。')
    verify_transfer({k:v for k,v in goal.items() if k!='cutoff_hz'}, {'gain':dc})


def plan_signal(goal):
    low, high = goal['input_min_v'], goal['input_max_v']
    start, end = goal['output_min_v'], goal['output_max_v']
    if not all(isfinite(v) and abs(v) <= 1e9 for v in (low, high, start, end, goal['supply_v'])):
        raise ValueError('输入输出或供电超出可计算范围。')
    if low >= high:
        raise ValueError('输入端点需要按从小到大给出。')
    if end <= start:
        raise ValueError('当前模块不支持反相或固定输出映射。')
    gain = (end-start)/(high-low)
    offset = start - low*gain
    if not isfinite(gain) or not isfinite(offset) or abs(offset) > 1e-9:
        raise ValueError(f'端点映射需要 {offset:g} V 偏置，当前没有电平平移模块。')
    card = ACTIVE['amplifier']
    if start < 0 or end > goal['supply_v']-card.headroom:
        raise ValueError('目标输出与供电余量冲突，当前生成器要求至少 0.2 V 余量。')
    if 'total_gain' in goal and not isclose(gain, goal['total_gain']):
        raise ValueError('总增益与输入输出端点冲突。')
    if 'gain' in goal and not 1 <= goal['gain'] <= 11:
        raise ValueError('指定的运放级增益超出当前范围。')
    ratio = goal.get('ratio', gain/goal['gain'] if 'gain' in goal else min(gain, 1))
    if not .05 <= ratio <= 1:
        raise ValueError('所需衰减超出分压范围。')
    stage_gain = gain / ratio
    if 'gain' in goal and not isclose(stage_gain, goal['gain']):
        raise ValueError('指定的运放增益与目标映射冲突。')
    stages = ['amplifier']
    base = dict(family='signal_chain', supply_v=goal['supply_v'], input_min_v=low,
                input_max_v=high, gain=stage_gain)
    if ratio < 1:
        stages.insert(0, 'divider')
        base['ratio'] = ratio
    if 'cutoff_hz' in goal:
        stages.insert(-1, 'lowpass')
        base['cutoff_hz'] = goal['cutoff_hz']
    if set(goal.get('exclude', ())) & set(stages):
        raise ValueError('满足目标所需模块与禁用条件冲突。')
    order = goal.get('order', [])
    if not set(order) <= set(stages):
        raise ValueError('指定模块与目标不符，请明确分压比或滤波要求。')
    candidates, rejected = [], []
    for path in permutations(stages):
        if [s for s in path if s in order] != order:
            continue
        args = dict(base, stages=list(path))
        try:
            spec = specification(**args)
            calc = spec['calculations']
            verify_transfer(goal, calc)
            verify_components(goal, spec)
            factor = calc['ratio'] if 'divider' in path[:path.index('amplifier')] else 1
            margin = goal['supply_v'] - high*factor*calc['stage_gain']
            if margin < card.headroom:
                raise ValueError('放大级输出余量不足。')
        except ValueError as exc:
            rejected.append(str(exc))
            continue
        candidates.append(dict(arguments=args, gain=calc['gain'], cutoff_hz=calc['cutoff_hz'],
                               headroom_v=margin, components=len(spec['components'])))
    if not candidates:
        raise ValueError('没有符合当前约束的组合。'+' '.join(dict.fromkeys(rejected)))
    candidates.sort(key=lambda c: (-c['headroom_v'], c['arguments']['stages'][-1]!='amplifier',
                                   c['components'], abs(c['gain']-gain)))
    return dict(goal=goal, target_gain=gain, offset_v=0, device=qualification(),
                selected=candidates[0], alternatives=candidates[1:3],
                reason='按运放输出余量、末级缓冲、元件数和增益误差排序。', rejected=list(dict.fromkeys(rejected)))
