"""Device suffix, multi-device scope and conditional evidence regression."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from eg_rag.tools.knowledge import Knowledge
from eg_rag.tools.engineering_retrieval import constraints, accept
from retrieval_flow import Encoder, Ranker


class EngineeringFlow(unittest.TestCase):
    def test_each_ranker_contributes_to_final_order(self):
        """Contradict lexical and vector scores to detect bypassed ranking steps."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'notes').mkdir()
            (root/'notes/lexical.md').write_text('bypass bypass',encoding='utf8')
            (root/'notes/semantic.md').write_text('capacitor',encoding='utf8')
            fixture = root/'fixture.json'
            fixture.write_text(json.dumps({'vault':'notes','database':'runtime/index.db'}))
            kb = Knowledge(fixture)
            kb.index()
            self.assertEqual([h['path'] for h in kb.search('bypass',strategy='bm25')],['lexical.md'])
            with patch('eg_rag.tools.retrieval.encoder',return_value=Encoder()), \
                    patch('eg_rag.tools.retrieval.reranker',return_value=Ranker()) as rerank:
                simple = kb.search('bypass',strategy='adaptive')
                self.assertEqual([h['path'] for h in simple],['lexical.md','semantic.md'])
                rerank.assert_not_called()
                complex_hits = kb.search('compare bypass',strategy='adaptive')
                rerank.assert_called_once()
                self.assertEqual([h['path'] for h in complex_hits],['semantic.md','lexical.md'])
                self.assertEqual(complex_hits[0]['retrieval']['reranked'],2)

    def test_native_reranker_failure_preserves_fused_candidates(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'notes').mkdir()
            for part in ('PART11','PART22'):
                (root/'notes'/(part+'.md')).write_text(part+' capacitor', encoding='utf8')
            fixture = root/'fixture.json'
            fixture.write_text(json.dumps({'vault':'notes','database':'runtime/index.db'}))
            kb = Knowledge(fixture)
            kb.index()
            with patch('eg_rag.tools.retrieval.encoder',return_value=Encoder()), \
                    patch('eg_rag.tools.retrieval.reranker',side_effect=ImportError('DLL load failed')), \
                    self.assertLogs('eg_rag.tools.retrieval', level='WARNING'):
                for strategy in ('adaptive','hybrid_rerank'):
                    hits = kb.search('比较 PART11 PART22',strategy=strategy)
                    self.assertEqual({hit['path'] for hit in hits},{'PART11.md','PART22.md'})
                    self.assertTrue(all(h['retrieval']['strategy']=='hybrid' for h in hits))
                    self.assertTrue(all(h['retrieval']['reranked']==0 for h in hits))
            with patch('eg_rag.tools.retrieval.encoder',side_effect=PermissionError('cache')):
                with self.assertRaises(PermissionError):
                    kb.search('PART11',strategy='adaptive')

    def test_user_conditions_survive_chinese_boundaries_and_datasheet_notation(self):
        query = '核对2N3904的WSON-6封装在125℃的引脚'
        filters = constraints(query, '')
        self.assertEqual(filters['models'], ['2N3904'])
        self.assertEqual(filters['packages'], ['WSON6'])
        self.assertEqual(constraints('1N4148W-7-F与1N4148', '')['models'], ['1N4148', '1N4148W-7-F'])
        self.assertEqual(constraints('QFN32封装', '')['models'], [])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            vault = root / 'notes'
            vault.mkdir()
            for label, body in {
                'match':'2N3904的WSON-6封装\n| 工作温度 | −40 °C – 125 °C |',
                'wrong_package':'2N3904的SOT-23封装\n| 工作温度 | −40 °C – 125 °C |',
                'wrong_temp':'2N3904的WSON-6封装\n工作温度 −40°C—85°C',
                'wrong_part':'2N3904A的WSON-6封装\n| 工作温度 | -40~125℃ |',
            }.items():
                (vault / (label + '.md')).write_text(body, encoding='utf-8')
            cfg = root / 'fixture.json'
            cfg.write_text(json.dumps({'vault':'notes','database':'db.sqlite3'}))
            kb = Knowledge(cfg)
            kb.index()
            with patch('eg_rag.tools.retrieval.encoder', return_value=Encoder()), patch('eg_rag.tools.retrieval.reranker', return_value=Ranker()):
                for strategy in ('adaptive', 'bm25', 'vector', 'hybrid', 'hybrid_rerank'):
                    self.assertEqual([r['path'] for r in kb.search(query, strategy=strategy)], ['match.md'], strategy)
        for spelling in ('−40°C – −10°C', '-40--10℃', '–40 至 –10摄氏度'):
            row = {'text': '| ' + spelling + ' |'}
            self.assertTrue(accept(row, {'models':[]}, constraints('-20°C', ''))[0])
            self.assertFalse(accept(row, {'models':[]}, constraints('-60 至 -20℃', ''))[0])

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
            with patch('eg_rag.tools.retrieval.encoder',return_value=Encoder()),patch('eg_rag.tools.retrieval.reranker',return_value=Ranker()) as rerank:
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
