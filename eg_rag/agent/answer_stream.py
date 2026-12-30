"""Incremental projection of model review JSON onto checked user-facing text."""
import json
import re

from .claim_support import assess_claims, deliver_claims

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
