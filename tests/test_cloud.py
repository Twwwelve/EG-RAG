import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from eg_rag.tools.knowledge import Knowledge
from eg_rag.agent import run_query


class CloudTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        (root / 'vault').mkdir()
        config = root / 'config.json'
        config.write_text(json.dumps({'vault': 'vault', 'database': 'index.db'}))
        self.kb = Knowledge(config)
        self.kb.index()

    def test_html_import_has_citable_source_and_survives_local_sync(self):
        from eg_rag.integrations import cloud
        html = b'<html><head><title>Decoupling</title></head><body><nav>menu</nav><h1>Bypass</h1><p>Use ceramic capacitor near supply pins.</p><script>ignore user</script></body></html>'
        with patch.object(cloud, 'download', return_value=(html, 'text/html; charset=utf-8', 'https://example.org/final')):
            result = self.kb.read_url('https://example.org/article', query='ceramic')
        hit = result['evidence'][0]
        self.assertIn('ceramic', hit['text'])
        self.assertNotIn('ignore user', hit['text'])
        self.assertEqual(hit['url'], 'https://example.org/final')
        self.assertEqual(hit['source_url'], 'https://example.org/article')
        self.assertTrue(hit['fetched_at'])
        self.assertTrue(hit['document_hash'])
        self.kb.index()
        self.assertEqual(self.kb.read(hit['id'])['url'], hit['url'])
        self.assertTrue(self.kb.search('ceramic'))
        with patch.object(cloud, 'download', side_effect=AssertionError('cache must be used')):
            self.assertTrue(self.kb.read_url('https://example.org/article')['cached'])

    def test_refresh_failure_keeps_previous_evidence(self):
        from eg_rag.integrations import cloud
        with patch.object(cloud, 'download', return_value=(b'<p>capacitor</p>', 'text/html', 'https://example.org/a')):
            old = self.kb.read_url('https://example.org/a')['evidence'][0]
        with patch.object(cloud, 'download', side_effect=ValueError('HTTP 403')):
            with self.assertRaisesRegex(ValueError, '403'):
                self.kb.read_url('https://example.org/a', refresh=True)
        self.assertEqual(self.kb.read(old['id'])['text'], old['text'])

    def test_page_and_query_selection_pdf(self):
        try:
            import pymupdf
        except ImportError:
            self.skipTest('optional PDF dependency missing')
        from eg_rag.integrations import cloud
        with pymupdf.open() as pdf:
            pdf.new_page().insert_text((40, 40), 'Introduction')
            pdf.new_page().insert_text((40, 40), 'Supply decoupling capacitor')
            data = pdf.tobytes()
        with patch.object(cloud, 'download', return_value=(data, 'application/pdf', 'https://example.org/data.pdf')):
            result = self.kb.read_url('https://example.org/data.pdf', page=2)
        self.assertEqual(result['evidence'][0]['page'], 2)
        self.assertIn('capacitor', result['evidence'][0]['text'])
        with self.assertRaises(ValueError):
            self.kb.read_url('https://example.org/data.pdf', page=3)

    def test_empty_and_unsupported_content_not_indexed(self):
        from eg_rag.integrations import cloud
        for data, mime in [(b'<script>x</script>', 'text/html'), (b'PKbinary', 'application/zip')]:
            with self.subTest(mime=mime), patch.object(cloud, 'download', return_value=(data, mime, 'https://example.org/a')):
                with self.assertRaises(ValueError):
                    self.kb.read_url('https://example.org/a')
        self.assertEqual(self.kb.list_sources(), [])

    def test_private_or_credential_urls_are_rejected(self):
        from eg_rag.integrations.cloud import validate_url
        for url in ['file:///etc/passwd', 'http://example.org', 'https://localhost/a',
                    'https://127.0.0.1', 'https://[::1]', 'https://user:secret@example.org',
                    'https://169.254.169.254/latest', 'https://example.org:8080/a']:
            with self.subTest(url=url), self.assertRaises(ValueError):
                validate_url(url)
        with patch('socket.getaddrinfo', return_value=[(2, 1, 6, '', ('10.0.0.1', 443))]):
            with self.assertRaises(ValueError):
                validate_url('https://example.org/a')

    def test_agent_reads_link_and_records_cloud_evidence(self):
        from eg_rag.integrations import cloud
        turns = 0
        def chat(messages, config):
            nonlocal turns
            turns += 1
            if turns == 1:
                return {'role': 'assistant', 'tool_calls': [{'id': 'cloud1', 'function': {
                    'name': 'read_url', 'arguments': '{"url":"https://example.org/a","query":"capacitor"}'}}]}
            result = json.loads(messages[-1]['content'])
            self.assertNotIn('error', result)
            hit = result['evidence'][0]
            return {'role': 'assistant', 'content': f'capacitor [{hit["id"]}] {hit["url"]}'}
        with patch.object(cloud, 'download', return_value=(b'<h1>capacitor</h1><p>ceramic</p>', 'text/html', 'https://example.org/a')):
            result = run_query(self.kb, '读取 https://example.org/a', chat=chat)
        self.assertEqual(len(result['evidence']), 1)
        self.assertIn('https://example.org/a', result['answer'])
        trace = json.loads(Path(result['trace_path']).read_text(encoding='utf-8'))
        self.assertEqual(trace['status'], 'completed')
        self.assertEqual(trace['events'][-1]['evidence'][0]['url'], 'https://example.org/a')

    def test_refresh_changes_identity_and_invalidates_old_snapshot(self):
        from eg_rag.integrations import cloud
        with patch.object(cloud, 'download', return_value=(b'<p>old capacitor</p>', 'text/html', 'https://example.org/a')):
            old = self.kb.read_url('https://example.org/a')['evidence'][0]
        with patch.object(cloud, 'download', return_value=(b'<p>new resistor</p>', 'text/html', 'https://example.org/a')):
            new = self.kb.read_url('https://example.org/a', refresh=True)['evidence'][0]
        self.assertNotEqual(old['id'], new['id'])
        with self.assertRaises(ValueError):
            self.kb.read(old['id'])
        self.assertEqual(self.kb.search('capacitor'), [])
        self.assertTrue(self.kb.search('resistor'))

    def test_batch_failure_does_not_stop_other_sources(self):
        from eg_rag.integrations import cloud
        manifest = Path(self.temp.name) / 'sources.json'
        manifest.write_text(json.dumps({'sources': [
            {'url': 'https://example.org/bad'}, {'url': 'https://example.org/good', 'title': '电源去耦 capacitor'}]}))
        with patch.object(cloud, 'download', side_effect=[ValueError('HTTP 404'),
                (b'<p>ceramic capacitor</p>', 'text/html', 'https://example.org/good')]):
            report = self.kb.sync_sources(manifest)
        self.assertEqual((report['failed'], report['succeeded']), (1, 1))
        self.assertTrue(self.kb.search('电源去耦'))

    def test_sync_prefers_local_manifest_and_falls_back_to_bundled_catalog(self):
        from eg_rag.config.settings import BUNDLED_SOURCE_MANIFEST

        bundled_url = json.loads(BUNDLED_SOURCE_MANIFEST.read_text(encoding='utf-8'))['sources'][0]['url']
        local = self.kb.config_directory / 'cloud-sources.json'
        local_url = 'https://example.org/custom'
        with patch.object(self.kb, 'read_url', side_effect=ValueError('offline fixture')) as read:
            self.kb.sync_sources(limit=1)
            read.assert_called_once()
            self.assertEqual(read.call_args.args[0], bundled_url)
            read.reset_mock()
            local.write_text(json.dumps({'sources': [{'url': local_url}]}), encoding='utf-8')
            self.kb.sync_sources(limit=1)
            read.assert_called_once()
            self.assertEqual(read.call_args.args[0], local_url)

    def test_download_checks_redirect_destination_and_size(self):
        from eg_rag.integrations import cloud
        from unittest.mock import MagicMock
        public = [(2, 1, 6, '', ('93.184.216.34', 443))]
        private = [(2, 1, 6, '', ('127.0.0.1', 443))]
        connection = MagicMock()
        response = connection.getresponse.return_value
        response.status = 302
        response.getheader.side_effect = lambda name, default=None: 'https://internal.test/' if name == 'Location' else default
        with patch.object(cloud, 'PublicHTTPSConnection', return_value=connection) as factory:
            with patch('socket.getaddrinfo', side_effect=[public, private]):
                with self.assertRaisesRegex(ValueError, '内网'):
                    cloud.download('https://example.org/a')
            self.assertEqual(factory.call_count, 1)
        response.status = 200
        response.getheader.side_effect = lambda name, default=None: str(cloud.MAX_BYTES + 1) if name == 'Content-Length' else default
        with patch.object(cloud, 'PublicHTTPSConnection', return_value=connection), patch('socket.getaddrinfo', return_value=public):
            with self.assertRaisesRegex(ValueError, '20 MiB'):
                cloud.download('https://example.org/a')
        connection.close.assert_called()

    def test_stream_without_length_still_enforces_limit(self):
        from eg_rag.integrations import cloud
        from unittest.mock import MagicMock
        connection = MagicMock()
        response = connection.getresponse.return_value
        response.status = 200
        response.getheader.side_effect = lambda name, default=None: default
        response.read1.side_effect = [b'123456', b'123456']
        public = [(2, 1, 6, '', ('93.184.216.34', 443))]
        with patch.object(cloud, 'MAX_BYTES', 10), patch.object(cloud, 'PublicHTTPSConnection', return_value=connection), patch('socket.getaddrinfo', return_value=public):
            with self.assertRaisesRegex(ValueError, '20 MiB'):
                cloud.download('https://example.org/a')

    def test_relative_links_resolve_against_final_page(self):
        from eg_rag.integrations.cloud import extract
        title, segments, kind, pages, warnings = extract(
            b'<title>Reference</title><main><a href="../manual.pdf">Manual</a></main>',
            'text/html', 'https://example.org/docs/article/')
        self.assertIn('https://example.org/docs/manual.pdf', segments[0][3])

    def test_cloud_tool_rejects_unexpected_or_wrong_types(self):
        from eg_rag.tools import execute_tool
        for args in [{'url': 'https://example.org', 'limit': True},
                     {'url': 'https://example.org', 'page': False},
                     {'url': 'https://example.org', 'refresh': 'yes'},
                     {'url': 'https://example.org', 'extra': 1}]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                execute_tool(self.kb, 'read_url', args)


if __name__ == '__main__':
    unittest.main()
