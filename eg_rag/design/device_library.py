"""Versioned generator qualifications. These bounds are not datasheet guarantees."""
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
import json


@dataclass(frozen=True)
class Device:
    part: str
    symbol: str
    footprint: str
    # Each entry is a physical pad, in numeric order: logical role, KiCad label, direction.
    pins: tuple
    source: str
    aliases: tuple = ()
    supply: tuple = ()
    input_floor: float = 0
    headroom: float = 0

    def __post_init__(self):
        roles = [role for role, _, _ in self.pins]
        if not roles or len(set(roles)) != len(roles) or not all(roles):
            raise ValueError('引脚功能缺失或重复。')
        if any(side not in ('left', 'right', 'up', 'down') for _, _, side in self.pins):
            raise ValueError('缺少引脚方向。')
        if self.supply and not (0 < self.supply[0] < self.supply[1] and self.source.startswith('https://')):
            raise ValueError('器件供电范围或来源无效。')

    @property
    def labels(self):
        return [label for _, label, _ in self.pins]

    @property
    def sides(self):
        return [side for _, _, side in self.pins]

    def connect(self, **nets):
        roles = [role for role, _, _ in self.pins]
        if set(roles) != set(nets) or not all(nets.values()):
            raise ValueError('连接与器件引脚功能不一致。')
        return [nets[role] for role in roles]


ACTIVE = {
    'amplifier': Device('MCP6001R', 'Amplifier_Operational:MCP6001R', 'Package_TO_SOT_SMD:SOT-23-5',
        (('out','','right'),('vdd','V+','up'),('plus','+','left'),('minus','-','left'),('gnd','V-','down')),
        'https://ww1.microchip.com/downloads/en/DeviceDoc/MCP6001-1R-1U-2-4-1-MHz-Low-Power-Op-Amp-DS20001733L.pdf',
        supply=(1.8, 5.5), input_floor=.1, headroom=.2),
    'ldo': Device('TLV75533PDBVR', 'Regulator_Linear:TLV75533PDBV', 'Package_TO_SOT_SMD:SOT-23-5',
        (('vin','IN','left'),('gnd','GND','down'),('enable','EN','left'),('nc','NC','right'),('out','OUT','right')),
        'https://www.ti.com/lit/ds/symlink/tlv755p.pdf', ('TLV755P','TLV75533PDBV'), (3.6, 5.5)),
    'i2c_temperature': Device('TMP102AIDRLR', 'Sensor_Temperature:TMP102xxDRL', 'Package_TO_SOT_SMD:SOT-563',
        (('scl','SCL','left'),('gnd','GND','down'),('alert','ALERT','right'),('address','ADD0','left'),
         ('vdd','V+','up'),('sda','SDA','left')),
        'https://www.ti.com/lit/ds/symlink/tmp102.pdf', ('TMP102',), (1.4, 3.6)),
}
# Validated symbol and pad bindings are library data. The planner uses roles only.
CONVERTERS = (
    Device('ADS1115IDGSR','Analog_ADC:ADS1115IDGS','Package_SO:TSSOP-10_3x3mm_P0.5mm',
           (('address','ADDR','right'),('alert','ALERT/RDY','right'),('gnd','GND','down'),
            *((f'ain{i}',f'AIN{i}','left') for i in range(4)),
            ('vdd','VDD','up'),('sda','SDA','right'),('scl','SCL','right')),
           'https://www.ti.com/lit/ds/symlink/ads1115.pdf',('ADS1115',),(2,5.5)),
)
REGULATORS = {
    3.3: ACTIVE['ldo'],
    3.0: replace(ACTIVE['ldo'],part='TLV75530PDBVR',symbol='Regulator_Linear:TLV75530PDBV',
                 aliases=('TLV755P','TLV75530PDBV'),supply=(3.3,5.5)),
}
MODULES = {'amplify':(ACTIVE['amplifier'],),'temperature':(ACTIVE['i2c_temperature'],),
           'sample':CONVERTERS,'regulate':tuple(REGULATORS.values())}
# Minimum copper gap qualified by the local two-layer process, indexed by footprint.
FINE_PITCH = {'Package_TO_SOT_SMD:SOT-563','Package_SO:TSSOP-10_3x3mm_P0.5mm'}


def board_clearance(parts):
    return .15 if any(p['footprint'] in FINE_PITCH for p in parts) else .2

PASSIVES = {
    kind: Device(kind, 'Device:'+kind, lib+'_0603_1608Metric',
                 (('a','','left'),('b','','right')), 'docs/signal-chain.md')
    for kind, lib in [('R','Resistor_SMD:R'), ('C','Capacitor_SMD:C')]
}


def qualification():
    devices = [ACTIVE['amplifier'], *PASSIVES.values()]
    data = json.dumps([asdict(d) for d in devices], sort_keys=True).encode()
    return dict(version=1, sha256=sha256(data).hexdigest(), part=devices[0].part,
                footprint=devices[0].footprint, source=devices[0].source,
                scope='生成器标称范围，理想电压源、高阻负载，未验证温度、容差或驱动能力')


def validate_binding(spec, family):
    """Reject a wrong package, pin map, supply connection or NC before running EDA."""
    device = ACTIVE['amplifier' if family == 'signal_chain' else family]
    parts = {p['ref']:p for p in spec['components']}
    for ref, part in parts.items():
        if ref == 'J1':
            continue
        card = device if ref == 'U1' else PASSIVES[ref[0]]
        if (part['symbol'] != card.symbol or part['footprint'] != card.footprint
                or part['pins'] != {str(i):v for i,v in enumerate(card.labels,1)}
                or ref == 'U1' and part['value'] != card.part):
            raise ValueError('型号、符号、封装或引脚不匹配 '+ref)
    required = dict(vdd='VDD', gnd='GND', vin='VIN', enable='VIN', scl='SCL', sda='SDA',
                    nc=None, alert=None, address='GND')
    if family == 'signal_chain':
        block = next(b for b in spec['blocks'] if b['kind']=='amplifier')
        required.update(out=block['output'], plus=block['input'],
                        minus=block['output'] if spec['requirements']['gain']==1 else 'FB')
    else:
        required.update(out='OUT', plus='VIN', minus='FB')
    for i, (role, _, _) in enumerate(device.pins,1):
        net = required[role]
        if f'U1.{i}' not in (spec['no_connect'] if net is None else spec['nets'].get(net,())):
            raise ValueError('器件引脚与预期网络不符 '+role)
