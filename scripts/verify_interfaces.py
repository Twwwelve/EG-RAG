"""Opt-in checks using the isolated P0 harness. No production sessions or monitor writes."""
from pathlib import Path
import sys
import time
from zipfile import ZipFile
import json

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from scripts.verify_engineering_facts import main

CASES = [
    ('rail','生成 4.9 V 转 3.3 V 的 LDO 电源 PCB，总负载 65 mA，同时仿真电容压降。下游 ADS1115 和 TMP102 两个模块由此输出供电，核对各自供电范围。'),
    ('power', '生成 5 V 转 3.3 V 的 LDO 电源 PCB，负载共 55 mA，同时仿真电容压降。下游 ADS1115 由此输出供电，核对电源兼容性。'),
    ('analog','生成同相放大器 PCB，供电 5 V，增益 2 倍，输入 0.25 V 到 2 V，同时仿真。输出接 ADS1115 单端模拟输入，ADC 供电 3.3 V，核对能否直连。'),
    ('bus','生成 I²C 温度传感器 PCB，供电 3.3 V，速率 400 kHz，总线电容 95 pF，同时仿真上升时间。主控开漏，输入耐压 1.98 V，VIH 1.25 V，VIL 0.35 V，VOL 0.4 V，灌电流 0.6 mA，最高速率 400 kHz，SCL 低电平时间 1100 ns，高电平时间 900 ns。'),
    ('budget','生成 4.6 V 转 3.3 V 的 LDO 电源 PCB，负载 70 mA，同时仿真电容压降。下游 ADS1115 模块由此供电，外部电流预算 45 mA。'),
    ('bus-ok','生成 I²C 温度传感器 PCB，供电 3.3 V，速率 400 kHz，总线电容 95 pF，同时仿真上升时间。主控开漏，输入耐压 3.6 V，VIH 2.3 V，VIL 0.8 V，VOL 0.4 V，灌电流 3 mA，最高速率 400 kHz，SCL 低电平时间 1400 ns，高电平时间 700 ns。'),
    ('unknown','生成同相放大器 PCB，供电 5 V，增益 2 倍，输入 0.2 V 到 1.3 V，同时仿真。外接 ADS1115 的模拟输入，核对接口，ADC 供电尚未确定。'),
]
FAIL = {'analog':{'模拟输入引脚上限'},'budget':{'外部电流预算'},
        'bus':{'主控输入耐压','板端 VOL 对主控 VIL','SDA 主控灌电流','SCL 主控灌电流','SCL 低电平最短时间'}}


def run_case(request,base,case,question):
    start = time.monotonic()
    job = request('/api/messages',{'session_id':case,'question':question})
    path = '/api/jobs/'+job['job_id']
    events = request(path+'/stream')
    job = request(path)
    result = job['result']
    run = request('/api/monitor/runs/'+result['run_id'])
    dense = [s.get('dense_candidates') for r in run['circuit_trace'] for s in r['steps']]
    print(case,round(time.monotonic()-start,2),run['model_calls'],run['usage']['total_tokens'],
          run['tools'],dense,flush=True)
    assert events and result['answer']==request('/api/sessions/'+case)['messages'][-1]['content']
    board, = result['designs']
    check, pcb = board['checks'],board['pcb']
    assert check['netlist_passed'] and check['passed'] and not check['erc_errors']
    assert pcb['passed'] and pcb['pad_netlist_passed'] and not pcb['drc_errors'] and not pcb['unconnected_count']
    assert board['simulation']['passed'] and any(dense)
    report = board['electrical']
    failed = {c['name'] for c in report['checks'] if not c['passed']}
    print(report['status'],sorted(failed),report['missing'],flush=True)
    assert failed==FAIL.get(case,set())
    expect = 'incompatible' if failed else 'unknown' if case=='unknown' else 'within_limits'
    assert report['status']==expect and all(report['sources'].values())
    if case=='rail':
        assert len(report['sources'])==3 and len(report['checks'])>=7
    assert any(s['stage']=='electrical' and s['passed']==(expect=='within_limits') for s in run['support_checks'])
    if expect=='within_limits':
        assert board['status']=='verified' and not result.get('delivery_error')
        cache = base/(case+'.zip')
        cache.write_bytes(request('/api/designs/'+board['design_id']+'/files/bundle?download=1'))
        with ZipFile(cache) as z:
            assert z.testzip() is None and json.loads(z.read('reports/electrical.json'))==report
    else:
        assert board['status']=='failed' and not board['files']
        assert all(name in result['answer'] for name in failed)
        assert '已拦截' in result['answer'] or '暂缓交付' in result['answer']


def context_case(request,base,case,question):
    """Do not repeat the original rail or bus speed in the follow-up."""
    from checks.pcb_http_flow import web_client
    def ask(client,text):
        job = client('/api/messages',{'session_id':case,'question':text})
        path = '/api/jobs/'+job['job_id']
        client(path+'/stream')
        result = client(path)['result']
        run = client('/api/monitor/runs/'+result['run_id'])
        steps = [s for r in run['circuit_trace'] for s in r['steps']]
        print(case,run['model_calls'],run['usage']['total_tokens'],
              [(s.get('dense_candidates'),s.get('reranked')) for s in steps],flush=True)
        return result,steps
    ask(request,question)
    with web_client(base/'fixture.json') as restarted:
        result,steps = ask(restarted,'沿用刚才的供电和速率，生成 I²C 温度传感器 PCB，总线电容 90 pF，同时仿真。主控开漏，输入耐压 3.6 V，VIH 2 V，VIL 0.8 V，VOL 0.4 V，灌电流 3 mA，最高速率 400 kHz，SCL 低电平时间 1400 ns，高电平时间 700 ns。')
        board, = result['designs']
        print(board['requirements'],board['status'],flush=True)
        assert any(s.get('dense_candidates') for s in steps)
        assert board['requirements']==dict(supply_v=3.2,speed_khz=400,bus_pf=90)
        assert board['status']=='verified' and board['electrical']['status']=='within_limits'
        assert not result.get('delivery_error')


if __name__=='__main__':
    if '--context' in sys.argv:
        sys.argv.remove('--context')
        main([('memory','这块采集板，供电 3.2 V，I²C 速率 400 kHz。先记下条件，用一句话复述。')],context_case)
    else:
        main(CASES,run_case)
