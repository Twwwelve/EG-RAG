"""Incremental projection of model review JSON onto checked user-facing text."""
import json
import re

from .claim_support import assess_claims, deliver_claims
from .engineering_reply import validate_strength
from .reasoning import check_direct, CERTAIN, MANDATE, _affirmative
from ..tools.answer_checks import offers_candidate
from ..tools.engineering_retrieval import models


class SentencePreview:
    """An append-only, fail-closed stream for tool-free qualitative explanations."""
    def __init__(self, frame, question):
        self.frame = frame
        self.request = {'question': question, 'previous_question': frame.get('prior', '')}
        self.pending = ''
        self.blocked = False
        self.shown = ''

    def __call__(self, fragment):
        if self.blocked:
            return ''
        self.pending += fragment
        if len(self.pending) > 4096:
            self.blocked = True
            return ''
        ready = []
        while end := re.search(r'[。！？\n]', self.pending):
            sentence = self.pending[:end.end()]
            self.pending = self.pending[end.end():]
            try:
                affirmative = _affirmative(sentence)
                if self.frame.get('causal') and (self.shown or not re.match(
                        r'^[\s*]*(?:不能|不够|不足以|不一定|无法|未必|还不能|不能仅凭)', sentence)):
                    self.blocked = True
                    break
                if (re.search(r'[\d\[\]{}<>]|https?://|手册|知识库|我已|已执行|已生成|工具返回|实测|已测|唯一|必定|只要|保证了', sentence)
                        or models(sentence) or CERTAIN.search(affirmative) or MANDATE.search(affirmative)
                        or offers_candidate(sentence, self.request['question'])):
                    self.blocked = True
                    break
                check_direct(sentence, self.request)
                validate_strength(sentence, self.frame)
            except ValueError:
                self.blocked = True
                break
            ready.append(sentence)
            self.shown += sentence
        return ''.join(ready)

_START = re.compile(r'\s*\{\s*"checks"\s*:\s*\[\s*')
_NEXT = re.compile(r'\s*,\s*')


class CheckedPreview:
    """Only emit complete, independently verified conclusions, never raw JSON."""

    def __init__(self, request, retained=()):
        self.request = request
        self.retained = retained
        self.buffer = ''
        self.rows = []
        self.shown = ''
        self.done = False

    def recover(self):
        """Only salvage fully parsed and independently checked rows that were shown."""
        if not self.rows or not self.shown:
            raise ValueError('审查响应被截断。')
        return json.dumps({'checks':self.rows}, ensure_ascii=False)

    def __call__(self, fragment):
        if self.done:
            return ''
        self.buffer += fragment
        if len(self.buffer) > 65536:
            self.done = True
            return ''
        updated = False
        while len(self.rows) < 64:
            start = (_NEXT if self.rows else _START).match(self.buffer)
            if not start or '}' not in self.buffer[start.end():]:
                break
            try:
                row, end = json.JSONDecoder().raw_decode(self.buffer, start.end())
            except (ValueError, RecursionError):
                break  # The quote, scope or closing brace can span SSE packets.
            if not isinstance(row, dict):
                self.done = True
                return ''
            self.rows.append(row)
            updated = True
            self.buffer = self.buffer[end:]
        if not updated:
            return ''
        try:
            result = assess_claims(json.dumps({'checks': self.rows}), self.request, require_answer=True)
            # Gap questions, deduplication and any reordering wait for the whole turn.
            if not result['kept']:
                return ''
            text = deliver_claims([*self.retained, *result['kept']], [])
            if self.request.get('derived'):
                text = self.request['derived'] + '\n\n' + text
        except (KeyError, ValueError, TypeError, AttributeError, RecursionError):
            return ''
        if not text.startswith(self.shown):
            return ''
        delta = text[len(self.shown):]
        self.shown = text
        return delta
