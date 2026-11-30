"""Post-hoc field diagnostics; preserve the original strict evaluation score."""
import argparse
from collections import Counter
import json
from pathlib import Path

from lora_data import load_data, read_rows, valid_answer


def diagnose(rows, predictions):
    labels = {r['id']: r['target'] for r in rows}
    if len(predictions) != len(labels) or {p['id'] for p in predictions} != set(labels):
        raise ValueError('诊断输入需要完整且唯一的评测 ID。')
    totals = Counter()
    items = []
    for row in predictions:
        raw = row['raw'].strip()
        plain = True
        if raw.startswith('```json\n') and raw.endswith('\n```'):
            raw = raw[8:-4]
            plain = False
        try:
            obj = json.loads(raw)
        except ValueError:
            obj = None
        result = {'id': row['id'], 'plain_json': plain and isinstance(obj, dict),
                  'json_after_fence_removal': isinstance(obj, dict),
                  'schema_after_fence_removal': valid_answer(obj)}
        gold = labels[row['id']]
        if isinstance(obj, dict):
            result['action_field_correct'] = obj.get('action') == gold['action']
            result['part_field_correct'] = 'part' in obj and obj['part'] == gold['part']
            result['value_type_correct'] = ('value' in obj and (obj['value'] is None or
                                            type(obj['value']) in (int, float)))
            result['unit_type_correct'] = 'unit' in obj and (obj['unit'] is None or isinstance(obj['unit'], str))
        totals.update({key: int(value) for key, value in result.items() if key != 'id'})
        items.append(result)
    return {'n': len(predictions), 'counts': dict(totals), 'items': items,
            'scope': 'Post-hoc field diagnostics, not semantic accuracy or a replacement for strict scoring.'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('predictions', type=Path)
    args = parser.parse_args()
    print(json.dumps(diagnose(load_data()[1]['eval'], read_rows(args.predictions)), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
