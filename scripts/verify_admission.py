"""Exercise discovery, model planning and both CAD readbacks on an isolated server."""
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from scripts.verify_circuit_ir import run
from scripts.verify_engineering_facts import main
from eg_rag.design.circuit_ir import DEVICES, BITS, devices_for

CASES=[
    ('precision','我要把两路高阻信号同时接进记录仪。整板 3.3 V，两路模拟输入均为 0.24 到 1.26 V，各自用 OPA333AIDBVR 独立跟随，再接到同一颗至少 16 位 ADC 的两个通道。I²C 100 kHz，合计 58 pF。请在嘉立创专业版画好原理图和 PCB。'),
    ('dual_gain','做一块 5 V 供电的双通道模拟接口板，板上先稳压到 3.3 V，两路信号均为 0.3～1.25 V。用两颗 OPA330AIDBVR，第一路同相放大 2 倍，第二路单位增益跟随，两路输出引到排针给高阻仪器。请在嘉立创专业版完成原理图和 PCB。'),
    ('cold','主控的总线电平为 1.8 V。板子外部只给 5 V，请在板上稳压到 1.8 V，给两颗独立温度传感器供电，分别监测两个冷端，I²C 100 kHz，总电容 55 pF，两颗共用一条总线，地址你分配。请你选料，在嘉立创专业版完成原理图和 PCB。'),
]


def check(case,ir,board):
    added=board['admitted']
    assert added and not set(added)&set(DEVICES)
    devices=devices_for(added)
    for key,e in added.items():
        assert e['native']['code']==board['selection']['purchase'][key]['code']
        assert e['pins']['status']=='matched' and e['sources']['order']['hash']==e['pins']['document_hash']
        assert len(e['geometry']['pins'])==len(e['geometry']['pads'])==5
    def ports(role):
        return [dict(zip([pin[0] for pin in devices[p['value']][1].pins],p['pins']))
                for p in ir['parts'] if p['value'] in devices and devices[p['value']][0]==role]
    rails={r['net']:r['v'] for r in ir['rails']}
    io={n for p in ir['parts'] if p['ref'].startswith('J') for n in p['pins']}
    if case=='cold':
        reg,=ports('regulate')
        sensors=ports('temperature')
        assert len(sensors)==2 and set(board['electrical']['addresses'].values())=={'0x48','0x49'}
        assert rails[reg['vin']]==5 and rails[reg['out']]==1.8 and all(s['vdd']==reg['out'] for s in sensors)
        assert (ir['speed_khz'],ir['bus_pf'])==(100,55)
        return
    key='OPA333AIDBVR' if case=='precision' else 'OPA330AIDBVR'
    assert sum(p['value']==key for p in ir['parts'])==2
    amps=ports('amplify')
    assert len(amps)==2 and {a['plus'] for a in amps}=={v['net'] for v in ir['inputs']}
    assert len(ir['inputs'])==2 and all(rails[a['vdd']]==3.3 for a in amps)
    out={a['out'] for a in amps}
    assert len(out)==2
    if case=='precision':
        adc,=[p for p in ir['parts'] if p['value'] in BITS]
        assert BITS[adc['value']]>=16 and out<=set(adc['pins'][3:7])
        assert all(a['out']==a['minus'] for a in amps)
        assert (ir['speed_khz'],ir['bus_pf'])==(100,58)
    else:
        reg,=ports('regulate')
        assert rails[reg['vin']]==5 and rails[reg['out']]==3.3 and out<=io
        assert sorted(c['gain'] for c in board['electrical']['channels'] if 'gain' in c)==[1,2]


if __name__=='__main__':
    main(CASES,lambda *args:run(*args,validate_case=check,snapshots=False))
