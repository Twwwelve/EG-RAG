"""Real schematic -> PCB matrix, relocation and broken-routing DRC acceptance."""
import importlib.util
import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path
from uuid import uuid4
from checks.eda_output import validation_dir

from eg_rag.design.tmp117 import load_rules, normalize
from eg_rag.design.workflow import run_design
from eg_rag.integrations.kicad import KiCad

ROOT=Path(__file__).resolve().parents[1]


@unittest.skipUnless(importlib.util.find_spec('kicad_sch_api') and (ROOT/'tools/freerouting/2.6.0/freerouting-cli.exe').exists(),
                     'Use .venv-eda and prepare the local PCB toolchain')
class PCBIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules=load_rules(ROOT/'vault/器件/TMP117设计规则.md')
        cls.results=[]
        cls.output = validation_dir(ROOT,'pcb-validation',cls.addClassCleanup)

    def generate(self,args,options):
        folder=self.output/uuid4().hex;folder.mkdir(parents=True)
        request=folder/'input.json';request.write_text(json.dumps({'requirements':normalize(args,self.rules),'rules':self.rules,'pcb':options}),encoding='utf-8')
        result=run_design(ROOT,request,folder)
        self.assertTrue(result['passed'],(folder,result))
        report=json.loads((folder/'reports/pcb-validation.json').read_text(encoding='utf-8'))
        self.assertTrue(report['passed']);self.assertEqual(report['unconnected_count'],0)
        self.assertEqual(report['drc_errors']+report['drc_warnings']+report['schematic_parity_count'],0)
        self.assertEqual(report['drc_exclusions'],[]);self.assertGreater(report['tracks'],0)
        self.assertLessEqual(report['bypass_pad_distance_mm'],2.5)
        self.assertTrue((folder/'pcb-top.svg').is_file());self.assertTrue((folder/'pcb-bottom.svg').is_file())
        self.results.append({'directory':str(folder),'requirements':args,'board':options,'report':report})
        (self.output/'matrix.json').write_text(json.dumps(self.results,indent=2),encoding='utf-8')
        return folder

    def test_real_matrix_and_relocation(self):
        profiles=[({'supply_v':1.7,'temperature_max_c':70,'address':'0x48'},{'width_mm':28,'height_mm':24}),
                  ({'supply_v':1.8,'i2c_speed_hz':400000,'address':'0x49','alert_mode':'therm'},{}),
                  ({'supply_v':5,'i2c_speed_hz':400000,'address':'0x4b','alert_mode':'data_ready'}, {'width_mm':40,'height_mm':28})]
        for arguments,options in profiles:
            with self.subTest(arguments=arguments):folder=self.generate(arguments,options)
        # A relocated project must resolve its own symbol/footprint libraries.
        relocated=self.output/('relocated-'+uuid4().hex)
        relocated.mkdir()
        for name in ('tmp117_m0.kicad_sch','tmp117_m0.kicad_pcb','tmp117_m0.kicad_pro','fp-lib-table','sym-lib-table'):
            shutil.copy2(folder/name,relocated/name)
        shutil.copytree(folder/'libraries',relocated/'libraries')
        adapter=KiCad(ROOT)
        result=adapter.run(['pcb','drc','--format','json','--severity-all','--exit-code-violations','--schematic-parity',
                            '-o',relocated/'drc.json',relocated/'tmp117_m0.kicad_pcb'],relocated,'drc-command')
        self.assertEqual(result['exit_code'],0,result)

    def test_deleted_routing_is_detected_as_unconnected(self):
        folder=self.generate({'address':'0x4a','alert_mode':'alert'}, {})
        python=ROOT/'tools/kicad/10.0/bin/python.exe'
        env={**os.environ,'PYTHONHOME':str(python.parent),'PYTHONPATH':'','PYTHONNOUSERSITE':'1'}
        code="import pcbnew as p,sys; b=p.LoadBoard(sys.argv[1]); [b.Remove(t) for t in list(b.GetTracks())]; p.SaveBoard(sys.argv[1],b)"
        target=folder/'tmp117_m0.kicad_pcb'
        result=subprocess.run([str(python),'-c',code,str(target)],env=env,capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)
        result=KiCad(ROOT).run(['pcb','drc','--format','json','--severity-all','--exit-code-violations','--schematic-parity',
                                 '-o',folder/'reports/drc-broken.json',target],folder/'reports','drc-broken-command')
        self.assertEqual(result['exit_code'],5)
        report=json.loads((folder/'reports/drc-broken.json').read_text(encoding='utf-8'))
        self.assertGreater(len(report['unconnected_items']),0)


if __name__=='__main__':unittest.main()
