"""Offline candidate ranking, fail-closed qualification and schematic transport checks."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from eg_rag.design.board_planner import select
from eg_rag.design.catalog import extract, scan
from eg_rag.design.topologies import specification
from eg_rag.integrations.lceda import render, check, export


BASE='生成同板 PCB，5 V 供电，板上 ADC 和测温，模拟输入 0.1 到 2.1 V，I²C 400 kHz，总线电容 90 pF。'


def sample(part,bits,error):
    return dict(role='sample',part=part,symbol='Analog_ADC:'+part,aliases=[],
                supply=[2,5.5],bits=bits,gain_error_pct=error,power_mw=.6,
                source='https://www.ti.com/lit/ds/symlink/example.pdf')


def fixture():
    devices=[sample('AZ9012',12,.4),sample('AZ9016',16,.1)]
    for v,part in [(2.8,'RX9028'),(3.3,'RX9033')]:
        devices.append(dict(role='regulate',part=part,symbol='Regulator_Linear:'+part,
                            aliases=[],supply=[v+.3,5.5],output_v=v,
                            source='https://www.ti.com/lit/ds/symlink/example.pdf'))
    return dict(items=devices,quotes=dict(parts={d['part']:{'unit':p}
                   for d,p in zip(devices,[1.2,2,.3,.2])}))


class CatalogFlow(unittest.TestCase):
    def test_same_request_different_priority(self):
        report={}
        cheapest=select(BASE+'成本优先',fixture(),report)
        self.assertEqual(len(report['candidates']),4)
        self.assertEqual(cheapest['modules']['sample'],'AZ9012')
        self.assertEqual(cheapest['rail'],3.3)
        self.assertEqual(select(BASE+'精度优先',fixture())['modules']['sample'],'AZ9016')
        self.assertEqual(select(BASE+'低功耗优先',fixture())['rail'],2.8)
        self.assertEqual(select(BASE+'余量优先',fixture())['rail'],3.3)
        self.assertEqual(select(BASE+'用 AZ9016，成本优先',fixture())['modules']['sample'],'AZ9016')

    def test_hard_constraints_win(self):
        plan=select(BASE.replace('2.1 V','3.1 V')+'ADC 至少 16 位，低功耗优先。',fixture())
        self.assertEqual(plan['rail'],3.3)
        self.assertEqual(plan['modules']['sample'],'AZ9016')
        for text in [BASE+'ADC 至少 20 位',BASE+'分辨率至少 12 位，ADC 16 位',BASE+'预算 3 美元']:
            with self.assertRaises(ValueError):
                select(text,fixture())
        with self.assertRaises(ValueError):
            select(BASE,dict(items=[]))

    def test_price_not_inferred_from_missing_bids(self):
        c=fixture()
        del c['quotes']['parts']['AZ9012']
        self.assertEqual(select(BASE+'成本优先',c)['modules']['sample'],'AZ9016')
        c['quotes']['parts']={}
        with self.assertRaises(ValueError):
            select(BASE+'成本优先',c)

    def test_local_footprint_must_cover_all_pins(self):
        with tempfile.TemporaryDirectory() as d:
            home=Path(d)
            (home/'symbols').mkdir()
            fp=home/'footprints/Package_SO.pretty/TSSOP-10_3x3mm_P0.5mm.kicad_mod'
            fp.parent.mkdir(parents=True)
            fp.write_text('(pad "1" smd rect)',encoding='utf8')
            (home/'symbols/Analog_ADC.kicad_sym').write_text('',encoding='utf8')
            with patch('eg_rag.design.catalog.symbols') as library:
                library.return_value={'AZ9012':({'Footprint':'Package_SO:TSSOP-10_3x3mm_P0.5mm',
                        'Datasheet':'https://www.ti.com/lit/ds/symlink/example.pdf','Description':'I2C'},
                        '',[(v,str(i)) for i,v in enumerate(
                            ['ADDR','ALERT/RDY','GND','AIN0','AIN1','AIN2','AIN3','VDD','SDA','SCL'],1)])}
                self.assertEqual(list(scan('sample',home)),[])
                fp.write_text('\n'.join(f'(pad "{i}" smd rect)' for i in range(1,11)),encoding='utf8')
                self.assertEqual(len(list(scan('sample',home))),1)

    def test_no_loose_match_for_order_codes(self):
        with self.assertRaisesRegex(ValueError,'order'):
            extract({'key':'AZ9012DGS'},[dict(text='AZ9012DGSR.A Active Production VSSOP (DGS) | 10 1000')],[])

    def test_editable_source_and_reversed_net_detection(self):
        spec=specification(**select(BASE))
        doc=render(spec)
        check(doc,spec)
        with tempfile.TemporaryDirectory() as d:
            export(spec,Path(d))
            self.assertEqual(doc,json.loads((Path(d)/'LCEDA.json').read_text('utf8')))
            self.assertIn('createNew:true',(Path(d)/'LCEDA-create.js').read_text('utf8'))
        doc['shape']=[s.replace('~SCL~','~SDA~') if s.startswith('N~') else s for s in doc['shape']]
        with self.assertRaises(ValueError):
            check(doc,spec)
