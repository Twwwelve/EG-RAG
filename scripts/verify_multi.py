"""Run real same-board builds using the isolated web service and explicit --live opt-in."""
from pathlib import Path
import json
import sys
import time
from zipfile import ZipFile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from scripts.verify_engineering_facts import main
from eg_rag.design.m0 import compare_netlist
from eg_rag.design.pcb import compare_board

CASES = [
    ('logger','生成一张多器件 PCB，5 V 供电，板上同时测温和 ADC 单端采样，模拟输入 0.1 到 2.6 V，共用 I²C 400 kHz，总线电容 100 pF。自动选型并完成布线。'),
    ('front','生成同一块 PCB，供电 3.3 V，板上把 0.2 到 1.4 V 模拟输入同相放大，增益 2 倍，接 ADC 采样，I²C 100 kHz，总线电容 70 pF。自动选型和布线。'),
    ('sensor','请生成一张板载电源和测温的 PCB，供电 4.7 V，LDO 稳压到 3.0 V，I²C 400 kHz，总线电容 130 pF。器件自动选择。'),
    ('combined','生成同板多器件 PCB，供电 5 V，板上稳压到 3.3 V，模拟输入 0.2 到 0.9 V，同相放大增益 3 倍后连 ADC，并接入测温传感器，共用 I²C 400 kHz，总线电容 85 pF。'),
    ('impossible','生成多器件 PCB，供电 5 V，板上稳压到 3.3 V，测温传感器的 I²C 400 kHz，总线电容 400 pF。'),
]
EXPECTED={'logger':{'regulate','sample','temperature'},'front':{'amplify','sample'},
          'combined':{'regulate','amplify','sample','temperature'},'sensor':{'regulate','temperature'},
          'impossible':{'regulate','temperature'}}


def run(request,base,case,question):
    start=time.monotonic()
    job=request('/api/messages',dict(question=question,session_id=case))
    path='/api/jobs/'+job['job_id']
    events=request(path+'/stream')
    result=request(path)['result']
    report=request('/api/monitor/runs/'+result['run_id'])
    steps=[s for t in report['circuit_trace'] for s in t['steps']]
    dense=[s.get('dense_candidates') for s in steps]
    print(case,round(time.monotonic()-start,2),report['model_calls'],report['usage']['total_tokens'],dense,flush=True)
    assert events and result['answer']==request('/api/sessions/'+case)['messages'][-1]['content']
    board,=result['designs']
    revisions=board['revisions']
    print(board['status'],board['pcb'].get('tracks'),board['pcb'].get('vias'),
          [(s['cad_passed'],s['violations'],s['pullup']) for s in revisions],flush=True)
    assert sum(bool(n) for n in dense)>=len(EXPECTED[case])
    assert board['family']=='multi' and board['pcb']['passed'] and board['checks']['passed']
    if case=='impossible':
        assert board['status']=='failed' and board['electrical']['status']=='incompatible'
        assert not board['files'] and '拦截' in result['answer']
        return
    assert board['status']=='verified' and not result.get('delivery_error')
    assert board['electrical']['status']=='within_limits' and board['pcb']['tracks']>0
    if case!='front':
        assert len(revisions)>=2 and revisions[0]['violations'] and revisions[0]['cad_passed']
        assert revisions[0]['netlist_sha256']!=revisions[-1]['netlist_sha256']
    target=base/(case+'.zip')
    target.write_bytes(request('/api/designs/'+board['design_id']+'/files/bundle?download=1'))
    with ZipFile(target) as z:
        assert z.testzip() is None and len([n for n in z.namelist() if n.endswith('.kicad_pcb')])==1
        read=lambda n: json.loads(z.read(n+'.json'))
        spec=read('circuit')
        ports={p['role']:p['pins'] for p in spec['ports'].values()}
        assert set(ports)==EXPECTED[case] and len(board['fact_sources']['manuals'])==len(ports)
        xml=base/(case+'.xml')
        xml.write_bytes(z.read('netlist.xml'))
        assert compare_netlist(spec,xml)['passed']
        inventory=read('reports/pcb-inventory')
        assert compare_board(xml,inventory)['passed']
        assert len([c for c in inventory['components'] if c['ref'].startswith('U')])==len(ports)
        assert all(not s['violations'] for s in read('reports/erc')['sheets'])
        assert all(not read('reports/drc')[k] for k in ('violations','unconnected_items','schematic_parity'))
        assert read('reports/electrical')==board['electrical']
        nets=read('reports/engineering-facts')['nets']
        for role,pins in ports.items():
            assert nets[pins['gnd']]=='GND'
            assert nets[pins['out' if role=='regulate' else 'vdd']]=='VDD'
            if 'scl' in pins:
                assert nets[pins['scl']]=='SCL' and nets[pins['sda']]=='SDA'
        if 'amplify' in ports:
            assert nets[ports['sample']['ain0']]==nets[ports['amplify']['out']]=='BUFFER'
        if {'sample','temperature'}<=ports.keys():
            assert {nets[ports[r]['address']] for r in ('sample','temperature')}=={'VDD','GND'}
        assert board['calculations']['output_v']==(3 if case=='sensor' else 3.3)


if __name__=='__main__':
    main(CASES,run)
