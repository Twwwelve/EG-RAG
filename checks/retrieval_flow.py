"""Deterministic retrieval integration checks, with no model downloads."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import numpy as np
from eg_rag.tools.knowledge import Knowledge

class Encoder:
    def passage_embed(self, texts, **kwargs):
        return (np.array([1.,0.]) if 'capacitor' in t else np.array([0.,1.]) for t in texts)
    def query_embed(self, query):
        yield np.array([1.,0.])

class Ranker:
    def rerank(self, query, texts, **kwargs):
        return [10 if 'capacitor' in t else 0 for t in texts]

class RetrievalFlow(unittest.TestCase):
    def test_cache_filters_mutations_and_reranking(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); (root/'vault').mkdir()
            (root/'vault/PART1.md').write_text('# PART1\ncapacitor',encoding='utf-8')
            (root/'vault/PART2.md').write_text('# PART2\nvoltage',encoding='utf-8')
            (root/'config.json').write_text(json.dumps({'vault':'vault','database':'runtime/k.db'}))
            kb=Knowledge(root/'config.json');kb.index()
            with patch('eg_rag.tools.retrieval.encoder',return_value=Encoder()), patch('eg_rag.tools.retrieval.reranker',return_value=Ranker()):
                for strategy in ('vector','hybrid','hybrid_rerank'):
                    self.assertEqual(kb.search('capacitor',strategy=strategy)[0]['path'],'PART1.md')
                    self.assertTrue(all(h['path']=='PART2.md' for h in kb.search('capacitor',part='PART2',strategy=strategy)))
                    self.assertEqual(kb.search('capacitor',part='PART3',strategy=strategy),[])
                (root/'vault/PART1.md').unlink();kb.index()
                self.assertTrue(all(h['path']=='PART2.md' for h in kb.search('capacitor',strategy='vector')))
                with self.assertRaises(ValueError):kb.search('a',strategy='unknown')

if __name__=='__main__':unittest.main()
