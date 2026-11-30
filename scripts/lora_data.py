"""Prepare public SFT conversations and score blinded engineering decisions offline."""
import argparse
from collections import Counter
from hashlib import sha256
import json
import math
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unicodedata

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from eg_rag.knowledge import Knowledge, tokens

DATA = ROOT / 'lora-data'
CATEGORIES = {'selection', 'conflict', 'capability'}
ACTIONS = {'candidate', 'accept', 'reject', 'need_info', 'unavailable', 'inspect'}
SYSTEM = ('依据所给资料与本轮可用工具回答。输出一个 JSON 对象。action 取 candidate（初选型号）、'
          'accept（结论成立）、reject（已知约束排除）、need_info（条件不足）、'
          'unavailable（工具无法交付）或 inspect（可以回读核查）。'
          'part 仅在初选时填一个型号；value 与 unit 填题目要求的复算数值和单位，其余填 null。'
          'reason 用一句中文说明决定性依据。')


def read_rows(path):
    return [json.loads(line) for line in path.read_text(encoding='utf-8-sig').splitlines() if line.strip()]


def valid_answer(value):
    if not isinstance(value, dict) or set(value) != {'action', 'part', 'value', 'unit', 'reason'}:
        return False
    number = value['value']
    return (isinstance(value['action'], str) and value['action'] in ACTIONS and
            isinstance(value['reason'], str) and bool(value['reason'].strip()) and
            (isinstance(value['part'], str) and bool(value['part'].strip()) if value['action'] == 'candidate'
             else value['part'] is None) and
            ((number is None and value['unit'] is None) or
             (type(number) in (int, float) and -sys.float_info.max <= number <= sys.float_info.max
              and isinstance(value['unit'], str) and bool(value['unit'].strip()))))


def load_data(directory=DATA):
    sources = json.loads((directory / 'sources.json').read_text(encoding='utf-8'))
    splits = {name: read_rows(directory / f'{name}.jsonl') for name in ('train', 'eval')}
    ids, questions = set(), set()
    groups = {}
    for split, rows in splits.items():
        groups[split] = set()
        if {r['category'] for r in rows} != CATEGORIES:
            raise ValueError(f'{split}: 三类样本必须齐全')
        for row in rows:
            q = ''.join(unicodedata.normalize('NFKC', row['question']).lower().split())
            if not q or row['id'] in ids or q in questions or not valid_answer(row['target']):
                raise ValueError(f"重复样本或答案无效：{row['id']}")
            ids.add(row['id'])
            questions.add(q)
            src = sources[row['source']]
            groups[split].update([src['family'], src['url']])
    overlap = groups['train'] & groups['eval']
    if overlap:
        raise ValueError(f'训练与评测存在系列或文档交集：{sorted(overlap)}')
    return sources, splits


def messages(row, sources):
    source = sources[row['source']]
    context = source['summary'] + '\n依据：' + source['url'] + ' ' + source['locator']
    return [{'role': 'system', 'content': SYSTEM},
            {'role': 'user', 'content': context + '\n\n问题：' + row['question']}]


def completion(row):
    return {'role': 'assistant', 'content': json.dumps(row['target'], ensure_ascii=False)}


def score(rows, predictions):
    by_id = {p['id']: p['answer'] for p in predictions}
    if len(by_id) != len(predictions) or set(by_id) != {r['id'] for r in rows}:
        raise ValueError('预测必须恰好覆盖每个独立评测 ID 一次。')
    counts = {c: Counter() for c in sorted(CATEGORIES)}
    details = []
    for row in rows:
        gold, guess = row['target'], by_id[row['id']]
        valid = valid_answer(guess)
        action = valid and guess['action'] == gold['action']
        numeric = gold['value'] is not None
        if numeric:
            value_ok = (valid and guess['value'] is not None and guess['unit'] == gold['unit'] and
                        math.isclose(guess['value'], gold['value'], rel_tol=.005, abs_tol=1e-8))
        else:
            value_ok = valid and guess['value'] is None
        passed = action and guess['part'] == gold['part'] and value_ok
        counts[row['category']].update(n=1, valid=int(valid), action=int(action), correct=int(passed),
                                       numeric=int(numeric), numeric_correct=int(numeric and value_ok))
        details.append({'id': row['id'], 'action_ok': action, 'structured_ok': passed})
    totals = Counter()
    for counter in counts.values():
        totals.update(counter)
    return {'total': totals, 'categories': counts, 'items': details}


def lexical_baseline(train, blind_rows):
    """Predict by copying the closest training question's answer. Never inspect held-out targets."""
    with sqlite3.connect(':memory:') as db:
        db.execute('CREATE VIRTUAL TABLE examples USING fts5(body)')
        db.executemany('INSERT INTO examples(body) VALUES (?)',
                       [(' '.join(tokens(row['question'])),) for row in train])
        predictions = []
        for row in blind_rows:
            query = ' OR '.join(f'"{t}"' for t in dict.fromkeys(tokens(row['question'])))
            match = db.execute('SELECT rowid FROM examples WHERE examples MATCH ? ORDER BY rank, rowid LIMIT 1',
                               (query,)).fetchone()
            answer = train[match[0]-1]['target'] if match else None
            predictions.append({'id': row['id'], 'answer': answer})
    return predictions


def retrieve_sources(sources, blind_rows):
    """Exercise EG Agent's actual local index on the eight public evidence summaries."""
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        notes = root / 'notes'
        notes.mkdir()
        for key, source in sources.items():
            (notes / f'{key}.md').write_text(f"# {source['family']}\n{source['summary']}\n{source['url']}", encoding='utf-8')
        fixture = root / 'public-fixture.json'
        fixture.write_text(json.dumps({'vault':'notes', 'database':'index.db'}), encoding='utf-8')
        kb = Knowledge(fixture)
        kb.index()
        return {row['id']: [Path(hit['path']).stem for hit in kb.search(row['question'], limit=3)]
                for row in blind_rows}


def write_rows(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', encoding='utf-8', newline='\n') as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False) + '\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['prepare', 'baseline', 'score'])
    parser.add_argument('--out', type=Path, default=ROOT/'runtime/lora-data')
    parser.add_argument('--predictions', type=Path)
    args = parser.parse_args()
    sources, splits = load_data()
    out = args.out.resolve()
    if out == DATA or DATA in out.parents:
        parser.error('输出与冻结数据集必须分开。')
    if args.mode == 'prepare':
        write_rows(out/'sft-train.jsonl', ({'messages': messages(r, sources) + [completion(r)]} for r in splits['train']))
        write_rows(out/'blind-eval.jsonl', ({'id': r['id'], 'messages': messages(r, sources)} for r in splits['eval']))
        print(json.dumps({s: len(rows) for s, rows in splits.items()}))
        return
    if args.mode == 'baseline':
        blind = [{k:r[k] for k in ('id','question')} for r in splits['eval']]
        predictions = lexical_baseline(splits['train'], blind)
        write_rows(out/'lexical-predictions.jsonl', predictions)
    else:
        if not args.predictions:
            parser.error('score 需要 --predictions')
        predictions = read_rows(args.predictions)
    report = score(splits['eval'], predictions)
    if args.mode == 'baseline':
        report['method'] = 'BM25 nearest training question; copy its structured answer; no generation'
        retrieved = retrieve_sources(sources, blind)
        report['source_retrieval'] = {
            f'hit_at_{k}': sum(row['source'] in retrieved[row['id']][:k] for row in splits['eval'])
            for k in (1, 3)}
        for item in report['items']:
            item['retrieved'] = retrieved[item['id']]
    report['dataset_sha256'] = {p.name: sha256(p.read_bytes().replace(b'\r\n', b'\n')).hexdigest()
                                for p in (DATA/'sources.json', DATA/'train.jsonl', DATA/'eval.jsonl')}
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
