"""Real KiCad configurable design matrix and report-driven repair acceptance."""
import json
import importlib.util
from checks.eda_output import validation_dir
import unittest
from pathlib import Path

from eg_rag.design.tmp117 import normalize, load_rules
from eg_rag.design.workflow import run_design

ROOT=Path(__file__).resolve().parents[1]


@unittest.skipUnless(importlib.util.find_spec('kicad_sch_api'),'Run with .venv-eda for real CAD generation/repair')
class TMP117CADFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.output = validation_dir(ROOT,'tmp117-validation',cls.addClassCleanup)

    def setUp(self):self.rules=load_rules(ROOT/'vault/器件/TMP117设计规则.md')

    def build(self, arguments, fault=None):
        import uuid
        output=self.output/uuid.uuid4().hex
        output.mkdir(parents=True)
        request=output/'input.json'
        request.write_text(json.dumps({'rules':self.rules,'requirements':normalize(arguments,self.rules)}),encoding='utf-8')
        return run_design(ROOT,request,output,after_first_build=fault),output

    def test_real_parameter_matrix(self):
        cases=[{'supply_v':1.7,'temperature_max_c':70,'address':'0x48'},
               {'supply_v':1.8,'i2c_speed_hz':400000,'address':'0x49','alert_mode':'alert','alert_low_c':-5},
               {'supply_v':3.3,'i2c_speed_hz':400000,'address':'0x4a','alert_mode':'data_ready'},
               {'supply_v':5,'i2c_speed_hz':400000,'address':'0x4b','alert_mode':'therm','alert_active_low':False}]
        results=[]
        for args in cases:
            with self.subTest(args=args):
                result,output=self.build(args)
                self.assertTrue(result['passed'],(output,result));self.assertEqual(result['erc_violations'],[])
                self.assertEqual(result['repairs_applied'],0)
                results.append({'arguments':args,'passed':True,'directory':str(output)})
        (self.output/'matrix.json').write_text(json.dumps(results,indent=2),encoding='utf-8')

    def test_actual_wrong_net_and_missing_nc_are_repaired(self):
        import sexpdata as sx
        def fault(path):
            data=sx.loads(path.read_text(encoding='utf-8'))
            def head(e,name):return isinstance(e,list) and e and str(e[0])==name
            data=[e for e in data if not head(e,'no_connect')]
            label=next(e for e in data if head(e,'label') and e[1]=='SCL' and next(x for x in e if head(x,'at'))[1]==83.82)
            label[1]='SDA';path.write_text(sx.dumps(data),encoding='utf-8')
        result,output=self.build({'address':'0x49','i2c_speed_hz':400000},fault)
        self.assertTrue(result['passed'],(output,result));self.assertEqual(result['repairs_applied'],1)
        trace=json.loads((output/'reports/repair-history.json').read_text())
        self.assertEqual([a['passed'] for a in trace['attempts']],[False,True])
        self.assertTrue(trace['requirements_unchanged'])
        self.assertTrue(any(a['rule']=='RESTORE_INTENTIONAL_NC' for a in trace['attempts'][0]['repair']['actions']))

    def test_unsupported_value_corruption_stops_without_waiver(self):
        import sexpdata as sx
        def fault(path):
            data=sx.loads(path.read_text(encoding='utf-8'))
            for symbol in data:
                if not isinstance(symbol,list) or str(symbol[0])!='symbol':continue
                fields={e[1]:e for e in symbol if isinstance(e,list) and e and str(e[0])=='property'}
                if fields.get('Reference',[None,None,None])[2]=='R1':fields['Value'][2]='99999'
            path.write_text(sx.dumps(data),encoding='utf-8')
        result,output=self.build({},fault)
        self.assertFalse(result['passed']);self.assertEqual(result['erc_exclusions'],[])
        trace=json.loads((output/'reports/repair-history.json').read_text())
        self.assertEqual(trace['attempts'][0]['stop_reason'],'unsupported_finding')


if __name__=='__main__':unittest.main()
