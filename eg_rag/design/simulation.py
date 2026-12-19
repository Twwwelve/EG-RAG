"""Compare bounded ngspice measurements to independent ideal-circuit calculations."""
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from ..integrations import ngspice_worker
from ..integrations.kicad import digest
from .m0 import compare_netlist
from .topologies import specification


def _run(family, values):
    if not ngspice_worker.LIBRARY.is_file():
        raise ValueError('未找到 KiCad 10.0 的 ngspice.dll，未执行仿真。')
    with tempfile.TemporaryDirectory() as home:
        env = {k: home for k in ('HOME', 'USERPROFILE', 'TEMP', 'TMP', 'APPDATA', 'LOCALAPPDATA')}
        if os.name == 'nt':
            env['SystemRoot'] = os.environ['SystemRoot']
        try:
            process = subprocess.run(
                [sys.executable, '-I', str(Path(ngspice_worker.__file__).resolve())],
                cwd=home, env=env, timeout=12, capture_output=True,
                input=json.dumps(dict(family=family, values=values)).encode('ascii'))
            if process.returncode:
                raise ValueError(f'ngspice 子进程失败（{process.returncode}），未获得有效结果。')
            return json.loads(process.stdout)
        except (subprocess.TimeoutExpired, OSError, json.JSONDecodeError) as exc:
            raise ValueError('ngspice 运行超时或没有返回可读数据。') from exc


def _crossing(time, volts, target):
    for i in range(1, len(time)):
        if volts[i-1] <= target < volts[i]:
            fraction = (target-volts[i-1])/(volts[i]-volts[i-1])
            return time[i-1] + fraction*(time[i]-time[i-1])
    raise ValueError('波形未跨过指定阈值，无法验证上升时间。')


def simulate(request, directory=None):
    spec = specification(**request)
    family = request['family']
    req = spec['requirements']
    parts = {part['ref']:part['value'] for part in spec['components']}
    report = dict(engine='ngspice', family=family, requirements=req, scope='简化电路，非厂商芯片模型')
    if directory is not None:
        netlist = directory/'netlist.xml'
        if not compare_netlist(spec, netlist)['passed']:
            raise ValueError('工程回读网表与仿真参数不一致。')
        report['netlist_sha256'] = digest(netlist)

    if family == 'signal_chain':
        from .signal_chain import transient
        values, duration = transient(spec)
        report['model'] = '按组合网络做阶跃仿真，理想电压源、高阻负载、运放开环增益 1e6，忽略寄生、带宽与饱和。'
        report['blocks'] = spec['blocks']
    elif family == 'amplifier':
        low, high = req['input_min_v'], req['input_max_v']
        values = [low, high, *(float(parts[r].removesuffix('k'))*1000 for r in ('R1','R2'))]
        duration = 3e-6
        report['model'] = '同相放大器，开环增益 1e6，高阻负载，仅核对低频增益和输出端点，不含带宽、摆率或饱和。'
    elif family == 'ldo':
        values = [req['output_v'], req['load_ma'], float(parts['C2'].removesuffix('uF'))]
        duration = 1e-6
        report['model'] = '假设稳压器 1 μs 内不补充电流，标称 C2 独立向恒流负载放电。忽略 ESR、降额及反馈，不验证稳压值、环路或真实瞬态。'
    else:
        if parts['R1'] != parts['R2'] or req['bus_pf'] < .01:
            raise ValueError('简化仿真需要两路相同上拉且总线电容至少 0.01 pF。')
        values = [req['supply_v'], float(parts['R1'])*1.05, req['bus_pf']]
        duration = 6*values[1]*values[2]*1e-12
        report['model'] = '两路等值上拉，取电阻 +5%，单线集总 RC 释放，测 30% 到 70% 上升时间，不含器件时序。'

    result = _run(family, values)
    time, volts = result['samples']
    if (len(time) != len(volts) or len(time) < 3 or not math.isclose(time[-1], duration, rel_tol=1e-6)
            or not all(math.isfinite(x) for x in time+volts)):
        raise ValueError('仿真波形不完整。')
    if family == 'signal_chain':
        from .signal_chain import measurements
        measured,expected = measurements(spec,time,volts,_crossing)
    elif family == 'amplifier':
        measured = dict(gain=volts[-1]/high, output_min_v=volts[0], output_max_v=volts[-1])
        expected = dict(gain=req['gain'], output_min_v=low*req['gain'], output_max_v=high*req['gain'])
    elif family == 'ldo':
        drop = values[1]/values[2]
        measured = dict(drop_mv=(values[0]-volts[-1])*1000, output_at_1us_v=volts[-1])
        expected = dict(drop_mv=drop, output_at_1us_v=values[0]-drop/1000)
    else:
        rise = _crossing(time, volts, values[0]*.7) - _crossing(time, volts, values[0]*.3)
        measured = dict(rise_ns=rise*1e9)
        expected = dict(rise_ns=spec['calculations']['max_rise_ns'])
        report['limit_ns'] = 1000 if req['speed_khz']==100 else 300

    passed = all(math.isclose(measured[k], v, rel_tol=.001, abs_tol=1e-9) for k,v in expected.items())
    if family=='signal_chain':
        target = req['gain']*req.get('ratio',1)
        errors = {'gain':measured['gain']/target-1}
        if 'cutoff_hz' in req:
            errors['cutoff_hz'] = measured['cutoff_hz']/req['cutoff_hz']-1
        report['relative_errors'] = errors
        report['target_error_percent'] = {k:100*v for k,v in errors.items()}
        passed &= abs(errors['gain']) <= .021 and abs(errors.get('cutoff_hz',0)) <= .05
    if 'limit_ns' in report:
        passed &= measured['rise_ns'] <= report['limit_ns']
    report.update(passed=passed, points=len(time), measured=measured, expected=expected,
                  criterion='与理想公式偏差不超过 0.1%（绝对容差 1e-9），有上升时间限制时还须满足限值。')
    if directory is not None:
        (directory/'simulation.cir').write_text('\n'.join(result['deck'])+'\n', encoding='ascii')
        data = ''.join(f'{t:.12g},{v:.12g}\n' for t,v in zip(time, volts))
        (directory/'waveform.csv').write_text('time_s,output_v\n'+data, encoding='ascii')
    return report


def summary(report):
    m = report['measured']
    if report['family']=='ldo':
        text = f"1 μs 压降 {m['drop_mv']:.5g} mV，输出端电压 {m['output_at_1us_v']:.6g} V"
    elif report['family'] in {'amplifier','signal_chain'}:
        text = (f"增益 {m['gain']:.7g} 倍，输出端点 "
                f"{m['output_min_v']:.6g} V 和 {m['output_max_v']:.6g} V")
        if 'cutoff_hz' in m:
            text += f"，截止频率 {m['cutoff_hz']:.6g} Hz"
            target = report['requirements']['cutoff_hz']
            nominal = report['expected']['cutoff_hz']
            text += (f"。相对目标 {target:g} Hz 偏差为 {m['cutoff_hz']/target-1:+.3%}，"
                     f"相对标称阻容计算值 {nominal:.6g} Hz 偏差为 {m['cutoff_hz']/nominal-1:+.5%}")
    else:
        text = f"上升时间 {m['rise_ns']:.5g} ns，限值 {report['limit_ns']} ns"
    return f"ngspice 简化仿真得到{text}。{report['model']}这是等效电路结果，未使用厂商芯片模型。"
