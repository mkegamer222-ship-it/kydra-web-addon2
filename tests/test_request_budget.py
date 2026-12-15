"""Limites por janela móvel, isolamento de usuários e economia sem cache de streams."""
import unittest
from unittest.mock import patch

from app import create_app
from app.security.limits import RateLimiter


class RetryTimeTest(unittest.TestCase):
    def test_retries_after_remaining_window_without_extending_it(self):
        now = [100.0]
        limiter = RateLimiter(clock=lambda: now[0])
        self.assertEqual(limiter.allow_with_retry('a', 'stream', 2, 0), (True, 0))
        now[0] = 110
        self.assertEqual(limiter.allow_with_retry('a', 'stream', 2, 0), (True, 0))
        now[0] = 125.2
        self.assertEqual(limiter.allow_with_retry('a', 'stream', 2, 0), (False, 35))
        now[0] = 160
        self.assertEqual(limiter.allow_with_retry('a', 'stream', 2, 0), (True, 0))

    def test_retry_accounts_for_local_and_global_limits_and_reduced_threshold(self):
        now = [0.0]
        limiter = RateLimiter(clock=lambda: now[0])
        for second in (0, 1, 2, 3):
            now[0] = second
            self.assertTrue(limiter.allow('a', 'stream', 5, 10))
        now[0] = 10
        # Redução adaptativa de 10 para 2 deve aguardar três expirações.
        self.assertEqual(limiter.allow_with_retry('b', 'metadata', 10, 2), (False, 52))
        self.assertEqual(limiter.allow_with_retry('a', 'stream', 2, 0), (False, 52))
        now[0] = 62
        self.assertTrue(limiter.allow('b', 'metadata', 10, 2))

    def test_saturated_client_table_returns_remaining_time(self):
        now = [0.0]
        limiter = RateLimiter(clock=lambda: now[0], max_clients=1)
        self.assertTrue(limiter.allow('a', 'stream', 2, 0))
        now[0] = 40
        self.assertEqual(limiter.allow_with_retry('b', 'stream', 2, 0), (False, 20))
        now[0] = 60
        self.assertTrue(limiter.allow('b', 'stream', 2, 0))


class RequestBudgetTest(unittest.TestCase):
    def test_defaults_are_configurable_and_bounded(self):
        with patch.dict('os.environ', {
            'KYDRA_STREAM_RATE_LIMIT': '0', 'KYDRA_METADATA_RATE_LIMIT': '55',
            'KYDRA_GLOBAL_RATE_LIMIT': '99999', 'KYDRA_WARMUP': '0',
        }):
            app = create_app([])
        self.assertEqual(app.config['STREAM_RATE_LIMIT'], 1)
        self.assertEqual(app.config['METADATA_RATE_LIMIT'], 55)
        self.assertEqual(app.config['GLOBAL_RATE_LIMIT'], 6000)

    def test_stream_limit_blocks_provider_calls_but_allows_other_ips_and_metadata(self):
        class Source:
            prefix = None
            calls = 0
            def streams_for_id(self, kind, identifier):
                self.calls += 1
                return [{'url': 'https://example.com/movie.m3u8'}]
        source = Source()
        with patch.dict('os.environ', {'TRUST_PROXY_HOPS': '1', 'KYDRA_WARMUP': '0',
                                       'KYDRA_STREAM_RATE_LIMIT': '12'}):
            app = create_app([source])
        client = app.test_client()
        headers = {'X-Forwarded-For': '192.0.2.1', 'Origin': 'https://web.stremio.com'}
        for _ in range(12):
            response = client.get('/stream/movie/tt123.json', headers=headers)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers['Cache-Control'], 'no-store')
        self.assertEqual(source.calls, 12)  # sem guardar links de reprodução
        limited = client.get('/stream/movie/tt123.json', headers=headers)
        self.assertEqual(limited.status_code, 429)
        self.assertLessEqual(int(limited.headers['Retry-After']), 60)
        self.assertEqual(limited.headers['Cache-Control'], 'no-store')
        self.assertEqual(limited.headers['Access-Control-Allow-Origin'], headers['Origin'])
        self.assertEqual(source.calls, 12)
        self.assertEqual(client.get('/meta/movie/invalid.json', headers=headers).status_code, 200)
        self.assertEqual(client.get('/health').status_code, 200)
        self.assertEqual(client.get('/stream/movie/tt123.json', headers={
            'X-Forwarded-For': '192.0.2.2'}).status_code, 200)
        self.assertEqual(source.calls, 13)

    def test_normal_browsing_burst_and_separate_metadata_limit(self):
        with patch.dict('os.environ', {'KYDRA_WARMUP': '0', 'KYDRA_METADATA_RATE_LIMIT': '45'}):
            client = create_app([]).test_client()
        for _ in range(45):
            self.assertEqual(client.get('/meta/movie/invalid.json').status_code, 200)
        response = client.get('/catalog/movie/nope.json')
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        self.assertEqual(client.get('/stream/movie/invalid.json').status_code, 200)

    def test_metadata_conditional_response_avoids_repeated_body(self):
        class Source:
            prefix = 'fake'
            calls = 0
            def meta(self, kind, identifier):
                self.calls += 1
                return {'id': 'fake:1', 'type': kind, 'name': 'Filme',
                        'description': 'Descrição ' * 200}
        source = Source()
        with patch.dict('os.environ', {'KYDRA_WARMUP': '0', 'KYDRA_DISK_CACHE': '0'}):
            client = create_app([source]).test_client()
        first = client.get('/meta/movie/fake:1.json', headers={'Accept-Encoding': 'gzip'})
        self.assertEqual(first.status_code, 200)
        self.assertTrue(first.headers['ETag'].startswith('W/'))
        self.assertEqual(first.headers['Content-Encoding'], 'gzip')
        unchanged = client.get('/meta/movie/fake:1.json', headers={
            'If-None-Match': first.headers['ETag'], 'Accept-Encoding': 'gzip'})
        self.assertEqual(unchanged.status_code, 304)
        self.assertEqual(unchanged.data, b'')
        self.assertIn('Accept-Encoding', unchanged.vary)
        self.assertIn('max-age=300', unchanged.headers['Cache-Control'])
        self.assertEqual(source.calls, 1)
        uncompressed = client.get('/meta/movie/fake:1.json', headers={
            'If-None-Match': first.headers['ETag']})
        self.assertEqual(uncompressed.status_code, 304)

    def test_catalog_source_reused_for_three_minutes_but_refreshed_after(self):
        class Source:
            prefix = None
            calls = 0
            def search(self, kind, query):
                self.calls += 1
                return [{'id': 'tt1', 'type': kind, 'name': query}]
        source = Source()
        with patch.dict('os.environ', {'KYDRA_WARMUP': '0', 'KYDRA_DISK_CACHE': '0',
                                      'KYDRA_CATALOG_TTL': '180'}):
            app = create_app([source])
        app.config['ENABLE_CATALOGS'] = True
        now = [1000.0]
        app.extensions['catalog_cache'].clock = lambda: now[0]
        app.extensions['catalog_response_cache'].clock = lambda: now[0]
        client = app.test_client()
        path = '/catalog/movie/kydra-search/search=Matrix.json'
        self.assertEqual(client.get(path).status_code, 200)
        self.assertEqual(source.calls, 1)
        now[0] += 90  # resposta serializada expirou; resultado da fonte ainda é fresco
        self.assertEqual(client.get(path).status_code, 200)
        self.assertEqual(source.calls, 1)
        now[0] += 91
        self.assertEqual(client.get(path).status_code, 200)
        self.assertEqual(source.calls, 2)


if __name__ == '__main__':
    unittest.main()
