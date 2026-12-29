"""Local ONNX semantic retrieval, persistent embeddings and reciprocal-rank fusion."""
import logging
import os
import sqlite3
import threading
from contextlib import closing
from functools import lru_cache
from pathlib import Path

STRATEGIES = ('bm25', 'vector', 'hybrid', 'hybrid_rerank')
LOCK = threading.RLock()


def load_optional(factory, name, cache):
    """Only handle unavailable native dependencies, not bad data or database errors."""
    try:
        return factory(name, cache)
    except (ImportError, OSError) as exc:
        if not isinstance(exc, ImportError) and getattr(exc, 'winerror', None) not in (126, 127, 193, 1114):
            raise
        logging.getLogger(__name__).warning("Native retrieval unavailable (%s), using fallback for %s",
                                            type(exc).__name__, name)
        return None


def fallback_metadata(requested, actual):
    return {'strategy':actual, 'requested_strategy':requested, 'fallback':'native_dependency_unavailable',
            'reranked':0}

@lru_cache(maxsize=4)
def encoder(name, cache):
    from ..integrations.onnx_runtime import prepare
    prepare()
    from fastembed import TextEmbedding
    local = Path(cache) / 'embedding-local'
    args = {'specific_model_path':str(local)} if name == 'sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2' and (local/'model_optimized.onnx').exists() else {}
    return TextEmbedding(model_name=name, cache_dir=cache, threads=4, **args)

@lru_cache(maxsize=2)
def reranker(name, cache):
    from ..integrations.onnx_runtime import prepare
    prepare()
    from fastembed.rerank.cross_encoder import TextCrossEncoder
    local = Path(cache) / 'reranker-local'
    if (local/'onnx/model_int8.onnx.parts').exists() and not (local/'onnx/model_int8.onnx').exists():
        raise ValueError('重排序模型正在准备，请等待权重下载和校验完成后再对比。当前混合检索可正常使用。')
    args = {'specific_model_path':str(local)} if name == 'BAAI/bge-reranker-v2-m3-int8' and (local/'onnx/model_int8.onnx').exists() else {}
    return TextCrossEncoder(model_name=name, cache_dir=cache, threads=4, **args)

def _available_commit():
    """Commit headroom on Windows, including the page file."""
    if os.name!='nt':
        return None
    import ctypes
    class MemoryStatus(ctypes.Structure):
        _fields_=[('length',ctypes.c_uint32),('load',ctypes.c_uint32),
                  ('physical',ctypes.c_uint64),('available',ctypes.c_uint64),
                  ('total_commit',ctypes.c_uint64),('free_commit',ctypes.c_uint64),
                  ('total_virtual',ctypes.c_uint64),('free_virtual',ctypes.c_uint64),
                  ('extended',ctypes.c_uint64)]
    status=MemoryStatus()
    status.length=ctypes.sizeof(status)
    if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return status.free_commit


def release_for_cad():
    """Drop idle model references under pressure. Active searches retain theirs."""
    free=_available_commit()
    if free is None or free>=3*1024**3:
        return False
    with LOCK:
        if not encoder.cache_info().currsize and not reranker.cache_info().currsize:
            return False
        encoder.cache_clear()
        reranker.cache_clear()
    import gc
    gc.collect()
    return True


def settings(kb):
    return {'embedding_model': kb.config.get('embedding_model', 'sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2'),
            'reranker_model': kb.config.get('reranker_model', 'BAAI/bge-reranker-v2-m3-int8'),
            'candidate_k': kb.config.get('retrieval_candidates', 20)}

def search(kb, query, limit, part, path, page, strategy):
    if strategy == 'adaptive':
        from .engineering_retrieval import search as engineering_search
        return engineering_search(kb, query, limit, part, path, page)
    from .engineering_retrieval import constraints, row_eligible
    filters = constraints(query, part)
    if strategy not in STRATEGIES:
        raise ValueError('未知检索策略。')
    opts = settings(kb)
    count = opts['candidate_k']
    if type(count) is not int or not limit <= count <= 100:
        count = max(limit, 20)
    cache = str(kb.config_directory / 'runtime/models')
    with LOCK, closing(kb.connect()) as db:
        rows = [dict(r) for r in db.execute('SELECT * FROM chunks ORDER BY id')]
        eligible = [r for r in rows if (path is None or r['path']==path) and (page is None or r['page']==page)
                    and row_eligible(r, filters)]
        if not eligible or not query.strip():
            return []
        model = load_optional(encoder, opts['embedding_model'], cache)
        if model is None:
            hits = kb.lexical_search(query, limit, part, path, page)
            for hit in hits:
                hit['retrieval'] = fallback_metadata(strategy, 'bm25')
            return hits
        import numpy as np
        degraded = False
        with closing(sqlite3.connect(kb.database.parent / 'vectors.sqlite3', timeout=60)) as vectors:
            vectors.execute('CREATE TABLE IF NOT EXISTS embeddings (model TEXT, id TEXT, vector BLOB, PRIMARY KEY(model,id))')
            stored = {r[0]: np.frombuffer(r[1], dtype=np.float32) for r in vectors.execute('SELECT id,vector FROM embeddings WHERE model=?', (opts['embedding_model'],))}
            missing = [r for r in rows if r['id'] not in stored]
            if missing:
                texts = [r['title']+'\n'+r['heading']+'\n'+r['text'] for r in missing]
                for row, vector in zip(missing, model.passage_embed(texts, batch_size=16)):
                    vector = np.asarray(vector, dtype=np.float32)
                    stored[row['id']] = vector
                    vectors.execute('INSERT OR REPLACE INTO embeddings VALUES (?,?,?)', (opts['embedding_model'], row['id'], vector.tobytes()))
                vectors.commit()
        q = np.asarray(next(model.query_embed(query)), dtype=np.float32)
        matrix = np.stack([stored[r['id']] for r in eligible])
        scores = matrix @ q / np.maximum(np.linalg.norm(matrix, axis=1)*np.linalg.norm(q), 1e-12)
        dense = [eligible[int(i)] for i in np.argsort(-scores, kind='stable')[:count]]
        if strategy == 'vector':
            chosen = dense[:limit]
        else:
            lexical = kb.lexical_search(query, min(count,20), part, path, page)
            ranks = {}
            by_id = {r['id']:r for r in eligible}
            for group in (lexical, dense):
                for rank, item in enumerate(group, 1):
                    ranks[item['id']] = ranks.get(item['id'],0) + 1/(60+rank)
            candidates = [by_id[i] for i in sorted(ranks, key=lambda i:(-ranks[i],i))[:count]]
            if strategy == 'hybrid_rerank':
                scorer = load_optional(reranker, opts['reranker_model'], cache)
                if scorer is None:
                    degraded = True
                else:
                    values = list(scorer.rerank(query, [r['title']+'\n'+r['heading']+'\n'+r['text'] for r in candidates], batch_size=4))
                    candidates = [r for _,r in sorted(zip(values,candidates), key=lambda pair:-float(pair[0]))]
            chosen = candidates[:limit]
        hits = [kb.evidence(db, r) for r in chosen]
        if degraded:
            for hit in hits:
                hit['retrieval'] = fallback_metadata(strategy, 'hybrid')
        return hits
