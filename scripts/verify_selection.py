"""Opt-in isolated model / real library / real EDA checks."""
from pathlib import Path
import json
import sys
from zipfile import ZipFile
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from scripts.verify_engineering_facts import main
from eg_rag.design.m0 import compare_netlist
from eg_rag.design.pcb import compare_board
from eg_rag.integrations.lceda import check

CASES = [
    ('budget','做一张同板 PCB，5 V 供电，板上 ADC 至少 12 位，模拟输入 0.3 到 1.9 V，加测温传感器，I²C 400 kHz，总线电容 90 pF。成本优先，列出候选，生成嘉立创原理图和 PCB。'),
    ('precision','生成同一块 PCB，3.3 V 供电，模拟输入 0.12 到 0.82 V，同相放大增益 2 倍后接 ADC 采样，精度优先，I²C 100 kHz，总线电容 60 pF。'),
    ('battery','生成同板 PCB，供电 4.6 V，板上稳压、测温和 ADC 采样，ADC 至少 16 位，模拟输入 0.15 到 1.8 V，I²C 100 kHz，总线电容 75 pF。低功耗优先。'),
    ('margin','生成一张多器件 PCB，供电 4.9 V，板上稳压和 ADC 采样，模拟输入 0.25 到 3.05 V，I²C 400 kHz，总线电容 110 pF，余量优先。'),
]


def run(request,base,case,question):
    job=request('/api/messages',dict(question=question,session_id=case))
    path='/api/jobs/'+job['job_id']
    events=request(path+'/stream')
    result=request(path)['result']
    report=request('/api/monitor/runs/'+result['run_id'])
    dense=[s.get('dense_candidates',0) for t in report['circuit_trace'] for s in t['steps']]
    print(case,report['model_calls'],report['usage']['total_tokens'],dense,flush=True)
    assert events and result['answer']==request('/api/sessions/'+case)['messages'][-1]['content']
    board,=result['designs']
    assert board['status']=='verified' and board['electrical']['status']=='within_limits'
    assert board['checks']['passed'] and board['pcb']['passed'] and not result.get('delivery_error')
    assert sum(bool(n) for n in dense)>=2 and '首行为选中方案' in result['answer']
    target=base/(case+'.zip')
    target.write_bytes(request('/api/designs/'+board['design_id']+'/files/bundle?download=1'))
    with ZipFile(target) as z:
        assert z.testzip() is None
        read=lambda n: json.loads(z.read(n+'.json'))
        spec=read('circuit')
        xml=base/(case+'.xml')
        xml.write_bytes(z.read('netlist.xml'))
        assert compare_netlist(spec,xml)['passed']
        assert compare_board(xml,read('reports/pcb-inventory'))['passed']
        assert all(not s['violations'] for s in read('reports/erc')['sheets'])
        assert all(not read('reports/drc')[k] for k in ('violations','unconnected_items','schematic_parity'))
        check(read('LCEDA'),spec)
        source=request('/api/designs/'+board['design_id']+'/files/lceda?download=1')
        if isinstance(source,dict):
            assert source==read('LCEDA')
        else:
            assert json.loads(source)==read('LCEDA')
        (base/(case+'.json')).write_bytes(z.read('LCEDA.json'))
        choices=read('selection')['candidates']
        top=choices[0]
        print(case,len(choices),top,board['pcb']['tracks'],board['pcb']['vias'],flush=True)
        assert top['parts']==board['revisions'][-1]['modules'] and len(choices)>1
        metric={'budget':'cost_usd','precision':'gain_error_pct','battery':'pullups_mw','margin':'headroom_v'}[case]
        best=max if case=='margin' else min
        assert top[metric]==best(c[metric] for c in choices)
        if case=='battery':
            assert all(r['bits']>=16 for r in choices)


if __name__=='__main__':
    main(CASES,run)
