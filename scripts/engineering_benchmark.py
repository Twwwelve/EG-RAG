"""Run a versioned end-to-end engineering benchmark in a new private sandbox."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import unicodedata
from contextlib import closing
from unittest.mock import patch
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
SUITE = ROOT / 'checks/engineering/v1'
HOME = ROOT / 'runtime/engineering-benchmark'
SEED = HOME / 'seed-v1'
MODEL = 'deepseek-flash'
sys.path.insert(0, str(ROOT))


def load(path):
    return json.loads(path.read_text(encoding='utf-8'))


def save(path, data):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
    temp.replace(path)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':')).encode()).hexdigest()


def normalize(s):
    return re.sub(r'[\W_]', '', unicodedata.normalize('NFKC', s).casefold())


def strings(obj):
    if isinstance(obj, dict):
        for v in obj.values():
            yield from strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from strings(v)
    elif isinstance(obj, str):
        yield obj


def validate(groups, rubric, dev):
    seen = set()
    turns = {}
    for group in groups:
        name = group['id']
        require(re.fullmatch('[A-Z][0-9]{2}', name) and group['turns'], 'bad scenario')
        for i, question in enumerate(group['turns'], 1):
            label = f'{name}-{i}'
            key = normalize(question)
            require(key and key not in seen and key not in dev and label not in turns, 'duplicate: '+label)
            seen.add(key)
            turns[label] = question
    require(turns.keys() == rubric.keys(), 'rubric mismatch')
    for item in rubric.values():
        require(item['points'] and all(isinstance(p, str) and p.strip() for p in item['points'])
                and type(item['retrieval']) is bool and item['basis'], 'incomplete rubric')
    return turns


def suite():
    groups, rubric = (load(SUITE / (n+'.json')) for n in ('questions','rubric'))
    dev = {normalize(s) for p in (ROOT/'checks/cases').glob('*.json') for s in strings(load(p))}
    turns = validate(groups, rubric, dev)
    lock = load(SUITE/'lock.json')
    require(lock['questions'] == digest(groups) and lock['rubric'] == digest(rubric)
            and len(turns) == 24 and len(groups) == 14, 'changed suite: create a new version')
    return groups, rubric, lock


def ro(path):
    return sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True)


def copy_db(source, target):
    with closing(ro(source)) as original, closing(sqlite3.connect(target)) as dest:
        original.backup(dest)


def assets(seed):
    with closing(ro(seed/'index.sqlite3')) as c:
        docs = c.execute('select path,hash from documents order by path').fetchall()
        chunks = c.execute('select id,path,title,heading,page,line,text from chunks order by id').fetchall()
        tables = c.execute('select id,path,record from datasheet_rows order by id').fetchall()
    with closing(ro(seed/'vectors.sqlite3')) as c:
        vectors = [(m,k,hashlib.sha256(v).hexdigest()) for m,k,v in c.execute(
            'select model,id,vector from embeddings order by model,id')]
    models = {}
    for name in ['embedding-local','reranker-local']:
        folder = ROOT/'runtime/models'/name
        for file in sorted(folder.rglob('*')):
            if file.is_file() and file.suffix in ('.onnx','.json'):
                with file.open('rb') as f:
                    models[(Path(name)/file.relative_to(folder)).as_posix()] = hashlib.file_digest(f,'sha256').hexdigest()
    require(len(docs)==20 and len(chunks)==1013 and vectors and
            all(k in models for k in ('embedding-local/model_optimized.onnx','reranker-local/onnx/model_int8.onnx')),
            'seed or model files incomplete')
    return dict(documents=len(docs), chunks=len(chunks), corpus=digest([docs,chunks,tables]),
                vectors=digest(vectors), models=models)


def prepare(directory, lock):
    require(assets(SEED) == lock['assets'], 'corpus or model drift')
    runtime = directory/'runtime'
    runtime.mkdir(parents=True)
    for name in ('index.sqlite3','vectors.sqlite3'):
        copy_db(SEED/name, runtime/name)
    for name in lock['assets']['models']:
        dst = runtime/'models'/name
        dst.parent.mkdir(parents=True, exist_ok=True)
        src = ROOT/'runtime/models'/name
        if src.suffix == '.onnx':
            os.link(src, dst)
        else:
            shutil.copyfile(src, dst)
    cfg = directory/'fixture.json'
    save(cfg, dict(database='runtime/index.sqlite3', vault=str(ROOT/'knowledge-pack'),
                   api_key_env='', model_env='', api_base_env='', provider='deepseek', model=MODEL,
                   max_model_calls=6, reasoning_effort='high', retrieval_strategy='adaptive'))
    return cfg


def stream_metrics(frames, answer, duration):
    visible = [(t,s) for t,s in frames if s.strip()]
    stable = all(answer.startswith(s) for _,s in frames) and all(
        right[1].startswith(left[1]) for left,right in zip(frames,frames[1:]))
    return dict(first=visible[0][0] if visible else duration, updates=len(visible), stable=stable)


def observe(req, label, session, question):
    start = time.monotonic()
    def elapsed():
        return round(time.monotonic()-start, 4)
    job = req('/api/messages', dict(question=question, session_id=session))
    path = '/api/jobs/'+job['job_id']
    frames = []
    previous = ''
    with req(path+'/stream', stream=True) as stream:
        for line in stream:
            if not line.startswith(b'data: '):
                continue
            event = json.loads(line[6:])
            if event['status'] in ('completed','failed'):
                break
            text = event.get('preview','')
            if text != previous:
                frames.append([elapsed(),text])
                previous = text
    duration = elapsed()
    rec = req(path)
    if rec['status'] != 'completed':
        return dict(id=label, status='failed', duration=duration)
    result = rec['result']
    run = req('/api/monitor/runs/'+result['run_id'])
    answer = result['answer']
    history = req('/api/sessions/'+session)
    steps = [s for turn in run['circuit_trace'] for s in turn['steps']]
    sources = {item['id']:item.get('title','') for item in result.get('evidence',[])}
    cited = set(re.findall(r'\[([0-9a-f]{24})\]',answer))
    local = [s for s in steps if s.get('name') in ('search_knowledge','read_evidence')]
    return dict(id=label, status='completed', duration=duration, answer=answer, run_id=result['run_id'],
                tokens=run['usage']['total_tokens'], calls=run['model_calls'], frames=frames,
                history=answer==history['messages'][-1]['content'], tools=run['tools'],
                sources=[sources[k] for k in sorted(cited & sources.keys())], missing_refs=len(cited - sources.keys()),
                local=len(local), dense=sum(bool(s.get('dense_candidates')) and not s.get('fallback') for s in local),
                fallback=sum(bool(s.get('fallback')) for s in local),
                rerank=sum(bool(s.get('reranked')) for s in local),
                **stream_metrics(frames, answer, duration))


def isolation(directory, rows):
    ids = {r['run_id'] for r in rows if r.get('run_id')}
    paths = [directory/'runtime',ROOT/'runtime',ROOT/'runtime/isolated-chain/c1c563195764/runtime']
    counts = []
    for i, folder in enumerate(paths):
        db = folder/'observability.sqlite3'
        if i and not db.exists():
            counts.append(None)
            continue
        with closing(ro(db)) as c:
            n = c.execute('select count(*) from runs where id in ('+','.join('?'*len(ids))+')',tuple(ids)).fetchone()[0]
            if not i:
                all_ids = {r[0] for r in c.execute('select id from runs')}
                require(ids <= all_ids, 'missing isolated runs')
                ids = all_ids
                n = len(ids)
        require(not i or n==0,'monitor overlap')
        counts.append(n)
    return counts


def run(groups, lock):
    os.environ['HF_HUB_OFFLINE'] = '1'
    from eg_rag.api.web import AgentHTTPServer
    from eg_rag.integrations.llm import api_chat
    from scripts.run_circuit_trace import transport
    directory = HOME/uuid4().hex[:12]
    print('directory', directory.name, flush=True)
    cfg = prepare(directory, lock)
    remote = transport()
    require(remote['provider']=='deepseek' and remote['model']==MODEL, 'unexpected provider or model')
    def live(messages,config,**kwargs):
        return api_chat(messages, {**config,**remote,'api_base_env':'','model_env':'',
                                   'reasoning_effort':config.get('reasoning_effort','high')}, **kwargs)
    manifest = dict(suite=digest(lock), application=subprocess.check_output(
        ['git','rev-parse','HEAD:eg_rag'],cwd=ROOT,text=True).strip(), model=MODEL,
        started=time.time(), python=sys.version.split()[0])
    save(directory/'manifest.json',manifest)
    rows = []
    with patch('eg_rag.api.service.api_chat',live), AgentHTTPServer(('127.0.0.1',0),cfg) as server, \
            patch.object(server.service.reviewer,'submit'):
        require(server.service.monitor.path.resolve() == (directory/'runtime/observability.sqlite3').resolve(),
                'unexpected monitor path')
        thread = threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        def req(path, body=None, stream=False):
            client = build_opener(ProxyHandler({}))
            request = Request(f'http://127.0.0.1:{server.server_port}'+path,
                              data=json.dumps(body).encode() if body else None,
                              headers={'Content-Type':'application/json'})
            res = client.open(request,timeout=300)
            if stream:
                return res
            with res:
                return json.load(res)
        try:
            require(req('/api/monitor')['summary']['runs']==0, 'monitor must start empty')
            for group in groups:
                session = group['id']
                blocked = False
                for i, question in enumerate(group['turns'],1):
                    label = f'{session}-{i}'
                    row = dict(id=label,status='blocked')
                    if not blocked:
                        try:
                            row = observe(req,label,session,question)
                        except (OSError, ValueError, KeyError, RuntimeError) as exc:
                            row = dict(id=label,status='failed',reason=type(exc).__name__)
                    blocked = row['status'] != 'completed'
                    rows.append(row)
                    save(directory/(label+'.json'),row)
                    print(label,row['status'],row.get('duration'),row.get('tokens'),flush=True)
        finally:
            server.shutdown()
            thread.join()
    manifest.update(ended=time.time(), monitors=isolation(directory,rows), rows=digest(rows))
    save(directory/'manifest.json',manifest)
    print('monitor counts',manifest['monitors'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live',action='store_true',help='Use the configured paid DeepSeek connection')
    args = parser.parse_args()
    groups, _, lock = suite()
    print('verified',len(groups),'sessions',sum(len(g['turns']) for g in groups),'turns')
    if args.live:
        run(groups,lock)


if __name__ == '__main__':
    main()
