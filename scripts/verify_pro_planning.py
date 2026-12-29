"""Live isolated LangGraph, model, public manuals, KiCad and JLCEDA Pro verification."""
from pathlib import Path
from io import BytesIO
import json
import shutil
import sys
import time
from zipfile import ZipFile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from scripts.verify_engineering_facts import main, ROOT
from eg_rag.integrations.pro import verify, LIB

CASES = [
    ('pressure','手上的压力探头会吐出 125 到 820 mV 的电压。我想先把幅度放大 3 倍再变成数字，至少 12 位，预算能省就省。整块小板只能接到 3.3 伏。主机用 I²C，时钟 100 kHz，整条线约 52 pF。你选芯片，帮我在嘉立创 EDA 专业版里画好原理图并把板子布好线。允许当日快照。'),
    ('cabinet','给我做块机柜监测小板吧，嘉立创专业版工程要能直接打开。除了读柜内温度，还得把一路 0.32～2.72 V 的模拟量数字化。外面送进来 5 V，你决定电源怎么处理。I2C 跑 400 kHz，估计总共 93 pF，分辨率优先。原理图和 PCB 都要。允许当日快照。'),
    ('meter','想把老仪表接到数字系统，电源有 4.8V，板子上请先降到 2.8V 再给转换芯片用。信号最低 150 mV，最高 2.35 V，直接采样就行，至少 16 位。I²C 时钟 0.1 MHz，线和引脚加起来 0.06 nF。帮我用嘉立创专业版做出能编辑的原理图和电路板。允许当日快照。'),
]
CASES.append(('outside',CASES[0][1].replace('125 到','80 到')))
EXPECTED = {
    'pressure': (['amplify','sample'],dict(supply_v=3.3,input_min_v=.125,input_max_v=.82,gain=3,min_bits=12,speed_khz=100,bus_pf=52)),
    'cabinet': (['sample','temperature'],dict(supply_v=5,input_min_v=.32,input_max_v=2.72,speed_khz=400,bus_pf=93)),
    'meter': (['regulate','sample'],dict(supply_v=4.8,output_v=2.8,input_min_v=.15,input_max_v=2.35,min_bits=16,speed_khz=100,bus_pf=60))
}


def seed_quotes(base):
    cache=base/'runtime/lcsc'
    if not cache.exists():
        cache.mkdir(parents=True)
        for part in LIB.values():
            path=Path('runtime/lcsc')/(part['code']+'.json')
            files=[f for f in (ROOT/'runtime/isolated-chain').glob('*/'+path.as_posix()) if f.is_file()]
            if files:
                shutil.copyfile(max(files,key=lambda f:f.stat().st_mtime),cache/path.name)


def run(request,base,case,question):
    seed_quotes(base)
    start=time.monotonic()
    if case=='meter':
        first=question.replace('，线和引脚加起来 0.06 nF','')
        first_job=request('/api/messages',dict(question=first,session_id=case))
        for _ in range(80):
            step=request('/api/jobs/'+first_job['job_id'])
            if step['status'] not in ('queued','running'):
                break
            time.sleep(2)
        reply=step['result']
        print('meter clarification',reply['answer'][:160],flush=True)
        assert '电容' in reply['answer'] and not reply.get('designs')
        question='线和引脚加起来估计 0.06 nF，按前面说的继续吧。'
    job=request('/api/messages',dict(question=question,session_id=case))
    for _ in range(360):
        state=request('/api/jobs/'+job['job_id'])
        if state['status'] not in ('queued','running'):
            break
        time.sleep(2)
    if state['status']!='completed':
        print(case,state['status'],state.get('phase'),flush=True)
        raise RuntimeError('Agent did not complete')
    result=state['result']
    report=request('/api/monitor/runs/'+result['run_id'])
    dense=[s.get('dense_candidates',0) for t in report['circuit_trace'] for s in t['steps']]
    print(case,report['model_calls'],report['usage']['total_tokens'],dense,round(time.monotonic()-start,1),flush=True)
    trace=json.loads((base/'runtime/runs'/(result['run_id']+'.json')).read_text('utf8'))
    replies=[e for e in trace['events'] if e['kind']=='model_response']
    plans=[json.loads(c['function']['arguments'])['intent'] for r in replies
           for c in r.get('tool_calls',[]) if c['function']['name']=='build_topology_project']
    assert replies and 'deepseek' in replies[0]['metrics']['model'].lower() and plans
    if case=='outside':
        assert not result.get('designs') and '0.08' in result['answer'] and '输入下限' in result['answer']
        print(case,'blocked',result['answer'][:160],flush=True)
        return
    if not result.get('designs'):
        print(case,'no design',result['answer'][:260],flush=True)
        raise AssertionError('No board')
    board,=result['designs']
    assert report['model_calls']>0 and report['usage']['total_tokens']>0 and sum(bool(x) for x in dense)>=2
    assert board['status']=='verified' and board['electrical']['status']=='within_limits'
    assert board['pcb']['passed'] and board['checks']['passed'] and not result.get('delivery_error')
    assert request('/api/sessions/'+case)['messages'][-1]['content']==result['answer']
    from eg_rag.design.circuit_ir import BITS, DEVICES
    intent=board['circuit_ir']
    assert plans[-1]==intent
    print(case,board['design_id'],board['pro']['name'],board['pro']['tracks'],flush=True)
    roles,goal=EXPECTED[case]
    url='/api/designs/'+board['design_id']+'/files/'
    spec=request(url+'circuit')
    verify(board['pro'],spec)
    assert intent==request(url+'ir')
    active={DEVICES[p['value']][0]:p for p in intent['parts'] if p['value'] in DEVICES}
    assert set(roles)<=set(active)
    assert intent['speed_khz']==goal['speed_khz'] and intent['bus_pf']==goal['bus_pf']
    rails={r['net']:r['v'] for r in intent['rails']}
    assert goal['supply_v'] in rails.values()
    analog,=intent['inputs']
    assert (analog['low'],analog['high'])==(goal['input_min_v'],goal['input_max_v'])
    assert BITS[active['sample']['value']]>=goal.get('min_bits',0)
    signal=analog['net']
    if 'amplify' in roles:
        assert active['amplify']['pins'][2]==signal
        signal=active['amplify']['pins'][0]
        assert any(s.get('gain')==goal['gain'] for s in board['electrical']['channels'])
    assert signal in active['sample']['pins'][3:7]
    if 'temperature' in roles:
        assert len(set(board['electrical']['addresses'].values()))==2
    if 'output_v' in goal:
        assert rails[active['regulate']['pins'][4]]==goal['output_v']
    with ZipFile(BytesIO(request(url+'pro_project?download=1'))) as z:
        assert z.testzip() is None and {'.eprj3','.epcb2','.esch2'}<={Path(f).suffix for f in z.namelist()}


if __name__=='__main__':
    main(CASES,run)
