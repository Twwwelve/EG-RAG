"""Discover document links in public manufacturer pages, without a search API key."""
import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from .cloud import download


DIRECTORY = 'https://www.ti.com/en-us/design-development/analog-circuits'
ALIASES = {'同相': 'non-inverting', '反相': 'inverting', '放大': 'amplifier', '跟随': 'follower',
           '缓冲': 'buffer', '跨阻': 'transimpedance', '积分': 'integrator', '微分': 'differentiator',
           '低通': 'low-pass', '高通': 'high-pass', '带通': 'band-pass', '滤波': 'filter',
           '全波': 'full-wave', '半波': 'half-wave', '整流': 'rectifier', '比较': 'comparator',
           '电流检测': 'current sensing', '高侧': 'high-side', '低侧': 'low-side',
           '振荡': 'oscillator', '差分': 'difference', '仪表': 'instrumentation'}


def links(page, domain):
    raw, mime, final = download(page)
    def official(url):
        host = urlsplit(url).hostname or ''
        return urlsplit(url).scheme == 'https' and (host == domain or host.endswith('.' + domain))
    if 'html' not in mime.lower() or not official(final):
        return '', []
    soup = BeautifulSoup(raw, 'html.parser')
    heading = soup.find('h1')
    items = []
    for a in soup.select('a[href]'):
        url = urljoin(final, a['href']).split('#')[0]
        if official(url):
            items.append((' '.join(a.stripped_strings), url))
    return heading.get_text(' ', strip=True) if heading else '', items


def discover(query, part=None):
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= 400:
        raise ValueError('请给出具体电路功能或料号，最多 400 个字符。')
    if part is not None:
        if not isinstance(part, str) or not re.fullmatch(r'(?=[A-Za-z0-9-]*[0-9])[A-Za-z0-9][A-Za-z0-9-]{1,39}', part):
            raise ValueError('part 需要完整的单个料号。')
        part = part.upper()
        pages = [(f'https://www.ti.com/product/{part}', 'ti.com'),
                 (f'https://www.analog.com/en/products/{part.lower()}.html', 'analog.com')]
        errors = []
        for page, domain in pages:
            try:
                heading, anchors = links(page, domain)
            except (ValueError, OSError) as exc:
                errors.append(domain + '：' + str(exc))
                continue
            if not re.search(r'(?<![A-Z0-9-])'+re.escape(part)+r'(?![A-Z0-9-])', heading, re.I):
                continue
            for label, url in anchors:
                path = urlsplit(url).path.lower()
                if path == '/lit/gpn/' + part.lower() and 'datasheet' in label.lower():
                    return {'sources':[{'title':label, 'url':url, 'product_page':page}],
                            'next_step':'读取原文后核对具体型号、封装与条件。'}
                if path.endswith('.pdf') and ('/lit/ds/' in path or '/data-sheets/' in path):
                    return {'sources':[{'title':label or heading, 'url':url, 'product_page':page}],
                            'next_step':'读取原文后核对具体型号、封装与条件。'}
        return {'sources':[], 'errors':errors, 'next_step':'未找到可确认的原厂手册。'}
    terms = set(re.findall(r'[a-z]+(?:-[a-z]+)*', query.lower())) - {'a','the','for','design','circuit','reference'}
    for key, words in ALIASES.items():
        if key in query:
            terms.update(words.split())
    if not terms:
        return {'sources':[], 'next_step':'请用描述拓扑的英文关键词重试。'}
    _, anchors = links(DIRECTORY, 'ti.com')
    ranked = {}
    for label, url in anchors:
        if not re.fullmatch(r'/(?:lit/[a-z]+\d+|tool/CIRCUIT\d+)', urlsplit(url).path, re.I):
            continue
        words = set(re.findall(r'[a-z]+(?:-[a-z]+)*', label.lower()))
        score = len(terms & words)
        if score:
            ranked[url] = (score, label)
    urls = sorted(ranked, key=lambda u: (-ranked[u][0], len(ranked[u][1]), u))
    return {'sources':[{'title':ranked[u][1], 'url':u} for u in urls[:5]],
            'next_step':'读取匹配电路的正文并核对其工作条件。'}
