"""Compressão gzip das respostas quando o cliente aceita."""
import gzip
import brotli
import unittest

from app import create_app


class CompressibleSource:
    prefix = 'f'
    display_name = 'Fonte'

    def meta(self, kind, identifier):
        return {'id': f'f:{identifier}', 'type': kind, 'name': 'Título',
                'description': 'Descrição longa ' * 200}

    def search(self, kind, query):
        return [{'id': 'tt1', 'type': kind, 'name': query}]


class CompressionTest(unittest.TestCase):
    def setUp(self):
        self.client = create_app([CompressibleSource()]).test_client()

    def test_json_is_gzipped_when_accepted(self):
        plain = self.client.get('/meta/movie/f:1.json')
        self.assertGreater(len(plain.data), 1024)
        self.assertIsNone(plain.headers.get('Content-Encoding'))

        response = self.client.get('/meta/movie/f:1.json',
                                   headers={'Accept-Encoding': 'gzip'})
        self.assertEqual(response.headers['Content-Encoding'], 'gzip')
        self.assertIn('Accept-Encoding', response.vary)
        self.assertIn('Origin', response.vary)
        self.assertEqual(gzip.decompress(response.data), plain.data)

    def test_not_compressed_without_accept_encoding(self):
        response = self.client.get('/meta/movie/f:1.json',
                                   headers={'Accept-Encoding': 'deflate'})
        self.assertIsNone(response.headers.get('Content-Encoding'))

    def test_small_and_binary_responses_untouched(self):
        health = self.client.get('/health', headers={'Accept-Encoding': 'gzip'})
        self.assertLess(len(health.data), 1024)
        self.assertIsNone(health.headers.get('Content-Encoding'))

        image = self.client.get('/static/img/kydra-icon-192.png',
                                headers={'Accept-Encoding': 'gzip'})
        self.assertEqual(image.status_code, 200)
        self.assertIsNone(image.headers.get('Content-Encoding'))
        image.close()

    def test_brotli_negotiation_and_roundtrip(self):
        for path in ('/', '/manifest.json', '/static/css/home.css', '/meta/movie/f:1.json'):
            with self.subTest(path=path):
                plain = self.client.get(path)
                response = self.client.get(path, headers={'Accept-Encoding': 'br, gzip'})
                self.assertEqual(response.headers.get('Content-Encoding'), 'br')
                self.assertEqual(brotli.decompress(response.data), plain.data)
                self.assertEqual(int(response.headers['Content-Length']), len(response.data))
                self.assertIn('Accept-Encoding', response.vary)
                plain.close()
                response.close()

    def test_encoding_weights_and_rejections(self):
        for header, expected in (('br;q=0.2, gzip;q=1', 'gzip'),
                                 ('br;q=1, gzip;q=0.2', 'br'),
                                 ('br;q=0, gzip;q=0', None),
                                 ('br;q=0, *;q=1', 'gzip')):
            for path in ('/', '/static/css/home.css', '/meta/movie/f:1.json'):
                with self.subTest(header=header, path=path):
                    response = self.client.get(path, headers={'Accept-Encoding': header})
                    self.assertEqual(response.headers.get('Content-Encoding'), expected)
                    response.close()

    def test_static_head_matches_get_representation(self):
        path = '/static/css/home.css'
        for encoding in ('br', 'gzip', 'identity'):
            get = self.client.get(path, headers={'Accept-Encoding': encoding})
            head = self.client.head(path, headers={'Accept-Encoding': encoding})
            self.assertEqual(head.headers.get('Content-Encoding'), get.headers.get('Content-Encoding'))
            self.assertEqual(head.headers['Content-Length'], get.headers['Content-Length'])
            self.assertEqual(head.data, b'')
            get.close()
            head.close()

    def test_brotli_conditional_requests(self):
        for path in ('/', '/manifest.json', '/static/css/home.css', '/meta/movie/f:1.json'):
            first = self.client.get(path, headers={'Accept-Encoding': 'br'})
            unchanged = self.client.get(path, headers={'Accept-Encoding': 'br',
                                        'If-None-Match': first.headers['ETag']})
            self.assertEqual(unchanged.status_code, 304)
            self.assertEqual(unchanged.data, b'')
            self.assertIn('Accept-Encoding', unchanged.vary)
            first.close()
            unchanged.close()

    def test_static_text_compression_and_conditional_requests(self):
        for path in ('/static/css/home.css', '/static/js/home.js'):
            plain = self.client.get(path)
            compressed = self.client.get(path, headers={'Accept-Encoding': 'gzip'})
            self.assertEqual(compressed.headers.get('Content-Encoding'), 'gzip')
            self.assertEqual(gzip.decompress(compressed.data), plain.data)
            self.assertLess(len(compressed.data), len(plain.data))
            self.assertIn('Accept-Encoding', plain.vary)
            self.assertTrue(compressed.headers['ETag'].startswith('W/'))
            unchanged = self.client.get(path, headers={
                'Accept-Encoding': 'gzip', 'If-None-Match': compressed.headers['ETag']})
            self.assertEqual(unchanged.status_code, 304)
            self.assertIn('Accept-Encoding', unchanged.vary)
            partial = self.client.get(path, headers={'Accept-Encoding': 'gzip', 'Range': 'bytes=0-20'})
            self.assertEqual(partial.status_code, 206)
            self.assertNotIn('Content-Encoding', partial.headers)
            self.assertEqual(partial.data, plain.data[:21])
            plain.close()
            compressed.close()
            unchanged.close()
            partial.close()

    def test_home_html_is_gzipped(self):
        plain = self.client.get('/')
        response = self.client.get('/', headers={'Accept-Encoding': 'gzip'})
        self.assertEqual(response.headers['Content-Encoding'], 'gzip')
        self.assertEqual(gzip.decompress(response.data), plain.data)

class BandwidthTest(unittest.TestCase):
    def setUp(self):
        self.client = create_app([CompressibleSource()]).test_client()

    def test_quality_zero_and_vary_on_both_representations(self):
        for path in ('/', '/meta/movie/f:1.json'):
            plain = self.client.get(path, headers={'Accept-Encoding': 'gzip;q=0'})
            self.assertNotIn('Content-Encoding', plain.headers)
            self.assertIn('Accept-Encoding', plain.vary)
            compressed = self.client.get(path, headers={'Accept-Encoding': 'gzip'})
            self.assertEqual(compressed.headers.get('Content-Encoding'), 'gzip')
            self.assertIn('Accept-Encoding', compressed.vary)
            self.assertEqual(gzip.decompress(compressed.data), plain.data)

    def test_conditional_home_and_manifest(self):
        for path in ('/', '/manifest.json'):
            first = self.client.get(path, headers={'Accept-Encoding': 'gzip'})
            self.assertIn('max-age=300', first.headers['Cache-Control'])
            self.assertIn('ETag', first.headers)
            unchanged = self.client.get(path, headers={
                'Accept-Encoding': 'gzip', 'If-None-Match': first.headers['ETag']})
            self.assertEqual(unchanged.status_code, 304)
            self.assertEqual(unchanged.data, b'')
            if 'Accept-Encoding' in first.vary:
                self.assertIn('Accept-Encoding', unchanged.vary)

    def test_logo_is_small(self):
        logo = self.client.get('/static/img/kydra-logo.png')
        self.assertLess(len(logo.data), 85_000)
        logo.close()


if __name__ == '__main__':
    unittest.main()
