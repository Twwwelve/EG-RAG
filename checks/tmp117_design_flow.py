"""Requirement boundaries, independent circuit checks and actual CAD repair."""
import copy
import json
import tempfile
import unittest
from pathlib import Path

from eg_rag.design.tmp117 import normalize, compile_circuit, validate_circuit, load_rules

ROOT=Path(__file__).resolve().parents[1]


class TMP117DesignFlow(unittest.TestCase):
    def setUp(self):self.rules=load_rules(ROOT/'vault/器件/TMP117设计规则.md')

    def test_temperature_bus_and_pullup_boundaries(self):
        self.assertEqual(normalize({'supply_v':1.7,'temperature_max_c':70},self.rules)['supply_v'],1.7)
        for args in ({'supply_v':1.7},{'supply_v':6},{'i2c_speed_hz':1000000},
                     {'address':'0x50'},{'i2c_speed_hz':True},{'bus_capacitance_pf':float('nan')},
                     {'supply_v':5.5,'i2c_speed_hz':400000,'bus_capacitance_pf':400},
                     {'alert_mode':'therm','alert_low_c':50,'alert_high_c':40}):
            with self.assertRaises(ValueError):normalize(args,self.rules)
        req=normalize({'i2c_speed_hz':400000},self.rules)
        self.assertLessEqual(.8473*req['pullup_ohms']*1.05*req['bus_capacitance_pf']*1e-12,300e-9)

    def test_address_alert_topology_and_firmware(self):
        for address,net in [('0x48','GND'),('0x49','VDD'),('0x4a','SDA'),('0x4b','SCL')]:
            req=normalize({'supply_v':1.8,'i2c_speed_hz':400000,'address':address,'alert_mode':'therm',
                           'alert_active_low':False,'alert_low_c':-5,'alert_high_c':40},self.rules)
            spec=compile_circuit(req,self.rules,ROOT)
            self.assertIn('U1.4',spec['nets'][net]);self.assertIn('U1.3',spec['nets']['ALERT'])
            self.assertNotIn('U1.3',spec['no_connect'])
            self.assertEqual(spec['firmware']['configuration_rmw']['set_bits'],'0x0018')
            self.assertTrue(validate_circuit(spec,req,self.rules)['passed'])
            corrupted=copy.deepcopy(spec);corrupted['nets'][net].remove('U1.4');corrupted['no_connect'].append('U1.4')
            self.assertFalse(validate_circuit(corrupted,req,self.rules)['passed'])
            corrupted=copy.deepcopy(spec);corrupted['firmware']['configuration_rmw']['set_bits']='0x0000'
            self.assertFalse(validate_circuit(corrupted,req,self.rules)['passed'])
        req=normalize({'alert_mode':'data_ready'},self.rules)
        self.assertEqual(compile_circuit(req,self.rules,ROOT)['firmware']['configuration_rmw']['set_bits'],'0x0004')

    def test_rules_changes_need_revalidation(self):
        original=(ROOT/'vault/器件/TMP117设计规则.md').read_text(encoding='utf-8')
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'rules.md';path.write_text(original.replace('400000','1000000'),encoding='utf-8')
            with self.assertRaises(ValueError):load_rules(path)


if __name__=='__main__':unittest.main()
