"""Controles de tráfego e restrição de uso por páginas externas."""
import unittest
from unittest.mock import patch

from app import create_app


class ProbeSource:
    prefix = 'fake'
    display_name = 'Fonte'

    def __init__(self):
        self.calls = 0

    def probe(self):
        self.calls += 1
        return {'ok': True}


class BandwidthProtectionTest(unittest.TestCase):
    def setUp(self):
        with patch.dict('os.environ', {'KYDRA_WARMUP': '0',
                                      'KYDRA_ALLOWED_ADDON_ORIGINS': ''}):
            self.app = create_app([])
        self.client = self.app.test_client()

    def test_browser_origins_and_native_clients(self):
        for origin in ('https://web.stremio.com', 'https://app.strem.io',
                       'https://web.nuvioapp.space', 'http://localhost', 'null'):
            for path in ('/manifest.json', '/stream/movie/invalid.json',
                         '/meta/movie/invalid.json', '/catalog/movie/invalid.json'):
                with self.subTest(origin=origin, path=path):
                    response = self.client.get(path, headers={'Origin': origin})
                    self.assertNotEqual(response.status_code, 403)
                    self.assertEqual(response.headers['Access-Control-Allow-Origin'], origin)
                    self.assertIn('Origin', response.vary)
        self.assertEqual(self.client.get('/manifest.json').headers['Access-Control-Allow-Origin'], '*')

    def test_untrusted_origin_and_preflight_blocked_before_provider_work(self):
        for origin in ('https://web.stremio.com.evil.test', 'https://evil.test',
                       'https://user@web.stremio.com', 'https://web.stremio.com/path'):
            for method in ('get', 'options'):
                response = getattr(self.client, method)('/stream/movie/tt123.json',
                                                        headers={'Origin': origin})
                self.assertEqual(response.status_code, 403)
                self.assertNotIn('Access-Control-Allow-Origin', response.headers)
                self.assertNotIn('Access-Control-Max-Age', response.headers)
                self.assertIn('no-store', response.headers['Cache-Control'])
                self.assertIn('Origin', response.vary)

    def test_allowed_origin_preflight(self):
        response = self.client.options('/stream/movie/tt123.json', headers={
            'Origin': 'https://web.stremio.com',
            'Access-Control-Request-Method': 'GET',
            'Access-Control-Request-Headers': 'Range',
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers['Access-Control-Allow-Origin'], 'https://web.stremio.com')
        self.assertIn('GET', response.headers['Access-Control-Allow-Methods'])
        self.assertIn('Range', response.headers['Access-Control-Allow-Headers'])
        self.assertEqual(response.headers['Access-Control-Max-Age'], '600')
        self.assertIn('Access-Control-Request-Headers', response.vary)

    def test_configured_origin_is_exact(self):
        with patch.dict('os.environ', {'KYDRA_ALLOWED_ADDON_ORIGINS': 'https://tv.example.org',
                                      'KYDRA_WARMUP': '0'}):
            client = create_app([]).test_client()
        self.assertEqual(client.get('/manifest.json', headers={'Origin': 'https://tv.example.org'}).status_code, 200)
        self.assertEqual(client.get('/manifest.json', headers={'Origin': 'https://evil.tv.example.org'}).status_code, 403)

    def test_public_rate_limit_is_separate_from_stream_limit(self):
        self.app.config.update(PUBLIC_RATE_LIMIT=2, PUBLIC_GLOBAL_RATE_LIMIT=10)
        self.assertEqual(self.client.get('/manifest.json').status_code, 200)
        self.assertEqual(self.client.get('/static/img/kydra-logo.png').status_code, 200)
        limited = self.client.get('/')
        self.assertEqual(limited.status_code, 429)
        self.assertEqual(limited.headers['Retry-After'], '60')
        self.assertEqual(limited.headers['Cache-Control'], 'no-store')
        self.assertEqual(self.client.get('/stream/movie/invalid.json').status_code, 200)
        self.assertEqual(self.client.get('/health').status_code, 200)

    def test_unused_large_assets_are_not_served_and_active_assets_cache(self):
        for filename in ('hero.png', 'hero-web.webp'):
            self.assertEqual(self.client.get('/static/img/' + filename).status_code, 404)
        response = self.client.get('/static/img/hero-green.webp')
        self.assertIn('max-age=86400', response.headers['Cache-Control'])
        not_modified = self.client.get('/static/img/hero-green.webp',
                                       headers={'If-None-Match': response.headers['ETag']})
        self.assertEqual(not_modified.status_code, 304)
        self.assertEqual(not_modified.data, b'')
        response.close()
        not_modified.close()

    def test_disabled_status_does_not_probe_providers(self):
        source = ProbeSource()
        with patch.dict('os.environ', {'KYDRA_STATUS': '0', 'KYDRA_WARMUP': '0'}):
            client = create_app([source]).test_client()
        for path in ('/status.json', '/status/sources.json?force=1'):
            self.assertEqual(client.get(path).status_code, 404)
        self.assertEqual(source.calls, 0)
        self.assertEqual(client.get('/health').status_code, 200)


if __name__ == '__main__':
    unittest.main()
