"""Device suffix, multi-device scope and conditional evidence regression."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from eg_rag.knowledge import Knowledge
from eg_rag.engineering_retrieval import constraints, accept
from retrieval_flow import Encoder, Ranker


class EngineeringFlow(unittest.TestCase):
    def test_suffix_multidevice_unknown_and_temperature_conditions(self):
        self.assertEqual(constraints('比较 LM358 和 LM358B', '')['models'],['LM358','LM358B'])
        row={'text':'| −55 °C 至 70 °C | 1.7 V |'}
        meta={'models':['TMP117']}
        self.assertFalse(accept(row,meta,constraints('TMP117 在150度供电',''))[0])
        self.assertTrue(accept(row,meta,constraints('TMP117 在70 °C供电',''))[0])
        self.assertTrue(accept(row,meta,constraints('比较 TMP117 在70 °C和150 °C',''))[0])
        self.assertFalse(accept({'text':'LM358B 1.2MHz'},{'models':['LM358B']},constraints('LM358 带宽',''))[0])
        self.assertTrue(accept({'text':'未录入封装'},{'models':['TMP117']},constraints('TMP117 WSON-6 引脚',''))[0])

    def test_adaptive_chain_context_mutation_and_small_rerank(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);(root/'vault').mkdir()
            (root/'vault/PART11.md').write_text('# PART11\n## 参数\ncapacitor 0.1uF',encoding='utf-8')
            (root/'vault/PART22.md').write_text('# PART22\nvoltage',encoding='utf-8')
            config=root/'config.json';config.write_text(json.dumps({'vault':'vault','database':'runtime/index.db'}))
            kb=Knowledge(config);kb.index()
            with patch('eg_rag.retrieval.encoder',return_value=Encoder()),patch('eg_rag.retrieval.reranker',return_value=Ranker()) as rerank:
                hits=kb.search('PART11 capacitor',strategy='adaptive')
                self.assertTrue(hits);self.assertTrue(all(h['path']=='PART11.md' for h in hits))
                self.assertEqual(hits[0]['retrieval']['reranked'],0);rerank.assert_not_called()
                self.assertEqual(kb.search('PART33 capacitor',strategy='adaptive'),[])
                hits=kb.search('比较 PART11 PART22',strategy='adaptive')
                self.assertEqual({h['path'] for h in hits},{'PART11.md','PART22.md'})
                self.assertLessEqual(hits[0]['retrieval']['reranked'],6)
                (root/'vault/PART11.md').unlink();kb.index()
                self.assertEqual(kb.search('PART11',strategy='adaptive'),[])

if __name__=='__main__':unittest.main()
