"""Source-derived device context and conservative engineering constraints."""
import hashlib
import json
import re

VERSION = 'engineering-v4'
DASHES = str.maketrans({'−': '-', '–': '-', '—': '-'})
MODEL = re.compile(r'(?<![a-z0-9])(?:[a-z]{2,}(?:\d{2,}|\d[a-z]+\d+)|(?:[123]N|2S[ABCDJK]|74[A-Z]{1,4})\d+)'
                   r'[a-z0-9]*(?:-[a-z0-9]+)*(?![a-z0-9])', re.I | re.ASCII)
PACKAGE = re.compile(r'(?<![a-z0-9])(?:WSON|SOT|SOIC|VSSOP|TSSOP|QFN|DFN|DIP|BGA)(?:[-‑– ]?\d+(?:-\d+)*)?(?![a-z0-9])', re.I | re.ASCII)
DEGREES = r'(?:°\s*C|℃|摄氏度|度|C(?![a-zA-Z]))'
NUMBER = r'[+\-]?\d+(?:\.\d+)?'
TEMP = re.compile(rf'({NUMBER})\s*{DEGREES}', re.I)
RANGE = re.compile(rf'({NUMBER})\s*(?:{DEGREES})?\s*(?:至|到|to|[~～–—-])\s*({NUMBER})\s*{DEGREES}', re.I)


def package_names(text):
    return {re.sub('[-‑– ]', '', m.group().upper()) for m in PACKAGE.finditer(text)}


def models(text):
    return {m.group().upper() for m in MODEL.finditer(PACKAGE.sub(' ', text))}


def cover_models(group):
    """A series title can omit the exact variants listed in the PDF masthead."""
    cover = next((r for r in group if r.get('page')==1 and r.get('line')==1),None)
    if not cover:
        return set()
    header = cover['text'].strip().partition('\n')[0].strip()
    parts = re.split(r'\s*[,、/]\s*',header)
    if 1<=len(parts)<=20 and all(MODEL.fullmatch(p) for p in parts):
        return models(header)
    return set()


def supply_rows(query, requested, eligible, metadata):
    """Reserve one relevant recommended row per requested part, not absolute ratings."""
    if (not requested or not re.search(r'供电|电源电压|supply (?:voltage|range)',query,re.I)
            or re.search(r'绝对最大|极限|absolute max|纹波|抑制|电流|功耗|current|psrr',query,re.I)):
        return []
    chosen = {}
    for row in eligible:
        if (not row['heading'].lower().endswith('recommended operating conditions')
                or not re.search(r'^PARAMETER: (?:(?:V\+|VDD|VS|VCC|VIN)\s+)?(?:supply voltage|power supply|input voltage)(?:$| \()',row['text'],re.I|re.M)
                or not re.search(r'^MIN [\d.]+ V\nMAX [\d.]+ V|^MIN [\d.]+ V\nNOMINAL [\d.]+ V\nMAX [\d.]+ V',row['text'],re.M)):
            continue
        for part in set(metadata[row['id']]['models']).intersection(requested):
            chosen.setdefault(part,row)
    return list({chosen[k]['id']:chosen[k] for k in sorted(chosen)}.values())


def prepare(db, rows):
    """Persist derived context without rewriting source chunks or citation IDs."""
    signature = hashlib.sha256((VERSION + '/cover1' + json.dumps([(r['id'],r['title'],r['heading']) for r in rows])).encode()).hexdigest()
    db.execute('CREATE TABLE IF NOT EXISTS engineering_context (id TEXT PRIMARY KEY, data TEXT)')
    db.execute('CREATE VIRTUAL TABLE IF NOT EXISTS engineering_fts USING fts5(id UNINDEXED, title, body)')
    old = db.execute("SELECT value FROM settings WHERE key='engineering_signature'").fetchone()
    if not old or old[0] != signature:
        from .knowledge import tokens
        docs = {}
        for row in rows:
            docs.setdefault(row['path'], []).append(row)
        db.execute('DELETE FROM engineering_context'); db.execute('DELETE FROM engineering_fts')
        for group in docs.values():
            identity = models(group[0]['title']) | models(group[0]['path'].split('/')[-1])
            identity.update(cover_models(group))
            # Source headings carrying identity can enrich pages that omit the device name.
            source = next((r['text'] for r in group if '来源' in r['heading']), '')[:1200]
            for row in group:
                meta = {'models':sorted(identity), 'path':row['path'], 'heading':row['heading']}
                context = f"器件 {' '.join(meta['models'])}\n{row['title']}\n{row['heading']}\n"
                # Keep source status/version as context; never generate missing parameters.
                provenance = '\n'.join(line for line in source.splitlines() if any(word in line for word in ('版本','状态','厂商','编号')))[:300]
                meta['context'] = context + row['text'] + '\n' + provenance
                db.execute('INSERT INTO engineering_context VALUES (?,?)',(row['id'],json.dumps(meta,ensure_ascii=False)))
                db.execute('INSERT INTO engineering_fts VALUES (?,?,?)',(row['id'],' '.join(tokens(context)), ' '.join(tokens(row['text']))))
        db.execute("INSERT OR REPLACE INTO settings VALUES ('engineering_signature',?)",(signature,))
        db.commit()
    return {r[0]:json.loads(r[1]) for r in db.execute('SELECT id,data FROM engineering_context')}


def constraints(query, part):
    requested = models(query) | models(part)
    if part and not models(part): requested.add(part.upper())
    normalized = query.translate(DASHES)
    ranges = [tuple(map(float, m.groups())) for m in RANGE.finditer(normalized)]
    temperatures = [float(m[1]) for m in TEMP.finditer(RANGE.sub(' ', normalized))]
    packages = package_names(query)
    complex_query = bool(re.search(r'比较|对比|选型|设计|权衡|补偿|冲突|差异|compare|difference|versus|\bvs\b|design|trade.?off',query,re.I)) or len(requested)>1
    return {'models':sorted(requested),'part':part.upper().strip(),'temperature_c':temperatures,'temperature_ranges':ranges,
            'packages':sorted(packages),'complex':complex_query}


def expand_query(query):
    aliases = [('供电电压','supply voltage'),('工作温度','operating temperature'),('增益带宽','gain bandwidth'),
               ('输出摆幅','output swing'),('输入共模','input common mode'),('去耦电容','bypass capacitor'),
               ('上拉电阻','pullup resistance'),('封装','package'),('引脚','pin')]
    extra=[]
    lower=query.lower()
    for chinese,english in aliases:
        if chinese in query: extra.append(english)
        if english in lower: extra.append(chinese)
    return query+' '+' '.join(extra)


def accept(row, meta, filters):
    from .knowledge import tokens
    available = set(meta['models']) | models(row['text'])
    part = filters.get('part')
    if part and part not in available:
        if part.lower() not in tokens(row['title'] + ' ' + row['text']):
            return False, []
        available.add(part)
    if filters['models'] and not (set(filters['models']) & available or any(m.lower() in tokens(row['text']) for m in filters['models'])):
        return False, []
    notes = []
    present = package_names(row['text'])
    if filters['packages']:
        # Only explicit competing packages justify exclusion; missing metadata stays visible.
        if present and not present.intersection(filters['packages']): return False, []
        if not present: notes.append('封装条件未在该片段确认')
    intervals=[]
    for line in row['text'].splitlines():
        if '|' in line or (re.search(r'工作温度|操作温度|operating temperature', line, re.I)
                           and not re.search(r'绝对最大|存储|贮存|absolute maximum|storage', line, re.I)):
            for match in RANGE.finditer(line.translate(DASHES)):
                intervals.append(tuple(map(float, match.groups())))
    requested_ranges = filters.get('temperature_ranges', [])
    if requested_ranges or filters['temperature_c']:
        # A comparison needs the union of evidence for each requested condition.
        requests = requested_ranges + [(t, t) for t in filters['temperature_c']]
        if intervals and not any(lo <= start <= end <= hi for start,end in requests for lo,hi in intervals):
            return False, []
        notes.append('温度范围需结合表格逐行核验' if intervals else '该片段未提供可解析的温度范围')
    return True, notes


def row_eligible(row, filters):
    # The legacy rankers also retrieve background notes for unqualified model-name
    # searches. Keep that behavior while enforcing explicit conditions and digit-led parts.
    if not (any(filters[key] for key in ('part', 'packages', 'temperature_c', 'temperature_ranges'))
            or any(part[0].isdigit() for part in filters['models'])):
        return True
    identity = models(row['title']) | models(row['path'].split('/')[-1])
    return accept(row, {'models': identity}, filters)[0]


def rerank_view(row, query, maximum=800):
    """Bound scoring cost; original evidence remains available in full."""
    text = row['text']
    if len(text)<=maximum: return row['heading']+'\n'+text
    from .knowledge import tokens
    terms = set(tokens(query))
    lines=text.splitlines(); scored=[]
    for i,line in enumerate(lines):
        scored.append((len(terms.intersection(tokens(line))),i))
    index=max(scored)[1] if scored else 0
    selected='\n'.join(lines[max(0,index-2):index+5])
    return row['heading']+'\n'+selected[:maximum]


def search(kb, query, limit, part='', path=None, page=None):
    import sqlite3
    import time
    from contextlib import closing
    from .retrieval import LOCK, encoder, reranker, settings, load_optional, fallback_metadata
    from .knowledge import tokens
    started = time.monotonic()
    filters = constraints(query,part)
    retrieval_query = expand_query(query)
    options = settings(kb)
    cache = str(kb.config_directory/'runtime/models')
    with LOCK, closing(kb.connect()) as db:
        rows = [dict(r) for r in db.execute('SELECT * FROM chunks ORDER BY id')]
        metadata = prepare(db,rows)
        eligible=[]; warnings={}
        for row in rows:
            if path is not None and row['path']!=path or page is not None and row['page']!=page: continue
            ok, notes = accept(row,metadata[row['id']],filters)
            if ok: eligible.append(row); warnings[row['id']]=notes
        if not eligible or not query.strip(): return []
        count=max(limit,20)
        model = load_optional(encoder, options['embedding_model'], cache)
        dense = []
        fallback = None
        if model is None:
            fallback = fallback_metadata('adaptive', 'engineering_bm25')
        else:
            import numpy as np
            key = options['embedding_model']+'/'+VERSION
            identities = {r['id']:hashlib.sha256(metadata[r['id']]['context'].encode()).hexdigest() for r in rows}
            with closing(sqlite3.connect(kb.database.parent/'vectors.sqlite3',timeout=60)) as vectors:
                vectors.execute('CREATE TABLE IF NOT EXISTS embeddings (model TEXT,id TEXT,vector BLOB,PRIMARY KEY(model,id))')
                stored={r[0]:np.frombuffer(r[1],dtype=np.float32) for r in vectors.execute('SELECT id,vector FROM embeddings WHERE model=?',(key,))}
                missing=[r for r in rows if identities[r['id']] not in stored]
                for row,vector in zip(missing,model.passage_embed([metadata[r['id']]['context'] for r in missing],batch_size=16)):
                    value=np.asarray(vector,dtype=np.float32); identity=identities[row['id']]
                    stored[identity]=value
                    vectors.execute('INSERT OR REPLACE INTO embeddings VALUES (?,?,?)',(key,identity,value.tobytes()))
                vectors.commit()
            q=np.asarray(next(model.query_embed(retrieval_query)),dtype=np.float32)
            matrix=np.stack([stored[identities[r['id']]] for r in eligible])
            scores=matrix@q/np.maximum(np.linalg.norm(matrix,axis=1)*np.linalg.norm(q),1e-12)
            dense=[eligible[int(i)] for i in np.argsort(-scores,kind='stable')[:count]]
        terms=list(dict.fromkeys(tokens(retrieval_query)))[:80]
        expression=' OR '.join('"'+w+'"' for w in terms)
        ranked=db.execute('SELECT id FROM engineering_fts WHERE engineering_fts MATCH ? ORDER BY bm25(engineering_fts,0,3,1),id',(expression,)) if terms else []
        by_id={r['id']:r for r in eligible}; lexical=[]
        for row in ranked:
            if row['id'] in by_id: lexical.append(by_id[row['id']])
            if len(lexical)>=count: break
        ranks={}
        for group in (lexical,dense):
            for rank,row in enumerate(group,1): ranks[row['id']]=ranks.get(row['id'],0)+1/(60+rank)
        candidates=[by_id[i] for i in sorted(ranks,key=lambda i:(-ranks[i],i))[:count]]
        reranked=0
        # In an open-ended circuit question, a precise lexical hit can have no dense
        # vote at all. Keep one such source visible in a multi-result response.
        if not filters['models'] and not filters['complex'] and limit >= 2 and lexical:
            first = lexical[0]
            if all(r['id'] != first['id'] for r in candidates[:limit]):
                candidates = [*candidates[:limit-1], first, *(r for r in candidates[limit-1:] if r['id'] != first['id'])]
        if filters['complex'] and candidates and model is not None:
            maximum=kb.config.get('adaptive_rerank_candidates',6)
            if type(maximum) is not int or not 2<=maximum<=12: maximum=6
            # Exact duplicates consume only one scoring slot.
            unique=[]; seen=set()
            for row in candidates:
                fingerprint=' '.join(row['text'].split())
                if fingerprint not in seen: unique.append(row); seen.add(fingerprint)
            pool=unique[:maximum]
            scorer=load_optional(reranker, options['reranker_model'],cache)
            if scorer is None:
                fallback = fallback_metadata('adaptive','hybrid')
            else:
                reranked=len(pool)
                values=list(scorer.rerank(query,[rerank_view(r,query) for r in pool],batch_size=4))
                candidates=[r for _,r in sorted(zip(values,pool),key=lambda pair:-float(pair[0]))]+unique[len(pool):]
        priority = supply_rows(query,filters['models'],eligible,metadata)
        reserved = {r['id'] for r in priority}
        candidates = priority + [r for r in candidates if r['id'] not in reserved]
        results=[]
        for row in candidates[:limit]:
            evidence=kb.evidence(db,row)
            evidence['device_context']={k:v for k,v in metadata[row['id']].items() if k!='context'}
            evidence['retrieval']={'strategy':'adaptive','filters':filters,'warnings':warnings[row['id']],
                                   'reserved_supply_row':row['id'] in reserved,
                                   'eligible_chunks':len(eligible),'reranked':reranked,
                                   'lexical_candidates':len(lexical),'dense_candidates':len(dense),
                                   'scoring_excerpt_chars':800 if reranked else None,
                                   'latency_ms':round((time.monotonic()-started)*1000,2)}
            if fallback:
                evidence['retrieval'].update(fallback)
            results.append(evidence)
        return results
