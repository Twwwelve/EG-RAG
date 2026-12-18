"""Fetch public HTTPS documents and extract bounded, source-located text."""

import hashlib
import http.client
import ipaddress
import re
import socket
import ssl
import time
from datetime import datetime, timezone
from urllib.parse import urljoin, urlsplit, urlunsplit

MAX_BYTES = 20 * 1024 * 1024
MAX_TEXT = 3_000_000
TIMEOUT = 20


def validate_url(url):
    """Return canonical URL and public IP; never resolve again when connecting."""
    if not isinstance(url, str) or len(url) > 4096 or re.search(r'[\s\x00-\x1f\x7f]', url):
        raise ValueError('URL 必须是有效的 HTTPS 地址。')
    try:
        parts = urlsplit(url)
        host = parts.hostname
        if parts.scheme != 'https' or not host or parts.username is not None or parts.password is not None:
            raise ValueError('只支持无账号密码的公开 HTTPS 链接。')
        if parts.port not in (None, 443):
            raise ValueError('云端资料仅支持 HTTPS 默认端口 443。')
        host = host.encode('idna').decode('ascii')
        addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        if not addresses or any(not ipaddress.ip_address(item[4][0]).is_global for item in addresses):
            raise ValueError('禁止读取本机、内网或保留地址。')
    except (OSError, UnicodeError) as exc:
        raise ValueError(f'无法解析云端资料主机：{host}') from exc
    authority = f'[{host}]' if ':' in host else host
    return urlunsplit(('https', authority, parts.path or '/', parts.query, '')), addresses[0][4][0]


class PublicHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, address, timeout):
        super().__init__(host, timeout=timeout, context=ssl.create_default_context())
        self.address = address

    def connect(self):
        # Pin the validated IP while preserving TLS hostname verification and SNI.
        sock = socket.create_connection((self.address, 443), self.timeout)
        try:
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except BaseException:
            sock.close()
            raise


def download(url):
    deadline = time.monotonic() + 60
    for _ in range(6):
        url, address = validate_url(url)
        parts = urlsplit(url)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError('云端读取超时。')
        connection = PublicHTTPSConnection(parts.hostname, address, min(TIMEOUT, remaining))
        try:
            target = urlunsplit(('', '', parts.path, parts.query, ''))
            # No cookies, authorization headers, proxy credentials or automatic redirects.
            connection.request('GET', target, headers={
                'User-Agent': 'EG-RAG/1.0 (public electronics reference reader)',
                'Accept': 'text/html,application/pdf,text/plain', 'Accept-Encoding': 'identity'})
            response = connection.getresponse()
            if response.status in (301, 302, 303, 307, 308):
                location = response.getheader('Location')
                if not location:
                    raise ValueError('重定向缺少目标地址。')
                url = urljoin(url, location)
                continue  # Validate the redirect destination before connecting.
            if response.status != 200:
                raise ValueError(f'云端读取失败：HTTP {response.status}。')
            if response.getheader('Content-Encoding', 'identity').lower() != 'identity':
                raise ValueError('服务器返回了不支持的压缩传输。')
            length = response.getheader('Content-Length')
            if length and int(length) > MAX_BYTES:
                raise ValueError('云端资料超过 20 MiB 限制。')
            blocks, size = [], 0
            while True:
                if time.monotonic() >= deadline:
                    raise ValueError('云端读取超时。')
                if connection.sock:
                    connection.sock.settimeout(min(TIMEOUT, max(0.1, deadline - time.monotonic())))
                block = response.read1(min(65536, MAX_BYTES + 1 - size))
                if not block:
                    break
                blocks.append(block)
                size += len(block)
                if size > MAX_BYTES:
                    raise ValueError('云端资料超过 20 MiB 限制。')
            if length and size != int(length):
                raise ValueError('云端资料传输不完整，未建立索引。')
            return b''.join(blocks), response.getheader('Content-Type', ''), url
        except (OSError, http.client.HTTPException) as exc:
            raise ValueError(f'云端网络读取失败：{type(exc).__name__}。') from exc
        finally:
            connection.close()
    raise ValueError('云端链接重定向次数超过限制。')


def extract(data, content_type, base_url='', spec_rows=None):
    mime = content_type.split(';')[0].strip().lower()
    if data.startswith(b'%PDF-') or mime == 'application/pdf':
        try:
            from .onnx_runtime import pdf_module
            pymupdf = pdf_module()
        except ImportError as exc:
            raise ValueError('读取云端 PDF 请先安装：python -m pip install -r requirements/cloud.txt') from exc
        try:
            with pymupdf.open(stream=data, filetype='pdf') as pdf:
                if pdf.needs_pass:
                    raise ValueError('PDF 需要密码，当前仅支持公开可读资料。')
                if len(pdf) > 1000:
                    raise ValueError('PDF 超过 1000 页限制。')
                title = (pdf.metadata or {}).get('title') or ''
                segments, empty_pages, size = [], [], 0
                for number, page in enumerate(pdf, 1):
                    text = page.get_text(sort=True).strip()
                    if not text:
                        empty_pages.append(number)
                        continue
                    size += len(text)
                    if size > MAX_TEXT:
                        raise ValueError('提取文字超过 300 万字符限制。')
                    segments.append((f'PDF 第 {number} 页', number, 1, text))
                    if spec_rows is not None:
                        from .datasheets import page_specs
                        spec_rows.extend(page_specs(page, text))
                if not segments:
                    raise ValueError('PDF 无可提取文字，需要 OCR；当前未启用 OCR。')
                warnings = [f'以下 PDF 页无可提取文字，未索引：{empty_pages}'] if empty_pages else []
                warnings.append('仅提取文字，电路图、曲线和表格布局需对照原文。')
                return title, segments, 'pdf', len(pdf), warnings
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(f'PDF 解析失败：{type(exc).__name__}。') from exc
    if mime not in ('text/html', 'application/xhtml+xml', 'text/plain', 'text/markdown'):
        raise ValueError(f'不支持的云端内容类型：{mime or "未声明"}。')
    try:
        from bs4 import BeautifulSoup, UnicodeDammit
    except ImportError as exc:
        raise ValueError('读取网页请先安装：python -m pip install -r requirements/cloud.txt') from exc
    charset = re.search(r'charset=["\']?([\w-]+)', content_type, re.I)
    text = UnicodeDammit(data, known_definite_encodings=[charset[1]] if charset else []).unicode_markup
    if text is None:
        raise ValueError('无法解码云端正文。')
    title = ''
    if mime in ('text/html', 'application/xhtml+xml'):
        soup = BeautifulSoup(text, 'html.parser')
        title = soup.title.get_text(' ', strip=True) if soup.title else ''
        for element in soup(['script', 'style', 'nav', 'header', 'footer', 'noscript', 'form', 'svg']):
            element.decompose()
        root = soup.find('main') or soup.find('article') or soup.body or soup
        # Retain link targets so the Agent can open linked datasheets as a second step.
        for anchor in root.find_all('a', href=True):
            href = anchor['href']
            if href.startswith(('https://', '/', './', '../')):
                anchor.append(f' ({urljoin(base_url, href)})')
        text = root.get_text('\n', strip=True)
    if not text.strip():
        raise ValueError('网页没有可提取正文，可能需要登录、JavaScript 或人工验证。')
    if len(text) > MAX_TEXT:
        raise ValueError('提取文字超过 300 万字符限制。')
    # Preserve headings and line positions of the extracted snapshot.
    segments, block, heading, start = [], [], title or '网页正文', 1
    for line_number, line in enumerate(text.splitlines(), 1):
        block.append(line)
        if sum(map(len, block)) >= 1800:
            segments.append((heading, None, start, '\n'.join(block)))
            block, start = [], line_number + 1
    if block:
        segments.append((heading, None, start, '\n'.join(block)))
    return title, segments, 'html' if 'html' in mime else 'text', None, ['行号对应提取正文快照；不执行网页脚本。']


def fetch_document(url):
    data, content_type, final_url = download(url)
    spec_rows = []
    title, segments, kind, pages, warnings = extract(data, content_type, final_url, spec_rows)
    return {'source_url': url, 'url': final_url, 'title': title or urlsplit(final_url).path.rsplit('/', 1)[-1] or urlsplit(final_url).hostname,
            'document_title': title, 'content_type': content_type, 'kind': kind, 'pages': pages, 'warnings': warnings,
            'fetched_at': datetime.now(timezone.utc).isoformat(),
            'document_hash': hashlib.sha256(data).hexdigest(), 'spec_rows': spec_rows}, segments
