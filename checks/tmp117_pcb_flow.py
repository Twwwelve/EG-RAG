"""PCB intent validation, real routing and DRC fault detection."""
import copy
import json
import unittest
from pathlib import Path

from eg_rag.design.pcb import board_options, compare_board, build_board

ROOT=Path(__file__).resolve().parents[1]


class PCBContracts(unittest.TestCase):
    def test_options_reject_unsupported_geometry_and_invalid_numbers(self):
        for options in ({'width_mm':0},{'height_mm':20},{'width_mm':True},{'height_mm':float('nan')},{'layers':4}):
            with self.assertRaises(ValueError):board_options(options)
        self.assertEqual(board_options({}),{'width_mm':32,'height_mm':24})

    def test_independent_pad_comparison_rejects_reassigned_ground(self):
        root=ROOT/'runtime/pcb-prototype'
        if not (root/'reports/pcb-inventory.json').exists():self.skipTest('Run PCB smoke first')
        inventory=json.loads((root/'reports/pcb-inventory.json').read_text())
        self.assertTrue(compare_board(root/'netlist.xml',inventory)['passed'])
        wrong=copy.deepcopy(inventory)
        sensor=next(c for c in wrong['components'] if c['ref']=='U1')
        next(p for p in sensor['pads'] if p['number']=='2')['net']='/VDD'
        self.assertFalse(compare_board(root/'netlist.xml',wrong)['passed'])


if __name__=='__main__':unittest.main()
