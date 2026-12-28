"""Electrical checks at verified board connectors. External devices are off-board."""
import json
import math
import re

from ..tools.electrical_limits import Limits, manual_rows
from ..tools.engineering_retrieval import models

# The boundary keeps a receiver's rail/frequency distinct from generator inputs.
BOUNDARY = re.compile(r'(?:外接|下游|外部接口|对端|接收端|接入主控|连接到主控|主控端|接至|输出接|输出连接|总线接|与主控相连|'
                      r'(?:连接到|直连|接到|接入)\s*(?:ADC|MCU|主控|[a-z]+\d+)|'
                      r'(?:^|[，,；;。\n])\s*(?:MCU|主控|上游电源|ADC端))',re.I)
UNITS = {'V':1,'mV':.001,'mA':1,'A':1000,'μA':.001,'uA':.001,
         'ns':1,'us':1000,'μs':1000,'kHz':1,'Hz':.001,'MHz':1000}


def split_request(text):
    # An explicit on-board receiver is a stage, not a peer at the connector.
    for match in BOUNDARY.finditer(text):
        receiver = text[match.start():]
        if re.match(r'(?:输出接|输出连接到?|接至|连接到|直连|接到|接入)\s*(?:板上|板载|同板)?\s*(?:ADC|模数转换)',receiver,re.I):
            if (re.search(r'同一?[张块板]|板载|同板|多器件|共板|板上',text,re.I)
                    and not re.search(r'板外|外置|外接|外部|下游|对端',text)):
                continue
        return text[:match.start()],receiver
    return text,''


def external_conditions(request, turns, family):
    """A referenced design keeps its interface; never silently mix unrelated boards."""
    peer = split_request(request)[1]
    if peer or not turns or not re.search('沿用|上次|刚才|上面|重新生成|这个方案|原方案',request):
        return peer
    previous = turns[-1]
    if len(previous.get('designs',[]))==1:
        old = previous['designs'][0]
        if old.get('family')==family:
            return old.get('external_request','')
    if family=='signal_chain' and previous.get('chain_plan'):
        return split_request(previous['question'])[1]
    return ''


def quantity(text, label, units):
    found = re.findall(r'(?:'+label+r')\s*(?:为|是|不超过|至少|=|≤|≥|:|：)?\s*'
                       r'(\d+(?:\.\d+)?)\s*('+units+r')(?![a-zA-Z])',text.replace('µ','μ'),re.I)
    scales = {k.casefold():v for k,v in UNITS.items()}
    values = {float(n)*scales[u.casefold()] for n,u in found}
    if len(values)==1 and all(math.isfinite(n) for n in values):
        return values.pop()
    return None


class Audit:
    def __init__(self):
        self.checks, self.missing = [], []

    def le(self, name, value, limit, unit):
        if value is None or limit is None:
            self.missing.append(name)
            return
        if not all(math.isfinite(v) for v in (value,limit)):
            raise ValueError('非有限电气参数')
        self.checks.append(dict(name=name,value=value,limit=limit,unit=unit,
                                passed=value<=limit or math.isclose(value,limit,rel_tol=1e-10)))

    def window(self,name,low,high,limits):
        self.le(name+'下限',limits[0],low,'V')
        self.le(name+'上限',high,limits[1],'V')

    def report(self, sources, nets):
        result = ('incompatible' if any(not c['passed'] for c in self.checks) else
                  'unknown' if self.missing or not self.checks else 'within_limits')
        return dict(status=result,checks=self.checks,missing=list(dict.fromkeys(self.missing)),
                    sources=sources,nets=nets)


def check_bus(a, doc, req, nets, components, peer):
    v, speed = req['supply_v'], req['speed_khz']
    a.window('板端供电',v,v,doc.supply())
    # Match only the explicit rail-referenced columns, with a common ground.
    hi = doc.expression('vih',r'VIH (?:Input logic high|High-level input voltage) ([\d.]+) (?:× )?\(?(?:V\+|VDD)\)? ([\d.]+) V','Electrical Characteristics')
    lo = doc.expression('vil',r'VIL (?:Input logic low|Low-level input voltage) (?:-?[\d.]+|GND) ([\d.]+) (?:× )?\(?(?:V\+|VDD)\)? V','Electrical Characteristics')
    low = doc.low_output(v)
    voltage = lambda field: quantity(peer,field,'mV|V')
    a.le('板端 VIH',hi[0]*v if hi else None,v,'V')
    a.le('板端输入上限',v,hi[1] if hi else None,'V')
    a.le('主控输入耐压',v,voltage('耐压|输入上限|最大输入电压'),'V')
    a.le('主控 VIH',voltage('VIH(?:min)?|高电平门限'),v,'V')
    a.le('主控 VOL 对板端 VIL',voltage('VOL(?:max)?'),lo[0]*v if lo else None,'V')
    a.le('板端 VOL 对主控 VIL',low[0] if low else None,voltage('VIL(?:max)?|低电平门限'),'V')
    if not re.search('开漏|open.drain',peer,re.I) or re.search('推挽|非开漏|不是开漏',peer):
        a.missing.append('主控开漏输出确认')
    if re.search('并联上拉|额外上拉|内部上拉',re.sub('无(?:并联|额外|内部)上拉','',peer)):
        a.missing.append('额外上拉的等效阻值与电源')
    mode = 'FAST MODE'
    def timing(name, field, column, unit='ns'):
        return doc.bound(name,'Timing Requirements',field,unit,column,mode)
    a.le('板端时钟频率',speed/1000,timing('clock',r'f\(SCL\) SCL operating frequency(?: V\+)?','max','MHz'),'MHz')
    a.le('主控时钟上限',speed,quantity(peer,'最高速率|时钟上限|最高频率|最高时钟','MHz|kHz|Hz'),'kHz')
    periods = []
    for level, cn in [('LOW','低'),('HIGH','高')]:
        minimum = timing(level,rf't\({level}\) SCL clock {level.lower()} period.*','min')
        actual = quantity(peer,rf't_?{level}|(?:SCL\s*)?{cn}(?:电平)?(?:周期|时间|宽度)','ns|us|μs')
        a.le('SCL '+cn+'电平最短时间',minimum,actual,'ns')
        periods.append(actual)
    if None not in periods:
        a.le('高低电平时间之和',sum(periods),1e6/speed,'ns')
    for net,signal in [('SDA','Data'),('SCL','Clock')]:
        pulls = [float(val) for ref,val in components.items() if ref.startswith('R') and
                 {nets.get(ref+'.1'),nets.get(ref+'.2')}=={'VDD',net}]
        if len(pulls)!=1 or pulls[0]<=0:
            a.missing.append(net+' 实际上拉网络')
            continue
        r = pulls[0]
        # Worst-case bound at zero low-level voltage and -5% resistor tolerance.
        sink = v*1000/(r*.95)
        a.le(net+' 主控灌电流',sink,quantity(peer,'灌电流(?:能力)?|IOL','mA|A|μA|uA'),'mA')
        if net=='SDA':
            a.le(net+' 板端灌电流',sink,low[1] if low else None,'mA')
        tr = .8473*r*1.05*req['bus_pf']/1000
        maximum = timing(net,rf'tR[DC] {signal} rise time See Figure [\d-]+','max')
        a.le(net+' 上升时间',tr,maximum,'ns')


def evaluate(board, other, req, calc, nets, components, peer):
    a = Audit()
    ports = {k:v for k,v in nets.items() if k.startswith('J')}
    v = req['supply_v']
    if {'SCL','SDA'}<=set(ports.values()):
        check_bus(a,board,req,nets,components,peer)
        if other.ref:
            a.missing.append('额外挂载器件的双向接口与地址')
    elif 'OUT' in ports.values() and 'output_v' in req:
        a.window('稳压器输入',v,v,board.supply(True))
        out = req['output_v']
        bounds = other.supply() if other.ref else (
            quantity(peer,'最低供电|供电下限','V|mV'),quantity(peer,'最高供电|供电上限|耐压','V|mV'))
        a.window('下游标称供电',out,out,bounds)
        if other.ref and re.search('供电上限|最高供电|耐压',peer):
            a.le('题设供电上限',out,quantity(peer,'供电上限|最高供电|耐压','V|mV'),'V')
        if other.ref and re.search('供电下限|最低供电',peer):
            a.le('题设供电下限',quantity(peer,'供电下限|最低供电','V|mV'),out,'V')
        total = req['load_ma']
        extra = quantity(peer,'额外负载|额外电流|另加负载','mA|A|μA|uA')
        if extra is not None:
            total += extra
            a.missing.append('额外负载需计入设计总电流和热预算后重新生成')
        elif re.search('额外|另加|峰值',peer):
            a.missing.append('附加或峰值电流')
        max_ma = board.bound('output_ma','Recommended Operating Conditions',
                             r'(?:IOUT )?Output current','mA','max')
        a.le('总负载电流',total,max_ma,'mA')
        if re.search('限流|电流预算|供电能力',peer):
            a.le('外部电流预算',total,quantity(peer,'限流|电流预算|供电能力','mA|A|μA|uA'),'mA')
    elif 'OUT' in ports.values() and 'gain' in req:
        bounds = board.expression('supply',r'Supply Voltage VDD ([\d.]+) [—-] ([\d.]+) V(?: Note \d+)?','Power Supply')
        a.window('放大器供电',v,v,bounds or (None,None))
        rail = quantity(peer,'供电|VDD|VCC','mV|V')
        if other.ref:
            a.window('接收器供电',rail,rail,other.supply())
            row = other.expression('analog',r'(?:V\(AINx\) )?Absolute input voltage GND VDD V',
                                   'Recommended Operating Conditions')
            limits = (0,rail) if row is not None else (None,None)
        else:
            limits = (quantity(peer,'输入下限','V|mV'),quantity(peer,'输入上限','V|mV'))
        gain = calc.get('nominal_gain',calc.get('gain'))
        ends = [calc.get('output_'+end+'_v',req['input_'+end+'_v']*gain if gain else None)
                for end in ('min','max')]
        a.window('模拟输入引脚',*ends,limits)
        if other.ref and re.search('输入上限|耐压',peer):
            a.le('题设输入上限',ends[1],quantity(peer,'输入上限|耐压','V|mV'),'V')
        if other.ref and '输入下限' in peer:
            a.le('题设输入下限',quantity(peer,'输入下限','V|mV'),ends[0],'V')
        if re.search('源阻抗|负载电流|输入电流|建立时间|采样率|驱动能力',peer):
            a.missing.append('模拟驱动能力与采样建立条件')
        if re.search('满量程|FSR',peer,re.I):
            a.le('单端满量程',ends[1],quantity(peer,'满量程|FSR','V|mV'),'V')
    else:
        a.missing.append('连接器接口类型')
    return a.report({board.ref:board.sources, **({other.ref:other.sources} if other.ref else {})}, ports)


def receiver(store, peer_name):
    from ..integrations.source_catalog import find_sources
    from .device_library import ACTIVE
    other = Limits([],peer_name)
    if peer_name:
        urls = {c.source for c in ACTIVE.values() if peer_name in (c.part,*c.aliases)}
        urls.update(s['url'] for s in find_sources(peer_name)['sources'] if s['url'].lower().endswith('.pdf'))
        if len(urls)==1:
            receipt = store._lookup('build_topology_project','read_url',url=urls.pop(),
                query=peer_name+' recommended operating conditions power supply absolute input voltage',limit=5)
            hits = receipt['evidence']
            if hits and any(peer_name in models(h['text']) for h in hits):
                other = Limits(manual_rows(store.knowledge,hits[0]),peer_name)
    return other


def inspect_interface(store, directory, record, anchor, peer, request):
    """Resolve peers by catalog metadata. Only the original user text defines external limits."""
    facts = json.loads((directory/'reports/engineering-facts.json').read_text(encoding='utf8'))
    target = sorted(models(peer))
    doc = Limits(manual_rows(store.knowledge,anchor),facts['components']['U1'])
    other = receiver(store,target[0] if target else '')
    report = evaluate(doc,other,facts['requirements'],facts['calculations'],facts['nets'],facts['components'],peer)
    used = {**doc.used,**other.used}
    if len(target)>1 and 'output_v' in facts['requirements'] and len(target)<=6:
        for c in report['checks']:
            if c['name'].startswith('下游'):
                c['name'] = other.ref+' '+c['name']
        for part in target[1:]:
            load = receiver(store,part)
            extra = Audit()
            out = facts['requirements']['output_v']
            extra.window(part+' 下游标称供电',out,out,load.supply())
            report['checks'].extend(extra.checks)
            report['missing'].extend(extra.missing)
            report['sources'][part] = load.sources
            used.update(load.used)
        if not re.search('总负载|负载共|合计|总电流',request):
            report['missing'].append('所有下游器件的总负载')
    elif len(target)>1:
        report['missing'].append('多个接口的逐个绑定')
    if target and not other.used:
        report['missing'].append('需逐个确认外接型号和适用手册')
    if re.search('全温|温区|高温|低温|热插拔|掉电|断电|上电顺序|反灌|负压|过冲|容差|纹波|±',request+peer):
        report['missing'].append('静态接口检查之外的工况')
    if any(float(n)!=25 for n in re.findall(r'(-?\d+(?:\.\d+)?)\s*(?:°C|℃)',request+peer,re.I)):
        report['missing'].append('指定温度下的电气参数')
    if facts['manual']['status']!='matched':
        report['missing'].append('板端引脚表')
    if any(not c['passed'] for c in report['checks']):
        report['status']='incompatible'
    elif report['missing']:
        report['status']='unknown'
    record['evidence'] = list({**{h['id']:h for h in record['evidence']},**used}.values())
    return report


def describe(report):
    status = report['status']
    title = {'within_limits':'已核对以下接口条件','unknown':'外接条件不足，暂缓交付',
             'incompatible':'电气条件不满足，已拦截交付'}[status]
    if report.get('scope')=='onboard':
        title=title.replace('外接','板内')
    rows = [title+'。ERC、DRC 仅反映已启用的 CAD 检查。']
    for c in report['checks']:
        rows.append(f"- {c['name']}　{c['value']:.6g} {'≤' if c['passed'] else '>'} {c['limit']:.6g} {c['unit']}　{'通过' if c['passed'] else '不满足'}")
    if report['missing']:
        rows.append('尚缺或待核实　'+'、'.join(report['missing'])+'。')
    for part,fields in report['sources'].items():
        refs = dict.fromkeys((v['page'],v['id']) for v in fields.values())
        if refs:
            rows.append(part+' 手册依据　'+' '.join(f'第{page}页 [{key}]' for page,key in refs))
    if report.get('scope')=='onboard':
        rows.append('以上器件在同一张板上。按标称条件核验，未覆盖外部主控、全部芯片最坏电流、全温、瞬态及整板仿真。')
        if report['addresses']:
            names={'sample':'ADC','temperature':'温度传感器'}
            rows.append('七位地址　'+'，'.join(names.get(k,k)+' '+v for k,v in report['addresses'].items()))
    else:
        rows.append('外设位于板外，主控限值或外部负载取自题设。按标称供电、共地核对，未覆盖全温、瞬态与容差。')
    if 'SDA' in report['nets'].values():
        rows.append('逻辑电平按 25 °C、单组上拉、忽略漏电估算，上拉电阻考虑 ±5%。')
    return '\n'.join(rows)
