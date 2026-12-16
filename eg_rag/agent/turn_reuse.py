"""Reuse only successful, identical reads within a single graph invocation."""
import copy
import json


class TurnReads:
    def __init__(self):
        self.results = {}

    def run(self, execute, knowledge, name, arguments, emit):
        if name not in {'read_url', 'read_evidence', 'search_knowledge'} or not isinstance(arguments, dict):
            self.results.clear()
            return execute(knowledge, name, arguments)
        if name == 'read_url' and arguments.get('refresh', False) is not False:
            self.results.clear()
            return execute(knowledge, name, arguments)
        key = name, json.dumps(arguments, ensure_ascii=False, sort_keys=True)
        if key in self.results:
            emit('retrieval_reused', name=name)
            return copy.deepcopy(self.results[key])
        result = execute(knowledge, name, arguments)
        if name == 'read_url' and isinstance(result, dict) and not result.get('cached'):
            # Importing a new source can change local search rankings.
            self.results.clear()
        hits = result if name=='search_knowledge' else [result] if name=='read_evidence' else result.get('evidence')
        if hits and all(isinstance(h, dict) and h.get('id') and h.get('text') and not h.get('error') for h in hits):
            self.results[key] = copy.deepcopy(result)
        return result


def review_payload(data):
    """Replace only exact repeated large receipts. Keep differing conditions and versions."""
    seen = {}

    def visit(value, path):
        if isinstance(value, list):
            return [visit(v, f'{path}[{i}]') for i,v in enumerate(value)]
        if not isinstance(value, dict):
            return value
        result = {}
        for key, item in value.items():
            child = f'{path}.{key}'
            if key in {'evidence','simulation','checks','pcb','calculation','requirements'} and isinstance(item,(dict,list)):
                signature = json.dumps(item, sort_keys=True, ensure_ascii=False)
                if len(signature) >= 160:
                    if signature in seen:
                        result[key] = {'same_as':seen[signature]}
                        continue
                    seen[signature] = child
            result[key] = visit(item, child)
        return result

    return visit(data, '$')
