"""Live-only integration exercise. New isolated DB, trace store and model index per run."""
from io import BytesIO
import json
from pathlib import Path
import sys
import time
from zipfile import ZipFile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from scripts.verify_engineering_facts import main
from scripts.verify_pro_planning import seed_quotes
from eg_rag.design.circuit_ir import BITS,DEVICES,connections
from eg_rag.integrations.pro import verify

CASES=[
    ('probes','两个高阻探头要接进一块 3.3 V 供电的记录仪。两路模拟输入各为 0.21 到 1.65 V。每路各用一颗独立的电压跟随器，缓冲后分别送到同一颗至少 16 位的 ADC，不允许并到一起。主机用 100 kHz 的 I²C，估计总线 67 pF。请你选器件分配引脚，在嘉立创专业版里画原理图并布好 PCB。'),
    ('rails','帮我做一块嘉立创 EDA 专业版的双通道模拟转接板，原理图和 PCB 都要。外面只给 5 V，在板上分别稳压到 2.8 V 和 3.3 V，两条电源各带一个运放。两路信号都是 0.25～1.1 V，各自做单位增益跟随，输出分别引到排针给高阻仪器。不要数字采样。'),
    ('thermal','准备测一张小板上两个位置的温差。外部只有 4.6 V，先稳压到 3.0 V，给两颗独立的温度传感器供电，主控通过同一条 I²C 分别读两颗，400 kHz，合计 84 pF。地址你来分配。请在嘉立创专业版里完成原理图和 PCB。'),
]


def check(case,ir,board):
    pins={p['ref']:p['pins'] for p in ir['parts']}
    def role(name):
        return [p['pins'] for p in ir['parts'] if p['value'] in DEVICES and DEVICES[p['value']][0]==name]
    rails={r['net']:r['v'] for r in ir['rails']}
    inputs={i['net'] for i in ir['inputs']}
    amps=role('amplify')
    io={n for ref,row in pins.items() if ref.startswith('J') for n in row}
    if case in ('probes','rails'):
        assert len(inputs)==len(amps)==2 and all(a[0]==a[3] for a in amps)
        assert {a[2] for a in amps}==inputs
        outputs={a[0] for a in amps}
        assert len(outputs)==2
    if case=='probes':
        adc,=role('sample')
        assert outputs<=set(adc[3:7]) and set(rails.values())=={3.3}
        assert all(BITS[p['value']]>=16 for p in ir['parts'] if p['value'] in BITS)
        assert ir['speed_khz']==100 and ir['bus_pf']==67
    elif case=='rails':
        assert outputs<=io and len(role('regulate'))==2 and {rails[a[1]] for a in amps}=={2.8,3.3}
        assert all(rails[r[0]]==5 for r in role('regulate')) and not role('sample')
    elif case=='thermal':
        sensors=role('temperature')
        assert len(sensors)==2 and set(board['electrical']['addresses'].values())=={'0x48','0x49'}
        reg,=role('regulate')
        assert rails[reg[0]]==4.6 and rails[reg[4]]==3 and all(p[4]==reg[4] for p in sensors)
        assert ir['speed_khz']==400 and ir['bus_pf']==84


def run(request,base,case,question,validate_case=check,*,snapshots=True):
    if snapshots:
        seed_quotes(base)
    start=time.monotonic()
    job=request('/api/messages',dict(question=question+('允许当日快照。' if snapshots else ''),session_id=case))
    for _ in range(400):
        state=request('/api/jobs/'+job['job_id'])
        if state['status'] not in ('queued','running'):
            break
        time.sleep(2)
    assert state['status']=='completed',state['status']
    result=state['result']
    report=request('/api/monitor/runs/'+result['run_id'])
    dense=[s.get('dense_candidates',0) for t in report['circuit_trace'] for s in t['steps']]
    print(case,report['model_calls'],report['usage']['total_tokens'],dense,round(time.monotonic()-start,1),flush=True)
    trace=json.loads((base/'runtime/runs'/(result['run_id']+'.json')).read_text('utf8'))
    replies=[e for e in trace['events'] if e['kind']=='model_response']
    intents=[json.loads(c['function']['arguments'])['intent'] for r in replies
             for c in r.get('tool_calls',[]) if c['function']['name']=='build_topology_project']
    if not result.get('designs') or result.get('delivery_error'):
        print(case,result['answer'][:230],flush=True)
    assert intents and all('deepseek' in r['metrics']['model'].lower() for r in replies)
    assert report['model_calls']>0 and report['usage']['total_tokens']>0 and sum(bool(d) for d in dense)>=2
    board,=result['designs']
    assert board['status']=='verified' and not result.get('delivery_error') and board['pcb']['passed']
    assert board['electrical']['status']=='within_limits' and board['checks']['passed']
    assert request('/api/sessions/'+case)['messages'][-1]['content']==result['answer']
    url='/api/designs/'+board['design_id']+'/files/'
    ir=request(url+'ir')
    assert ir==board['circuit_ir']==intents[-1]
    spec=request(url+'circuit')
    assert {pin:net for net,pins in spec['nets'].items() for pin in pins} | dict.fromkeys(spec['no_connect'],'NC')==connections(ir)
    assert board['electrical']['nets']==connections(ir)
    validate_case(case,ir,board)
    verify(board['pro'],spec)
    with ZipFile(BytesIO(request(url+'pro_project?download=1'))) as z:
        assert z.testzip() is None and {'.eprj3','.epcb2','.esch2'}<={Path(f).suffix for f in z.namelist()}
    print(case,board['design_id'],board['pro']['schPins'],board['pro']['tracks'],flush=True)


if __name__=='__main__':
    main(CASES,run)
