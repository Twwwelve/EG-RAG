"""Discover public source URLs. Only read_url produces citable evidence."""
import json
from pathlib import Path

from ..tools.engineering_retrieval import models
from ..tools.knowledge import tokens


def find_sources(query, limit=5):
    if not isinstance(query, str) or not query.strip() or len(query) > 1000:
        raise ValueError('请提供具体型号或电路功能，最多 1000 个字符。')
    if type(limit) is not int or not 1 <= limit <= 10:
        raise ValueError('limit 须为 1 至 10 的整数。')
    path = Path(__file__).resolve().parents[2] / 'cloud-sources.json'
    requested = models(query)
    terms = set(tokens(query))
    matches = []
    for source in json.loads(path.read_text(encoding='utf-8'))['sources']:
        title = source['title']
        matched = requested & models(title)
        if requested and not matched:
            continue
        overlap = terms.intersection(tokens(title))
        if matched or overlap:
            matches.append((len(matched), len(overlap), title, source['url']))
    matches.sort(key=lambda item: (-item[0], -item[1], item[2]))
    return {'sources': [{'title': title, 'url': url} for _, _, title, url in matches[:limit]],
            'next_step': '目录仅用来定位资料。调用 read_url 读取原文后再引用。'}
