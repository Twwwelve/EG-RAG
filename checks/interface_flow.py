"""Synthetic datasheets and connector checks, offline and device-independent."""
import json
import unittest

from eg_rag.agent.cad_capabilities import topology_family, check_topology_inputs
from eg_rag.design.electrical import evaluate, quantity, split_request, describe, external_conditions
from eg_rag.tools.engineering_retrieval import cover_models, supply_rows
from eg_rag.tools.electrical_limits import Limits


def hit(key, text='', **spec):
    return dict(id=key,text=text,page=7,document_hash='fixture',spec=spec)


def bound(param,unit,limits,section='Recommended Operating Conditions',conditions=''):
    return hit(param+conditions,parameter=param,unit=unit,limits=limits,section=section,conditions=conditions)


def supply(low='2',high='5'):
    return bound('VDD Supply voltage','V',{'min':low,'max':high})


class InterfaceChecks(unittest.TestCase):
    def test_multi_part_masthead_and_recommended_rows(self):
        rows = [dict(page=1,line=1,text='XX123, XX124\nFor use with YY234')]
        self.assertEqual(cover_models(rows),{'XX123','XX124'})
        candidates = [dict(id=n,heading='4.2 Recommended Operating Conditions',
            text='PARAMETER: VDD Supply voltage\nMIN 1.5 V\nMAX 3.6 V') for n in ('A','B')]
        meta = {'A':{'models':['XX123','XX124']},'B':{'models':['YY234']}}
        self.assertEqual(supply_rows('供电范围',['XX123','YY234'],candidates,meta),candidates)
        self.assertFalse(supply_rows('供电电流',['YY234'],candidates,meta))
        self.assertFalse(supply_rows('绝对最大供电电压',['XX123'],candidates,meta))

    def test_keep_external_conditions_only_for_a_referenced_board(self):
        turns = [dict(designs=[dict(family='ldo',external_request='下游 XX123')])]
        self.assertEqual(external_conditions('按上次重新生成',turns,'ldo'),'下游 XX123')
        self.assertEqual(external_conditions('按上次重新生成，下游 ZZ321',turns,'ldo'),'下游 ZZ321')
        self.assertFalse(external_conditions('重新生成',turns,'amplifier'))
        self.assertFalse(external_conditions('生成新的 LDO',turns,'ldo'))

    def test_multiple_models_and_nested_voltages(self):
        q = '生成同相放大器 PCB，供电 4.8 V，增益 2 倍，输入 0.2 V 到 2 V。外接 ZZ1234，供电 3.3 V'
        self.assertEqual(topology_family(q),'amplifier')
        args = dict(family='amplifier',supply_v=4.8,input_min_v=.2,input_max_v=2,gain=2)
        check_topology_inputs(q,args)
        with self.assertRaises(ValueError):
            check_topology_inputs(q,dict(args,supply_v=3.3))
        self.assertIn('ZZ1234',split_request(q)[1])

    def test_absolute_typical_unknown_and_conflict(self):
        absolute = bound('VDD Supply voltage','V',{'max':'12'},'Absolute Maximum Ratings')
        typical = bound('VDD Supply voltage','V',{'typical':'5'})
        wrong_unit = bound('VDD Supply voltage','mV',{'max':'12'})
        self.assertEqual(Limits([absolute,typical,wrong_unit],'U').supply(),(None,None))
        self.assertEqual(Limits([supply(),supply(high='4')],'U').supply(),(2,None))
        self.assertEqual(Limits([supply(),absolute],'U').supply(),(2,5))

    def test_quantity_unit_and_ambiguity(self):
        self.assertAlmostEqual(quantity('灌电流 700 μA','灌电流','mA|μA'),.7)
        self.assertEqual(quantity('时钟 0.4 MHz','时钟','MHz|kHz'),400)
        self.assertIsNone(quantity('VIL 0.2 V，VIL 0.6 V','VIL','V'))
        self.assertIsNone(quantity('VIL 0.2 mA','VIL','V'))

    def test_power_rail_and_summed_load(self):
        doc = Limits([bound('VIN Input voltage','V',dict(min='3',max='6')),
                      bound('IOUT Output current','mA',dict(max='120'))],'L')
        params = dict(supply_v=5,output_v=3.3,load_ma=40)
        def run(low,extra=''):
            return evaluate(doc,Limits([supply(low)],'S'),params,{}, {'J2.5':'OUT'},{},extra)
        self.assertEqual(run('3.3')['status'],'within_limits')
        self.assertEqual(run('3.5')['status'],'incompatible')
        over = run('2','额外负载 0.1 A')
        self.assertEqual(over['status'],'incompatible')
        self.assertIn('140 > 120 mA',describe(over))
        self.assertEqual(run('2','电流预算不确定')['status'],'unknown')

    def test_adc_rail_is_not_full_scale(self):
        doc = Limits([hit('source','Power Supply\nSupply Voltage VDD 2 — 6 V')],'A')
        adc = Limits([supply(),hit('span','Recommended Operating Conditions\nAbsolute input voltage GND VDD V')],'B')
        def run(text):
            return evaluate(doc,adc,dict(supply_v=5,input_min_v=.2,input_max_v=2,gain=2),
                            {'nominal_gain':2},{'J3.2':'OUT'},{},text)
        self.assertEqual(run('供电 3 V，满量程 5 V')['status'],'incompatible')
        self.assertEqual(run('供电 5 V，满量程 2 V')['status'],'incompatible')
        self.assertEqual(run('满量程 5 V')['status'],'unknown')
        self.assertEqual(run('供电 5 V，满量程 5 V')['status'],'within_limits')

    def test_condition_selection_and_reversed_levels(self):
        row = bound('VOL Output logic SDA','V',{'max':'0.35'},'Electrical Characteristics','VDD > 2 V, IOL = 2 mA')
        doc = Limits([row],'S')
        self.assertIsNone(doc.low_output(2))
        self.assertEqual(doc.low_output(3),(.35,2))
        self.assertEqual(doc.sources,json.loads(json.dumps(doc.sources)))
        check = evaluate(doc,Limits([],''),dict(supply_v=3,speed_khz=400,bus_pf=100),{},
                         {'J6.3':'SCL','J6.4':'SDA','R7.1':'SDA','R7.2':'VDD'},{'R7':'2200'},
                         '主控开漏 VIL 300 mV 灌电流 0.8 mA')
        self.assertEqual(check['status'],'incompatible')
        self.assertIn('板端 VOL 对主控 VIL',[c['name'] for c in check['checks'] if not c['passed']])
        self.assertIn('SCL 实际上拉网络',check['missing'])
