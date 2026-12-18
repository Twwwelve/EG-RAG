"""Independent contract, round-trip and real KiCad fault-injection checks."""
import copy
import importlib.util
import json
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from checks.eda_output import validation_dir

from eg_rag.design.m0 import compare_netlist, validate_spec
from eg_rag.integrations.kicad import KiCad

ROOT=Path(__file__).resolve().parents[1]
ARTIFACTS=ROOT/'artifacts/tmp117-m0'
SPEC=json.loads((ROOT/'designs/tmp117-m0/circuit.json').read_text(encoding='utf-8'))


class M0Flow(unittest.TestCase):
    def test_contract_rejects_unknown_duplicate_and_connected_nc(self):
        for mutate in (
            lambda s:s['nets']['GND'].append('U1.99'),
            lambda s:s['nets']['GND'].append('U1.5'),
            lambda s:s['no_connect'].append('U1.5'),
            lambda s:s['nets']['SCL'].remove('U1.1'),
        ):
            spec=copy.deepcopy(SPEC);mutate(spec)
            with self.assertRaises(ValueError):validate_spec(spec)

    @unittest.skipUnless((ARTIFACTS/'netlist.xml').exists(),'Build M0 artifacts first')
    def test_actual_round_trip_and_manifest(self):
        from eg_rag.integrations.kicad import digest
        self.assertTrue(compare_netlist(SPEC,ARTIFACTS/'netlist.xml')['passed'])
        manifest=json.loads((ARTIFACTS/'manifest.json').read_text(encoding='utf-8'))
        for relative,sha in manifest['artifacts'].items():
            self.assertEqual(digest(ARTIFACTS/relative),sha,relative)
        self.assertTrue(json.loads((ARTIFACTS/'reports/validation-summary.json').read_text())['passed'])

    @unittest.skipUnless((ARTIFACTS/'netlist.xml').exists(),'Build M0 artifacts first')
    def test_netlist_rejects_pin_and_value_corruption(self):
        import tempfile
        for mode in ('pin','value'):
            tree=ET.parse(ARTIFACTS/'netlist.xml')
            if mode=='pin':
                node=next(n for n in tree.findall('./nets/net/node') if n.attrib['ref']=='U1' and n.attrib['pin']=='1')
                node.set('pin','6')
            else:tree.find("./components/comp[@ref='R1']/value").text='500k'
            with tempfile.TemporaryDirectory() as directory:
                target=Path(directory)/'netlist.xml';tree.write(target)
                self.assertFalse(compare_netlist(SPEC,target)['passed'])

    @unittest.skipUnless(importlib.util.find_spec('sexpdata') and (ARTIFACTS/'tmp117_m0.kicad_sch').exists(),
                         'Use .venv-eda after building M0 for real CAD fault injection')
    def test_real_kicad_detects_open_alert_and_wrong_scl(self):
        import shutil
        import sexpdata
        adapter=KiCad(ROOT)
        # Fault artifacts stay outside the accepted design and its manifest.
        output=validation_dir(ROOT,'m0-negative-checks',self.addCleanup)
        original=sexpdata.loads((ARTIFACTS/'tmp117_m0.kicad_sch').read_text(encoding='utf-8'))
        def head(element,name):
            return isinstance(element,list) and element and str(element[0])==name
        results={}
        for fault in ('missing-alert-nc','wrong-scl-net'):
            directory=output/fault;directory.mkdir(exist_ok=True)
            for filename in ('sym-lib-table','fp-lib-table','tmp117_m0.kicad_pro'):
                shutil.copy2(ARTIFACTS/filename,directory/filename)
            data=copy.deepcopy(original)
            if fault=='missing-alert-nc':data=[e for e in data if not head(e,'no_connect')]
            else:
                # U1's SCL label only: a plausible electrically legal miswire.
                candidates=[e for e in data if head(e,'label') and e[1]=='SCL']
                target=next(e for e in candidates if next(x for x in e if head(x,'at'))[1]==83.82)
                target[1]='SDA'
            schematic=directory/'tmp117_m0.kicad_sch'
            schematic.write_text(sexpdata.dumps(data),encoding='utf-8')
            if fault=='missing-alert-nc':
                command=adapter.run(['sch','erc','--format','json','--severity-all','--exit-code-violations','-o',directory/'erc.json',schematic],directory,'erc-command')
                report=json.loads((directory/'erc.json').read_text(encoding='utf-8'))
                violations=[v for s in report['sheets'] for v in s['violations']]
                self.assertEqual(command['exit_code'],5)
                self.assertTrue(any(v['type']=='pin_not_connected' for v in violations))
                results[fault]={'detected':True,'erc_exit_code':5,'violation_count':len(violations)}
            else:
                command=adapter.run(['sch','export','netlist','--format','kicadxml','-o',directory/'netlist.xml',schematic],directory,'export-netlist')
                self.assertEqual(command['exit_code'],0)
                result=compare_netlist(SPEC,directory/'netlist.xml')
                self.assertFalse(result['passed'])
                results[fault]={'detected':True,'findings':result['findings']}
        (output/'summary.json').write_text(json.dumps(results,indent=2),encoding='utf-8')


if __name__=='__main__':unittest.main()
