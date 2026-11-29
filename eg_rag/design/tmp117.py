"""Evidence-locked TMP117 requirement compiler and independent electrical gates."""
import copy
import hashlib
import json
import math
import re
from pathlib import Path

from ..integrations.kicad import digest

ROOT=Path(__file__).resolve().parents[2]
CARD='器件/TMP117设计规则.md'
DEFAULTS={'supply_v':3.3,'i2c_speed_hz':100000,'package':'WSON-6 DRV','address':'0x48',
          'alert_mode':'disabled','alert_active_low':True,'alert_low_c':30,'alert_high_c':40,
          'bus_capacitance_pf':100,'temperature_min_c':-40,'temperature_max_c':85}


def load_rules(path):
    text=Path(path).read_text(encoding='utf-8')
    match=re.search(r'```json\s*(.*?)\s*```',text,re.S)
    if not match:raise ValueError('知识库缺少 TMP117 已核验机器规则。')
    return verify_rules(json.loads(match[1]))


def verify_rules(rules):
    lock=json.loads((ROOT/'designs/tmp117/rules.lock.json').read_text())
    canonical=json.dumps(rules,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()
    if hashlib.sha256(canonical).hexdigest()!=lock['facts_sha256']:
        raise ValueError('TMP117 设计规则已改变，需对照原厂手册重新核验，不能自动放行。')
    if digest(ROOT/rules['sources'][0]['local_snapshot'])!=lock['datasheet_sha256']:
        raise ValueError('TMP117 原厂手册快照与规则基线不一致。')
    return rules


def normalize(arguments, rules):
    if not isinstance(arguments,dict) or set(arguments)-set(DEFAULTS)-{'pullup_ohms'}:
        raise ValueError('TMP117 设计参数包含未知字段。')
    req={**DEFAULTS,**arguments}
    if 'alert_mode' not in arguments and {'alert_low_c','alert_high_c'}&set(arguments):req['alert_mode']='alert'
    for name in ('supply_v','bus_capacitance_pf','temperature_min_c','temperature_max_c','alert_low_c','alert_high_c'):
        if type(req[name]) not in (int,float) or not math.isfinite(req[name]):raise ValueError(name+' 必须是有限数值。')
    if req['package']!=rules['package']:raise ValueError('当前仅验证 WSON-6 DRV 封装。')
    low,high=req['temperature_min_c'],req['temperature_max_c']
    if not rules['temperature_min_c']<=low<=high<=rules['temperature_max_c']:raise ValueError('温度范围必须在 −55 至 150°C 内。')
    minimum=rules['supply_min_v_below_70c'] if high<=70 else rules['supply_min_v_full_range']
    if not minimum<=req['supply_v']<=rules['supply_max_v']:raise ValueError(f'该温度范围供电要求 {minimum}–5.5 V。')
    if type(req['i2c_speed_hz']) is not int or not rules['i2c_min_hz']<=req['i2c_speed_hz']<=rules['i2c_max_hz']:
        raise ValueError('TMP117 I²C 速率必须为 1000–400000 Hz。')
    if not isinstance(req['address'],str) or req['address'].lower() not in rules['addresses']:raise ValueError('七位地址仅支持 0x48、0x49、0x4A、0x4B。')
    req['address']=req['address'].lower()
    if req['alert_mode'] not in ('disabled','alert','therm','data_ready') or type(req['alert_active_low']) is not bool:raise ValueError('ALERT 模式或有效极性无效。')
    if req['alert_mode'] in ('alert','therm'):
        if not -55<=req['alert_low_c']<req['alert_high_c']<=150:raise ValueError('ALERT 下限须低于上限，且都在 −55 至 150°C。')
        if round(req['alert_low_c']*128)>=round(req['alert_high_c']*128):raise ValueError('阈值量化后上下限无法区分。')
    if not 0<req['bus_capacitance_pf']<=400:raise ValueError('本阶段总线电容必须为 0–400 pF（不含0）。')
    rise=rules['standard_rise_ns'] if req['i2c_speed_hz']<=100000 else rules['fast_rise_ns']
    rmin=(req['supply_v']-rules['vol_max_v'])/rules['iol_a']
    rmax=rise*1e-9/(rules['rise_rc_factor']*req['bus_capacitance_pf']*1e-12)
    tol=rules['resistor_tolerance'];minimum_nominal=rmin/(1-tol);maximum_nominal=rmax/(1+tol)
    candidates=[m*10**e for e in (1,2,3,4) for m in (10,11,12,13,15,16,18,20,22,24,27,30,33,36,39,43,47,51,56,62,68,75,82,91)]
    if 'pullup_ohms' in arguments:
        resistor=arguments['pullup_ohms']
        if type(resistor) not in (int,float) or not math.isfinite(resistor) or not minimum_nominal<=resistor<=maximum_nominal:raise ValueError('指定上拉电阻不能同时满足上升时间、灌电流和 ±5% 公差要求。')
    else:
        candidates=[r for r in candidates if minimum_nominal<=r<=maximum_nominal]
        if not candidates:raise ValueError('当前电压、速率和总线电容无法找到安全的无源上拉阻值；须改变条件或增加缓冲器。')
        resistor=min(candidates,key=lambda r:abs(math.log(r/rules['recommended_pullup_ohms'])))
    req['pullup_ohms']=resistor
    req['assumed_fields']=sorted(set(DEFAULTS)-set(arguments))
    return req


def compile_circuit(req, rules, root=ROOT):
    spec=json.loads((Path(root)/'designs/tmp117-m0/circuit.json').read_text(encoding='utf-8'))
    spec['scope']='TMP117 requirement-driven design; no functional or PCB validation'
    spec['requirements']=copy.deepcopy(req);spec['sources']=copy.deepcopy(rules['sources'])
    # New connections are derived from requirements, not patched into a fixed netlist.
    nets={'VDD':['U1.5','C1.1','R1.1','R2.1','J1.1'],'GND':['U1.2','C1.2','J1.2'],
          'SDA':['U1.6','R1.2','J1.3'],'SCL':['U1.1','R2.2','J1.4']}
    nets[rules['addresses'][req['address']]].append('U1.4')
    spec['no_connect']=[];spec['external_power_nets']=['VDD','GND']
    for part in spec['components']:
        if part['ref'] in ('R1','R2'):part['value']=str(req['pullup_ohms'])
        if part['ref']=='J1':
            part['value']='HOST_VDD_GND_SDA_SCL'
            if req['alert_mode']!='disabled':
                part.update(symbol='Connector_Generic:Conn_01x05',value='HOST_VDD_GND_SDA_SCL_ALERT',
                            footprint='Connector_PinHeader_2.54mm:PinHeader_1x05_P2.54mm_Vertical',
                            pins={str(i):f'Pin_{i}' for i in range(1,6)})
    if req['alert_mode']=='disabled':spec['no_connect']=['U1.3']
    else:
        resistor=copy.deepcopy(next(p for p in spec['components'] if p['ref']=='R1'))
        resistor.update(ref='R3',value='5000',position=[124.46,50.8]);spec['components'].append(resistor)
        nets['VDD'].append('R3.1');nets['ALERT']=['U1.3','R3.2','J1.5']
        # A lower supply uses the same explicitly checked ALERT sink-current limit.
        if (req['supply_v']-.4)/(5000*.95)>.003:raise ValueError('ALERT 上拉灌电流超限。')
    spec['nets']=nets
    bits=(0x10 if req['alert_mode']=='therm' else 0)|(0x08 if not req['alert_active_low'] else 0)|(0x04 if req['alert_mode']=='data_ready' else 0)
    spec['firmware']={'address_7bit':req['address'],'host_i2c_speed_hz':req['i2c_speed_hz'],
        'required':req['alert_mode']!='disabled','executed_on_hardware':False,'power_on_wait_ms':2,
        'configuration_rmw':{'register':'0x01','clear_mask':'0x001C','set_bits':f'0x{bits:04X}'},
        'limit_writes':[{'register':reg,'value':f'0x{round(req[key]*128)&0xffff:04X}','actual_c':round(req[key]*128)/128}
                        for reg,key in [('0x02','alert_high_c'),('0x03','alert_low_c')]] if req['alert_mode'] in ('alert','therm') else [],
        'instructions':['主机与总线上拉电平等于 VDD；开漏输出，ALERT 接主机输入。','上电等待至少 2ms，写温度阈值后对配置寄存器读改写，最后使能主机中断。','仅写易失寄存器，不解锁 EEPROM；上电需重新配置；硬件与时序未实测。']}
    spec['drawing_title']=f"TMP117 / {req['supply_v']:g} V / {req['i2c_speed_hz']/1000:g} kHz / {req['address']}"
    spec['drawing_notes']=f"ADD0 -> {rules['addresses'][req['address']]}; ALERT={req['alert_mode']}; pullups={req['pullup_ohms']:g} ohm\n100nF bypass; assumed Cbus={req['bus_capacitance_pf']:g}pF; host level=VDD\nExternal supply; thermal pad unsoldered; firmware settings must be applied by host.\nNo functional simulation / PCB. TI SNOSD82D Rev.D pp.4-7,21,27,29,33,35."
    return spec


def validate_circuit(spec, req, rules):
    """Check electrical intent separately from CAD generation/round-trip parity."""
    findings=[];nets=spec['nets'];parts={p['ref']:p for p in spec['components']}
    expected={'U1.5':'VDD','U1.2':'GND','U1.6':'SDA','U1.1':'SCL','U1.4':rules['addresses'][req['address']],
              'J1.1':'VDD','J1.2':'GND','J1.3':'SDA','J1.4':'SCL'}
    if req['alert_mode']!='disabled':expected['U1.3']='ALERT'
    for endpoint,net in expected.items():
        if endpoint not in nets.get(net,[]):findings.append({'rule':'REQUIREMENT_CONNECTION','endpoint':endpoint,'expected_net':net})
    for ref,net1,net2,value in [('C1','VDD','GND','100nF'),('R1','VDD','SDA',str(req['pullup_ohms'])),('R2','VDD','SCL',str(req['pullup_ohms']))]:
        if ref not in parts or parts[ref]['value']!=value or ref+'.1' not in nets.get(net1,[]) or ref+'.2' not in nets.get(net2,[]):
            findings.append({'rule':'PERIPHERAL_REQUIREMENT','ref':ref})
    if req['alert_mode']=='disabled' and 'U1.3' not in spec['no_connect']:findings.append({'rule':'UNUSED_ALERT_NC'})
    if req['alert_mode']!='disabled' and ('R3.1' not in nets['VDD'] or 'R3.2' not in nets.get('ALERT',[]) or 'J1.5' not in nets.get('ALERT',[])):
        findings.append({'rule':'ALERT_PULLUP_OR_HOST'})
    if req['alert_mode']!='disabled':
        try:
            alert_r=float(parts['R3']['value'])
            if not math.isfinite(alert_r) or alert_r<=0 or (req['supply_v']-.4)/(alert_r*.95)>.003:raise ValueError()
        except (KeyError,TypeError,ValueError):findings.append({'rule':'ALERT_PULLUP_VALUE'})
    firmware=spec.get('firmware',{})
    expected_bits={'disabled':0,'alert':0,'therm':16,'data_ready':4}[req['alert_mode']] | (0 if req['alert_active_low'] else 8)
    config=firmware.get('configuration_rmw',{})
    if firmware.get('address_7bit')!=req['address'] or config.get('clear_mask')!='0x001C' or config.get('set_bits')!=f'0x{expected_bits:04X}':
        findings.append({'rule':'FIRMWARE_CONFIGURATION'})
    limits={x['register']:x['value'] for x in firmware.get('limit_writes',[])}
    if req['alert_mode'] in ('alert','therm') and limits!={'0x02':f"0x{round(req['alert_high_c']*128)&0xffff:04X}",'0x03':f"0x{round(req['alert_low_c']*128)&0xffff:04X}"}:
        findings.append({'rule':'FIRMWARE_THRESHOLDS'})
    rise=rules['standard_rise_ns'] if req['i2c_speed_hz']<=100000 else rules['fast_rise_ns']
    r=req['pullup_ohms'];tol=rules['resistor_tolerance']
    calculations={'rise_time_worst_ns':.8473*r*(1+tol)*req['bus_capacitance_pf']*1e-3,
                  'rise_limit_ns':rise,'sink_current_worst_ma':(req['supply_v']-.4)/(r*(1-tol))*1000,'sink_limit_ma':3}
    if calculations['rise_time_worst_ns']>rise or calculations['sink_current_worst_ma']>3:findings.append({'rule':'PULLUP_LIMIT'})
    return {'passed':not findings,'findings':findings,'calculations':calculations}
