"""Public-pack and cloud discovery regressions without credentials or model calls."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from eg_rag.agent import ask
from eg_rag.tools.knowledge import Knowledge
from eg_rag.tools import execute_tool, tools_for_turn


class SourceCatalogFlow(unittest.TestCase):
    @patch('eg_rag.integrations.manufacturer.links')
    def test_exact_manufacturer_part(self, links):
        args = {'query': 'temperature scale', 'part': 'LM35'}
        url = 'https://www.ti.com/lit/gpn/LM35'
        links.return_value = ('LM350', [('LM350 datasheet', url)])
        self.assertEqual(execute_tool(None, 'search_manufacturer', args)['sources'], [])
        links.return_value = ('LM35', [('LM35 datasheet', url)])
        self.assertEqual(execute_tool(None, 'search_manufacturer', args)['sources'][0]['url'], url)

    def test_known_parts_unknown_suffix_and_reference_design(self):
        names = {tool['function']['name'] for tool in tools_for_turn({'_engineering': True})}
        self.assertIn('find_cloud_sources', names)
        for query, want in [('INA219', 'ina219.pdf'), ('ADS1115', 'ads1115.pdf'),
                            ('SN74LVC1G17', 'sn74lvc1g17.pdf'), ('土壤湿度', 'cn0398.pdf')]:
            sources = execute_tool(None, 'find_cloud_sources', {'query': query})['sources']
            self.assertTrue(sources[0]['url'].endswith(want))
            self.assertNotIn('id', sources[0])
        self.assertEqual(execute_tool(None, 'find_cloud_sources', {'query': 'ADS1115XYZ'})['sources'], [])

    def test_unspecified_part_selects_by_function(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root/'notes').mkdir()
            config = root/'fixture.json'
            config.write_text(json.dumps({'vault':'notes', 'database':'index.sqlite3'}))
            kb = Knowledge(config)
            kb.install_circuit_notes()
            for query, want in [('测直流负载电流，如何选择电流检测器件和分流电阻？', 'INA219'),
                                ('慢边沿数字输入，如何选择施密特触发器件？', 'SN74LVC1G17')]:
                def client(messages, settings):
                    self.assertNotIn('build_tmp117', str(tools_for_turn(settings)))
                    self.assertIn(want, messages[-1]['content'])
                    if settings.get('_claim_support'):
                        return {'content':'{"checks":[{"block":1,"verdict":"conditional","answer":"请核对候选器件的输出类型。","quotes":[{"id":1,"line":1}]}]}'}
                    return {'content': '已获得候选资料。'}
                hits = ask(kb, query, chat=client)['evidence']
                self.assertIn(want, hits[0]['title'])

            # A long manual can contribute many ranked pages for the same selection question.
            pages = kb.search('ADS1115', part='ADS1115', limit=1)
            other = kb.search('INA219', part='INA219', limit=1)
            ranked = [dict(pages[0], id=f'page{i}') for i in range(6)] + other
            with patch.object(kb, 'search', return_value=ranked):
                result = ask(kb, '如何选择电流检测器件？', chat=lambda *_: {'content':'已取得候选。'})
            self.assertEqual([h['path'] for h in result['evidence'][:2]], [pages[0]['path'], other[0]['path']])
