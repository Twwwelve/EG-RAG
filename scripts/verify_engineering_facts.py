"""Explicit opt-in live verification using isolated HTTP sessions and the public knowledge pack."""
import argparse
from copy import deepcopy
from io import BytesIO
import json
import math
import os
from pathlib import Path
import shutil
import sys
import time
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from checks.pcb_http_flow import web_client
from scripts.run_circuit_trace import transport
from eg_rag.integrations.llm import api_chat
from eg_rag.tools.knowledge import Knowledge
from eg_rag.design.m0 import compare_netlist
from eg_rag.agent.engineering_facts import verified_answer

CASES = [
    [
        "ldo",
        "生成 4.8 V 转 3.3 V 的 LDO 电路板，负载 60 mA，同时仿真输出电容压降，列出电源引脚连接和耗散功率。"
    ],
    [
        "i2c_temperature",
        "生成 I²C 温度传感器 PCB，供电 3.0 V，速率 400 kHz，总线电容 80 pF，同时仿真上升时间，列出上拉阻值和地址引脚连接。"
    ],
    [
        "amplifier",
        "生成同相放大器 PCB，供电 4.5 V，输入 0.15 V 到 1.1 V，增益 3 倍，同时仿真，列出反馈电阻、供电引脚和输出范围。"
    ]
]
EXPECTED = {'ldo':dict(supply_v=4.8,output_v=3.3,load_ma=60),
            'i2c_temperature':dict(supply_v=3,speed_khz=400,bus_pf=80),
            'amplifier':dict(supply_v=4.5,input_min_v=.15,input_max_v=1.1,gain=3)}


def independent_check(case, facts, measured, answer):
    """Fixed acceptance criteria for these experiments, independent of Agent formulas."""
    parts, nets = facts['components'],facts['nets']
    if case=='ldo':
        assert nets['U1.1']=='VIN' and nets['U1.2']=='GND' and nets['U1.5']=='OUT'
        assert parts['C2']=='2.2uF' and '90 mW' in answer
        assert math.isclose(measured['drop_mv'],60/2.2,rel_tol=.001)
    elif case=='i2c_temperature':
        assert nets['U1.4']=='GND' and nets['U1.6']=='SDA' and nets['U1.1']=='SCL'
        assert parts['R1']==parts['R2']=='3300' and '0x48' in answer
        assert math.isclose(measured['rise_ns'],math.log(7/3)*3300*1.05*.080,rel_tol=.001)
        assert measured['rise_ns']<=300
    else:
        assert nets['U1.2']=='VDD' and nets['U1.5']=='GND' and nets['U1.4']=='FB'
        assert parts['R1']=='10k' and parts['R2']=='20k'
        assert math.isclose(measured['gain'],1+20/10,rel_tol=.001)
        assert math.isclose(measured['output_max_v'],1.1*3,rel_tol=.001)
    assert all(f'`{pin}` 接 `{net}`' in answer for pin,net in nets.items()
               if pin.startswith('U') and net!='NC')


def fault_checks(board, knowledge):
    """Replay only, never send injected drafts to a provider or production monitor."""
    def check(record, draft):
        events=[]
        answer = verified_answer({'designs':[record]},draft,
                                 lambda kind,**data: events.append(data),knowledge)
        return answer,events[-1]['passed']
    normal,ok = check(board,'')
    assert ok
    for draft in ('U1.1 接 WRONG_NET','C1=912 mF','供电 -93 V，增益 87 倍','仿真偏差 509%'):
        answer,ok = check(board,draft)
        assert ok and answer==normal and draft not in answer
    for field,subfield in [('pin_networks','U1.1'),('component_values','C1'),('requirements','supply_v'),
                           ('simulation','netlist_sha256'),('fact_sources','netlist_sha256')]:
        changed=deepcopy(board)
        assert subfield in changed[field]
        changed[field][subfield]='invalid'
        assert not check(changed,'已通过')[1]
    stale=deepcopy(board)
    stale['evidence']=[]
    assert not check(stale,'已通过')[1]
    print('offline replay: 4 draft substitutions and 6 rejected receipts',flush=True)


def run_case(request, base, case, question):
    start = time.monotonic()
    job = request('/api/messages',{'session_id':case,'question':question})
    endpoint = '/api/jobs/'+job['job_id']
    events = request(endpoint+'/stream')
    job = request(endpoint)
    if job['status']!='completed':
        raise ValueError('incomplete job')
    result = job['result']
    run = request('/api/monitor/runs/'+result['run_id'])
    print(case,round(time.monotonic()-start,2),run['model_calls'],run['usage']['total_tokens'],
          run['tools'],run['retrieval_calls'],flush=True)
    for turn in run['circuit_trace']:
        for step in turn['steps']:
            print('retrieval',step['name'],step.get('dense_candidates'),step.get('reranked'),
                  step.get('fallback'),len(step.get('hits',[])),flush=True)
    assert events and result['answer']==request('/api/sessions/'+case)['messages'][-1]['content']
    board, = result['designs']
    print('board',board.get('status'),board.get('fact_sources',{}).get('manual',{}).get('status'),flush=True)
    assert board['status']=='verified' and board['family']==case
    assert board['requirements']==EXPECTED[case] and board['simulation']['passed']
    url = '/api/designs/'+board['design_id']+'/files/'
    bundle = request(url+'bundle?download=1')
    (base/(case+'.zip')).write_bytes(bundle)
    with ZipFile(BytesIO(bundle)) as z:
        assert z.testzip() is None
        read = lambda path:json.loads(z.read(path+'.json'))
        spec = read('circuit')
        xml = base/(case+'.xml')
        xml.write_bytes(z.read('netlist.xml'))
        assert compare_netlist(spec,xml)['passed']
        assert read('reports/pcb-netlist-comparison')['passed']
        assert not any(s['violations'] for s in read('reports/erc')['sheets'])
        drc = read('reports/drc')
        assert all(drc[k]==[] for k in ('violations','unconnected_items','schematic_parity'))
        facts = read('reports/engineering-facts')
        assert facts['manual']['status']=='matched'
        assert facts['manual']['source_id'] in run['answer']
        assert facts['requirements']==EXPECTED[case]
        assert read('reports/simulation')['measured']==board['simulation']['measured']
        independent_check(case,facts,board['simulation']['measured'],run['answer'])
    assert any(t.get('dense_candidates') for r in run['circuit_trace'] for t in r['steps'])
    assert any(c['stage']=='engineering' and c['passed'] for c in run['support_checks'])
    fault_checks(board,Knowledge(base/'fixture.json'))
    print('verified',case,board['simulation']['measured'],board['pcb']['tracks'],board['pcb']['vias'],flush=True)


def main(cases=CASES, runner=run_case):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live',action='store_true',required=True)
    parser.add_argument('--case',choices=[name for name,_ in cases])
    args = parser.parse_args()
    if not __debug__:
        raise RuntimeError('Run with assertions enabled')
    base = ROOT/'runtime/isolated-chain'/uuid4().hex[:12]
    base.mkdir(parents=True)
    print('isolated',base,flush=True)
    config = base/'fixture.json'
    remote = transport()
    def live(messages,config,**kwargs):
        return api_chat(messages,{**remote,**config,'api_base':remote['api_base'],'model':remote['model'],
                                  'api_base_env':'','model_env':''},**kwargs)
    config.write_text(json.dumps(dict(database='runtime/index.sqlite3',vault=str(ROOT/'knowledge-pack'),
        provider='deepseek',model=remote['model'],retrieval_strategy='adaptive',
        reasoning_effort=remote.get('reasoning_effort','high'))),encoding='utf8')
    for sub in ('embedding-local','reranker-local'):
        src = ROOT/'runtime/models'/sub
        for item in src.rglob('*'):
            if item.is_file() and item.suffix in ('.onnx','.json'):
                target = base/'runtime/models'/sub/item.relative_to(src)
                target.parent.mkdir(parents=True,exist_ok=True)
                if item.suffix=='.onnx':
                    os.link(item,target)
                else:
                    shutil.copyfile(item,target)
    Knowledge(config).index()
    failures = []
    with patch('eg_rag.api.service.api_chat',live), web_client(config) as request:
        assert request('/api/monitor')['summary']['runs']==0
        for case,question in cases:
            if args.case and args.case!=case:
                continue
            try:
                runner(request,base,case,question)
            except Exception as exc:
                import traceback
                print(case,type(exc).__name__,traceback.extract_tb(exc.__traceback__)[-1].lineno,flush=True)
                failures.append(case)
    if failures:
        sys.exit('Failed: '+', '.join(failures))


if __name__=='__main__':
    main()
