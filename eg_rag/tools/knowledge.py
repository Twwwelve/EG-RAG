"""Index source files and retrieve evidence with stable, content-based IDs."""

import hashlib
import json
import re
import sqlite3
from pathlib import Path

from ..config.settings import BUNDLED_SOURCE_MANIFEST, KNOWLEDGE_PACK, Configuration, effective_model


def tokens(text):
    words = re.findall(r"[a-z0-9_]+|[\u3400-\u9fff]+", text.lower())
    result = []
    for word in words:
        if re.fullmatch(r"[\u3400-\u9fff]+", word):
            result.extend(word[i:i + 2] for i in range(max(1, len(word) - 1)))
        else:
            result.append(word)
    return result


class Knowledge:
    def __init__(self, config_path, overrides=None):
        settings = Configuration(config_path)
        self.config = settings.read()
        if overrides:
            self.config.update(overrides)
        self.config=effective_model(self.config)
        self.config_directory = settings.path.parent
        self.vault = (self.config_directory / self.config["vault"]).resolve()
        self.database = (self.config_directory / self.config["database"]).resolve()
        self.excluded = set(self.config.get("exclude_dirs", []))

    def connect(self):
        self.database.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.database, timeout=30)
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS documents (path TEXT PRIMARY KEY, hash TEXT);
            CREATE TABLE IF NOT EXISTS remote_sources (path TEXT PRIMARY KEY, metadata TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS chunks (
                id TEXT PRIMARY KEY, path TEXT, title TEXT, heading TEXT,
                page INTEGER, line INTEGER, text TEXT
            );
            CREATE TABLE IF NOT EXISTS datasheet_index (
                path TEXT PRIMARY KEY, hash TEXT NOT NULL, version INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS datasheet_rows (
                id TEXT PRIMARY KEY, path TEXT NOT NULL, record TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS datasheet_rows_path ON datasheet_rows(path);
            CREATE VIRTUAL TABLE IF NOT EXISTS search_index USING fts5(
                id UNINDEXED, path UNINDEXED, title, body
            );
        """)
        previous = db.execute("SELECT value FROM settings WHERE key='vault'").fetchone()
        if previous and previous[0] != str(self.vault):
            db.close()
            raise ValueError("数据库属于另一个 vault，请为新 vault 配置独立的 database 路径。")
        db.execute("INSERT OR IGNORE INTO settings VALUES ('vault', ?)", (str(self.vault),))
        db.commit()
        return db

    def install_circuit_notes(self):
        """Copy public starter notes into Obsidian, preserving existing user edits."""
        from shutil import copyfileobj
        notes = sorted(KNOWLEDGE_PACK.glob('*.md'))
        if not notes or not self.vault.is_dir():
            raise ValueError('公共电路知识包或 Obsidian vault 不存在。')
        folder = self.vault / '电路参考'
        if not folder.resolve().is_relative_to(self.vault):
            raise ValueError('电路参考目录超出 vault。')
        folder.mkdir(exist_ok=True)
        added, existing = [], []
        for note in notes:
            destination = folder / note.name
            try:
                with note.open('rb') as src, destination.open('xb') as dst:
                    copyfileobj(src, dst)
            except FileExistsError:
                existing.append(note.name)
            else:
                added.append(note.name)
        return {'added': added, 'existing': existing, 'index': self.index()}

    def segments(self, path, spec_rows=None):
        if path.suffix.lower() == ".pdf":
            try:
                from ..integrations.onnx_runtime import pdf_module
                pymupdf = pdf_module()
            except ImportError as exc:
                raise ValueError("发现 PDF。请先运行 python -m pip install -r requirements/pdf.txt") from exc
            with pymupdf.open(path) as pdf:
                for number, page in enumerate(pdf, 1):
                    content = page.get_text(sort=True).strip()
                    if not content:
                        raise ValueError(f"PDF 第 {number} 页没有可提取文字，需要 OCR 或人工补录：{path.name}")
                    if spec_rows is not None:
                        from ..integrations.datasheets import page_specs
                        spec_rows.extend(page_specs(page, content))
                    yield f"PDF 第 {number} 页", number, 1, content
            return
        heading = path.stem
        block = []
        start = 1
        for line_number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
            if re.match(r"^#{1,6}\s+", line):
                if block:
                    yield heading, None, start, "\n".join(block)
                heading = line.lstrip("# ")
                block = [line]
                start = line_number
            else:
                block.append(line)
        if block:
            yield heading, None, start, "\n".join(block)

    def chunks(self, path, digest, spec_rows=None):
        relative = path.relative_to(self.vault).as_posix()
        ordinal = 0
        for heading, page, start, content in self.segments(path, spec_rows):
            # Line-based windows retain source positions. Tables remain plain text.
            lines = content.splitlines()
            offset = 0
            while offset < len(lines):
                end = offset
                length = 0
                while end < len(lines) and (length < 1800 or end == offset):
                    length += len(lines[end]) + 1
                    end += 1
                body = "\n".join(lines[offset:end]).strip()
                if body:
                    identity = f"{relative}\n{digest}\n{ordinal}"
                    chunk_id = hashlib.sha256(identity.encode()).hexdigest()[:24]
                    yield (chunk_id, relative, path.stem, heading, page, start + offset, body)
                    ordinal += 1
                if end == len(lines):
                    break
                offset = max(offset + 1, end - 2)

    @staticmethod
    def index_datasheet(db, key, digest, title, records):
        from ..integrations.datasheets import VERSION, evidence_text
        db.execute('DELETE FROM datasheet_rows WHERE path=?', (key,))
        for record in records:
            locator = f"{record['page']}:{record['table']}:{record['row']}"
            # Existing single-group IDs remain valid in saved conversations.
            group = f":{record['group']}" if 'group' in record else ''
            identity = f'{key}\n{digest}\nspec:1:{locator}{group}'
            chunk_id = hashlib.sha256(identity.encode()).hexdigest()[:24]
            text = evidence_text(record)
            db.execute('INSERT INTO chunks VALUES (?,?,?,?,?,?,?)',
                       (chunk_id, key, title, record['section'], record['page'], record['row'], text))
            db.execute('INSERT INTO search_index VALUES (?,?,?,?)',
                       (chunk_id, key, ' '.join(tokens(title)), ' '.join(tokens(text))))
            db.execute('INSERT INTO datasheet_rows VALUES (?,?,?)',
                       (chunk_id, key, json.dumps(record, ensure_ascii=False)))
        db.execute('INSERT OR REPLACE INTO datasheet_index VALUES (?,?,?)', (key, digest, VERSION))

    def index(self):
        from ..integrations.datasheets import VERSION
        if not self.vault.is_dir():
            raise ValueError(f"vault 目录不存在：{self.vault}")
        db = self.connect()
        changed = 0
        seen = set()
        try:
            with db:
                for path in sorted(self.vault.rglob("*")):
                    relative = path.relative_to(self.vault)
                    if any(part in self.excluded or part.startswith(".") for part in relative.parts):
                        continue
                    if not path.is_file() or path.suffix.lower() not in {".md", ".pdf"}:
                        continue
                    if not path.resolve().is_relative_to(self.vault):
                        raise ValueError(f"资料链接指向 vault 外部：{relative}")
                    key = relative.as_posix()
                    seen.add(key)
                    digest = hashlib.sha256(path.read_bytes()).hexdigest()
                    old = db.execute("SELECT hash FROM documents WHERE path=?", (key,)).fetchone()
                    is_pdf = path.suffix.lower() == '.pdf'
                    parsed = not is_pdf or db.execute(
                        'SELECT 1 FROM datasheet_index WHERE path=? AND hash=? AND version=?', (key, digest, VERSION)
                    ).fetchone()
                    if old and old[0] == digest and parsed:
                        continue
                    records = [] if is_pdf else None
                    chunks = list(self.chunks(path, digest, records))
                    db.execute("DELETE FROM chunks WHERE path=?", (key,))
                    db.execute("DELETE FROM search_index WHERE path=?", (key,))
                    for chunk in chunks:
                        db.execute("INSERT INTO chunks VALUES (?,?,?,?,?,?,?)", chunk)
                        db.execute("INSERT INTO search_index VALUES (?,?,?,?)", (
                            chunk[0], key, " ".join(tokens(chunk[2])),
                            " ".join(tokens(chunk[3] + " " + chunk[6]))))
                    db.execute("INSERT OR REPLACE INTO documents VALUES (?,?)", (key, digest))
                    if is_pdf:
                        self.index_datasheet(db, key, digest, path.stem, records)
                    changed += 1
                remote = {r[0] for r in db.execute("SELECT path FROM remote_sources")}
                deleted = {r[0] for r in db.execute("SELECT path FROM documents")} - seen - remote
                for key in deleted:
                    db.execute("DELETE FROM chunks WHERE path=?", (key,))
                    db.execute("DELETE FROM search_index WHERE path=?", (key,))
                    db.execute("DELETE FROM documents WHERE path=?", (key,))
                    db.execute('DELETE FROM datasheet_rows WHERE path=?', (key,))
                    db.execute('DELETE FROM datasheet_index WHERE path=?', (key,))
                count = db.execute("SELECT count(*) FROM chunks").fetchone()[0]
            return {"documents": len(seen) + len(remote), "updated": changed, "deleted": len(deleted), "chunks": count}
        finally:
            db.close()

    def search(self, query, limit=5, part="", path=None, page=None, strategy=None):
        self.validate_search(query, limit, part, path, page)
        if re.fullmatch(r'\d+\.\d+',query.strip()):return self.lexical_search(query,limit,part,path,page)
        strategy = strategy or self.config.get('retrieval_strategy', 'bm25')
        if strategy == 'bm25':
            return self.lexical_search(query, limit, part, path, page)
        from .retrieval import search
        return search(self, query, limit, part, path, page, strategy)

    def lexical_search(self, query, limit=5, part="", path=None, page=None):
        from .engineering_retrieval import constraints, row_eligible
        self.validate_search(query, limit, part, path, page)
        filters = constraints(query, part)
        terms = list(dict.fromkeys(tokens(query)))[:80]
        if not terms:
            return []
        expression = " OR ".join('"' + word + '"' for word in terms)
        if re.fullmatch(r'\d+\.\d+',query.strip()):expression='"'+query.strip()+'"'
        db = self.connect()
        try:
            rows = db.execute("""
                SELECT c.*, bm25(search_index, 0, 0, 3, 1) AS score
                FROM search_index JOIN chunks c ON c.id=search_index.id
                WHERE search_index MATCH ?
                AND (? IS NULL OR c.path = ?)
                AND (? IS NULL OR c.page = ?)
                ORDER BY score, c.id
            """, (expression, path, path, page, page))
            results = []
            for row in rows:
                if not row_eligible(row, filters):
                    continue
                results.append(self.evidence(db, row))
                if len(results) == limit:
                    break
            return results
        finally:
            db.close()

    @staticmethod
    def validate_search(query, limit, part, path, page):
        if not isinstance(query, str) or not isinstance(part, str):
            raise ValueError('query 和 part 必须是字符串。')
        if type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError('limit 必须为 1 到 20 的整数。')
        if path is not None and not isinstance(path, str):
            raise ValueError('path 必须是字符串。')
        if page is not None and (type(page) is not int or page < 1):
            raise ValueError('page 必须是正整数。')

    def read(self, chunk_id):
        db = self.connect()
        try:
            row = db.execute("SELECT * FROM chunks WHERE id=?", (chunk_id,)).fetchone()
            if row is None:
                raise ValueError("证据 ID 不存在，资料可能已更新，请重新检索。")
            return self.evidence(db, row)
        finally:
            db.close()

    def evidence(self, db, row):
        result = dict(row)
        source = db.execute("SELECT hash FROM documents WHERE path=?", (row["path"],)).fetchone()
        result["document_hash"] = source[0]
        structured = db.execute('SELECT record FROM datasheet_rows WHERE id=?', (row['id'],)).fetchone()
        if structured:
            result['spec'] = json.loads(structured[0])
        remote = db.execute("SELECT metadata FROM remote_sources WHERE path=?", (row["path"],)).fetchone()
        if remote:
            metadata = json.loads(remote[0])
            result.update({key: metadata[key] for key in ("url", "source_url", "fetched_at", "kind", "warnings")})
            result["source_context"] = [metadata]
            return result
        result["source_context"] = [dict(item) for item in db.execute(
            "SELECT id, line, text FROM chunks WHERE path=? AND heading LIKE '%来源%' ORDER BY line",
            (row["path"],))]
        return result

    def read_url(self, url, query="", page=None, limit=5, refresh=False, title=""):
        """Import a cloud snapshot transactionally, then return bounded evidence."""
        from urllib.parse import urlsplit, urlunsplit
        from ..integrations.cloud import fetch_document
        from ..integrations.datasheets import VERSION
        if not isinstance(url, str) or not url.startswith('https://') or len(url) > 4096:
            raise ValueError('url 必须是公开 HTTPS 链接。')
        parts = urlsplit(url)
        if parts.username is not None or parts.password is not None:
            raise ValueError('URL 不得包含账号密码。')
        url = urlunsplit((parts.scheme, parts.netloc, parts.path or '/', parts.query, ''))
        if not isinstance(query, str) or type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError('query 必须是字符串，limit 必须为 1 到 20 的整数。')
        if page is not None and (type(page) is not int or page < 1):
            raise ValueError('page 必须为从 1 开始的 PDF 页序。')
        if type(refresh) is not bool or not isinstance(title, str):
            raise ValueError('refresh 必须是布尔值，title 必须是字符串。')
        key = '@cloud/' + hashlib.sha256(url.encode()).hexdigest()
        db = self.connect()
        try:
            previous = db.execute('SELECT metadata FROM remote_sources WHERE path=?', (key,)).fetchone()
            previous_metadata = json.loads(previous[0]) if previous else None
            stale_pdf = previous_metadata and previous_metadata.get('kind') == 'pdf' and not db.execute(
                'SELECT 1 FROM datasheet_index WHERE path=? AND version=?', (key, VERSION)
            ).fetchone()
            cached = bool(previous and not refresh and not stale_pdf)
            if cached:
                metadata = previous_metadata
            else:
                try:
                    metadata, segments = fetch_document(url)
                except (ValueError, OSError):
                    if not stale_pdf or refresh:
                        raise
                    metadata, segments, cached = previous_metadata, [], True
            if not cached:
                records = metadata.pop('spec_rows', [])
                if title:
                    metadata['title'] = title
                digest = metadata['document_hash']
                chunks = []
                for heading, pdf_page, line, content in segments:
                    offset = 0
                    while offset < len(content):
                        end = min(offset + 1800, len(content))
                        body = content[offset:end].strip()
                        if body:
                            ordinal = len(chunks)
                            chunk_id = hashlib.sha256(f'{key}\n{digest}\n{ordinal}'.encode()).hexdigest()[:24]
                            chunks.append((chunk_id, key, metadata['title'], heading, pdf_page,
                                           line + content[:offset].count('\n'), body))
                        offset = end
                with db:
                    db.execute('DELETE FROM chunks WHERE path=?', (key,))
                    db.execute('DELETE FROM search_index WHERE path=?', (key,))
                    db.executemany('INSERT INTO chunks VALUES (?,?,?,?,?,?,?)', chunks)
                    db.executemany('INSERT INTO search_index VALUES (?,?,?,?)', [
                        (c[0], key, ' '.join(tokens(c[2])), ' '.join(tokens(c[3] + ' ' + c[6]))) for c in chunks])
                    db.execute('INSERT OR REPLACE INTO documents VALUES (?,?)', (key, digest))
                    db.execute('INSERT OR REPLACE INTO remote_sources VALUES (?,?)',
                               (key, json.dumps(metadata, ensure_ascii=False)))
                    if metadata['kind'] == 'pdf':
                        self.index_datasheet(db, key, digest, metadata['title'], records)
                    else:
                        db.execute('DELETE FROM datasheet_rows WHERE path=?', (key,))
                        db.execute('DELETE FROM datasheet_index WHERE path=?', (key,))
            if page is not None and (metadata['kind'] != 'pdf' or page > metadata['pages']):
                raise ValueError('page 超出 PDF 页数范围，或该链接不是 PDF。')
            if query.strip():
                evidence = self.search(query, limit=limit, path=key, page=page)
                if metadata['kind'] == 'pdf':
                    preferred = self.rank_datasheet_rows(db, key, page, query, max(1, limit - 1))
                    if re.search(r'pin functions?|引脚功能',query,re.I):
                        # Preserve column headings and rows together, within this document only.
                        tables = db.execute("""SELECT * FROM chunks WHERE path=? AND (? IS NULL OR page=?)
                            AND text LIKE '%pin function%' ORDER BY page,line LIMIT 8""",(key,page,page))
                        ranked = {h['id']:h for h in evidence}
                        pins = [ranked.get(r['id']) or self.evidence(db,r) for r in tables
                                if re.search(r'pin functions?\b',r['text'],re.I)
                                and re.search(r'\b(?:name|symbol)\b',r['text'],re.I)]
                        preferred = (pins + preferred)[:max(1,limit-1)]
                    selected = {hit['id'] for hit in preferred}
                    evidence = preferred + [hit for hit in evidence if hit['id'] not in selected]
                evidence = evidence[:limit]
            else:
                rows = db.execute('SELECT * FROM chunks WHERE path=? AND (? IS NULL OR page=?) ORDER BY rowid LIMIT ?',
                                  (key, page, page, limit))
                evidence = [self.evidence(db, row) for row in rows]
            total = db.execute('SELECT count(*) FROM chunks WHERE path=?', (key,)).fetchone()[0]
            return {'source': metadata, 'cached': cached, 'total_chunks': total, 'evidence': evidence,
                    'selection': {'query': query, 'page': page, 'limit': limit},
                    'note': '返回选中的片段；全文文字已索引，可继续检索或按 PDF 页序读取。'}
        finally:
            db.close()

    def rank_datasheet_rows(self, db, path, page, query, limit):
        from .datasheet_values import ASSIGNED, condition_assignments, condition_covers, normalize, parameter_symbols
        from .engineering_retrieval import models

        terms = set(tokens(query)) - {'of','the','and','or','at','in','min','max','typ','test','conditions',
                                     'characteristics','electrical','datasheet','range','typical'}
        parameter_terms = set(tokens(ASSIGNED.sub(' ', normalize(query))))
        explicit = condition_assignments(query)
        parts = models(query)
        full_temp = re.search(r'full.{0,35}temperature|over.{0,35}(?:junction )?temperature range|全温|整个.{0,8}温度', query, re.I)
        matches = []
        for row in db.execute('''SELECT c.*, s.record FROM datasheet_rows s JOIN chunks c ON s.id=c.id
                                 WHERE s.path=? AND (? IS NULL OR c.page=?) ORDER BY c.rowid''', (path, page, page)):
            spec = json.loads(row['record'])
            symbols = {name.casefold() for name in parameter_symbols(spec)}
            exact_symbol = bool(parameter_terms & symbols)
            parameter = len(terms.intersection(tokens(spec['parameter']))) + 4 * len(parameter_terms & symbols)
            if not parameter:
                continue
            context = len(terms.intersection(tokens(f"{spec['section']} {spec['conditions']}")))
            applicable = condition_assignments(spec['defaults']) | condition_assignments(spec['conditions'])
            matches_condition = applicable.keys() & explicit.keys()
            mismatch = sum(not condition_covers(applicable[key], explicit[key]) for key in matches_condition)
            exact = sum(applicable[key] == explicit[key] for key in matches_condition)
            variants = models(spec['parameter'] + ' ' + spec['conditions'])
            if parts and variants and parts.isdisjoint(variants):
                mismatch += 1
            if full_temp and spec['conditions'].count('°C') >= 2:
                context += 3
            matches.append(((exact_symbol, -mismatch, parameter, exact, context, len(matches_condition)), row))
        matches.sort(key=lambda pair: pair[0], reverse=True)
        evidence = []
        for _, row in matches[:limit]:
            hit = self.evidence(db, row)
            del hit['record']
            evidence.append(hit)
        return evidence

    def list_sources(self):
        db = self.connect()
        try:
            return [json.loads(row[0]) for row in db.execute('SELECT metadata FROM remote_sources ORDER BY path')]
        finally:
            db.close()

    def sync_sources(self, manifest_path=None, refresh=False, limit=None):
        """One failed source does not prevent importing the rest; failures stay visible."""
        if manifest_path:
            manifest_path = Path(manifest_path)
        else:
            local_manifest = self.config_directory / 'cloud-sources.json'
            manifest_path = local_manifest if local_manifest.exists() else BUNDLED_SOURCE_MANIFEST
        manifest = json.loads(manifest_path.read_text(encoding='utf-8-sig'))
        sources = manifest.get('sources') if isinstance(manifest, dict) else None
        if not isinstance(sources, list) or any(not isinstance(s, dict) or not isinstance(s.get('url'), str) for s in sources):
            raise ValueError('资料清单需要 sources 数组，每项包含 url。')
        if limit is not None and (type(limit) is not int or limit < 1):
            raise ValueError('limit 必须为正整数。')
        results = []
        for source in sources[:limit]:
            try:
                result = self.read_url(source['url'], refresh=refresh, title=source.get('title', ''))
                results.append({'url': source['url'], 'status': 'cached' if result['cached'] else 'imported',
                                'title': result['source']['title'], 'chunks': result['total_chunks'],
                                'warnings': result['source']['warnings']})
            except (ValueError, OSError) as exc:
                results.append({'url': source['url'], 'status': 'failed', 'error': str(exc)})
        return {'sources': len(results), 'succeeded': sum(s['status'] != 'failed' for s in results),
                'failed': sum(s['status'] == 'failed' for s in results), 'results': results}
