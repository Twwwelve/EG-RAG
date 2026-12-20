"""Project facts are published only from a checked CAD export, never from chat text."""
import json
from xml.etree import ElementTree

from ..integrations.kicad import digest
from .m0 import compare_netlist, validate_spec


def bind_project(directory, record, spec, proof):
    xml = directory/'netlist.xml'
    validate_spec(spec)
    checks = record['checks']
    if not (checks.get('passed') and checks.get('netlist_passed') and xml.is_file()
            and compare_netlist(spec,xml)['passed']):
        raise ValueError('回读网表与设计连接或元件参数不一致，停止交付。')
    tree = ElementTree.parse(xml)
    values = {c.get('ref'):c.findtext('value') for c in tree.findall('./components/comp')
              if not c.get('ref').startswith('#')}
    connections = {}
    for net in tree.findall('./nets/net'):
        for node in net.findall('node'):
            pin = node.get('ref')+'.'+node.get('pin')
            if not pin.startswith('#'):
                if pin in connections:
                    raise ValueError('引脚重复出现在回读网表中。')
                connections[pin] = net.get('name').removeprefix('/')
    connections.update({pin:'NC' for pin in spec['no_connect']})
    facts = dict(netlist_sha256=digest(xml), manual=proof, components=values, nets=connections,
                 requirements=spec['requirements'], calculations=spec.get('calculations',{}))
    (directory/'reports/engineering-facts.json').write_text(
        json.dumps(facts,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf8')
    record.update(component_values=values, calculations=facts['calculations'],
                  pin_networks={k:v for k,v in connections.items() if k.startswith(('U','J'))},
                  fact_sources={'netlist_sha256':facts['netlist_sha256'],'manual':proof})
