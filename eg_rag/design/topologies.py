"""Qualified low-frequency circuit families. Inputs use V, mA, pF and kHz."""
import math
from pathlib import Path

from .m0 import build, write_json
from .pcb import build_board

ROOT = Path(__file__).resolve().parents[2]
CARDS = {
    'amplifier': ('MCP6001R', 'Amplifier_Operational:MCP6001R', 'SOT-23-5',
                  ['', 'V+', '+', '-', 'V-'], ['right','up','left','left','down']),
    'ldo': ('TLV75533PDBVR', 'Regulator_Linear:TLV75533PDBV', 'SOT-23-5',
            ['IN','GND','EN','NC','OUT'], ['left','down','left','right','right']),
    'i2c_temperature': ('TMP102AIDRLR', 'Sensor_Temperature:TMP102xxDRL', 'SOT-563',
                        ['SCL','GND','ALERT','ADD0','V+','SDA'], ['left','down','right','left','up','left']),
}
URLS = {
    'amplifier':'https://ww1.microchip.com/downloads/en/DeviceDoc/MCP6001-1R-1U-2-4-1-MHz-Low-Power-Op-Amp-DS20001733L.pdf',
    'ldo':'https://www.ti.com/lit/ds/symlink/tlv755p.pdf',
    'i2c_temperature':'https://www.ti.com/lit/ds/symlink/tmp102.pdf',
}

URLS['signal_chain'] = URLS['amplifier']


def numbered(values):
    return {str(i):v for i,v in enumerate(values,1)}

def specification(family, **req):
    if family == 'signal_chain':
        from .signal_chain import compose
        return compose(req, CARDS['amplifier'], URLS[family])
    fields={'amplifier':{'gain','input_min_v','input_max_v'},'ldo':{'output_v','load_ma'},
            'i2c_temperature':{'speed_khz','bus_pf'}}
    if family not in CARDS or set(req)!=fields[family]|{'supply_v'}:
        raise ValueError('Missing or unsupported design constraints')
    if any(type(v) not in (int,float) or not math.isfinite(v) for v in req.values()):
        raise ValueError('Expected finite numeric requirements')
    v=req['supply_v']
    part,symbol,fp,pins,sides=CARDS[family]
    parts=[]; layout={}; nets={}; nc=[]
    def add(ref,sym,value,footprint,names,position,xy):
        parts.append(dict(ref=ref,symbol=sym,value=value,footprint=footprint,pins=numbered(names),position=position))
        layout[ref]=xy
    add('U1',symbol,part,'Package_TO_SOT_SMD:'+fp,pins,(101.6,76.2),(19,12))
    def passive(ref,value):
        cap=ref.startswith('C')
        sym,foot=('C','Capacitor_SMD:C') if cap else ('R','Resistor_SMD:R')
        pos,xy={'C1':((139.7,76.2),(23,12)), 'C2':((165.1,76.2),(15,12)),
                'R1':((55.88,60.96),(15,7)), 'R2':((76.2,60.96),(21,7))}[ref]
        add(ref,'Device:'+sym,value,foot+'_0603_1608Metric',['',''],pos,xy)
    if family=='amplifier':
        g=req['gain']
        if not (1.8<=v<=5.5 and g in (2,3,11) and .1<=req['input_min_v']<=req['input_max_v'] and g*req['input_max_v']<=v-.2):
            raise ValueError('Supported low-frequency high-impedance load: gain 2/3/11, input >=0.1 V and output margin >=0.2 V')
        passive('R1','10k'); passive('R2',f'{10*(g-1):g}k'); passive('C1','100nF')
        nets={'VIN':['U1.3'],'OUT':['U1.1','R2.1'],'FB':['U1.4','R1.1','R2.2'],'GND':['U1.5','C1.2','R1.2'],'VDD':['U1.2','C1.1']}
        header=['VDD','GND','VIN','OUT']; calc={'nominal_gain':g,'feedback_ohms':10000*(g-1)}
    elif family=='ldo':
        load=req['load_ma']; loss=(v-3.3)*load
        if not (3.6<=v<=5.5 and req['output_v']==3.3 and 0<load<=100 and loss<=180):
            raise ValueError('Supported fixed 3.3 V, input 3.6–5.5 V, load <=100 mA, dissipation <=180 mW')
        passive('C1','2.2uF'); passive('C2','2.2uF')
        nets={'VIN':['U1.1','U1.3','C1.1'],'GND':['U1.2','C1.2','C2.2'],'OUT':['U1.5','C2.1']}
        header=['VIN','GND','OUT'];nc=['U1.4'];calc={'load_loss_mw':loss,'headroom_v':v-3.3}
    else:
        speed=req['speed_khz']; cb=req['bus_pf']
        if not (1.4<=v<=3.6 and speed in (100,400) and 0<cb<=400):
            raise ValueError('Check TMP102 supply, speed and bus capacitance')
        lo=(v-.4)/.003; hi=(1000 if speed==100 else 300)*1000/(.8473*cb)
        opts=[r for r in (1000,1500,2200,3300,4700,5100,6800,10000) if r*.95>=lo and r*1.05<=hi]
        if not opts:raise ValueError('No qualified pull-up value')
        r=max(opts);passive('R1',str(r));passive('R2',str(r));passive('C1','100nF')
        nets={'VDD':['U1.5','C1.1','R1.1','R2.1'],'GND':['U1.2','U1.4','C1.2'],'SDA':['U1.6','R1.2'],'SCL':['U1.1','R2.2']}
        nc=['U1.3'];header=['VDD','GND','SDA','SCL'];calc={'pullup_ohms':r,'max_rise_ns':.8473*r*1.05*cb/1000,'address':'0x48'}
    count=len(header)
    add('J1',f'Connector_Generic:Conn_01x{count:02}','_'.join(header),f'Connector_PinHeader_2.54mm:PinHeader_1x{count:02}_P2.54mm_Vertical',
        [f'Pin_{i+1}' for i in range(count)],(38.1,106.68),(4,8))
    for i,n in enumerate(header,1):nets[n].append(f'J1.{i}')
    return dict(schema_version=1,name=part,requirements=req,components=parts,nets=nets,no_connect=nc,layout=layout,
                pin_sides=numbered(sides),external_power_nets=[header[0],'GND'],drawing_title=part+' / '+family,
                drawing_notes=str(calc),calculations=calc,sources=[{'url':URLS[family],'local_snapshot':'docs/topology-designs.md'}])

def run(directory, request):
    spec=specification(**request); path=directory/'design-input.json';write_json(path,spec)
    result=build(ROOT,path,directory)
    if result['passed']:
        try:
            result['pcb']=build_board(ROOT,directory,{})
        except (ValueError, OSError) as exc:
            result['pcb']={'passed':False, 'stage_error':str(exc)}
        result['passed']=result['pcb']['passed']
    return result

if __name__=='__main__':
    import sys,json,time
    directory=Path(sys.argv[1]);start=time.monotonic()
    result=run(directory,json.loads((directory/'request.json').read_text(encoding='utf8')))
    result['elapsed_seconds']=round(time.monotonic()-start,2)
    write_json(directory/'result.json',result)
    sys.exit(0 if result['passed'] else 1)
