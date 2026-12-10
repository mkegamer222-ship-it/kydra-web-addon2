import unittest
from unittest.mock import patch
from app import create_app
from app.security.limits import RateLimiter


class RateLimitTest(unittest.TestCase):
    def test_rate_limit_and_expiry(self):
        now = [0.0]
        limiter = RateLimiter(clock=lambda: now[0])
        self.assertTrue(limiter.allow('1.1.1.1', 'stream', 2))
        self.assertTrue(limiter.allow('1.1.1.1', 'stream', 2))
        self.assertFalse(limiter.allow('1.1.1.1', 'stream', 2))
        self.assertTrue(limiter.allow('2.2.2.2', 'stream', 2))
        now[0] = 60
        self.assertTrue(limiter.allow('1.1.1.1', 'stream', 2))

    def test_media_scope_can_disable_global_limit(self):
        limiter = RateLimiter()
        self.assertTrue(limiter.allow('1.1.1.1', 'media', 2, global_limit=0))
        self.assertTrue(limiter.allow('1.1.1.1', 'media', 2, global_limit=0))
        self.assertFalse(limiter.allow('1.1.1.1', 'media', 2, global_limit=0))
        self.assertTrue(limiter.allow('1.1.1.1', 'stream', 2, global_limit=1))

    def test_capacity_does_not_evict_active_clients(self):
        now = [0.0]
        limiter = RateLimiter(clock=lambda: now[0], max_clients=1)
        self.assertTrue(limiter.allow('a', 'stream', 1))
        self.assertFalse(limiter.allow('b', 'stream', 1))
        now[0] = 60
        self.assertTrue(limiter.allow('b', 'stream', 1))


class SecurityTest(unittest.TestCase):
    def setUp(self):
        self.app = create_app([])
        self.app.config.update(STREAM_RATE_LIMIT=2, METADATA_RATE_LIMIT=2, GLOBAL_RATE_LIMIT=10)
        self.client = self.app.test_client()

    def test_security_and_protocol(self):
        home = self.client.get('/')
        self.assertIn("frame-ancestors 'none'", home.headers['Content-Security-Policy'])
        self.assertEqual(home.headers['X-Content-Type-Options'], 'nosniff')
        self.assertNotIn('Access-Control-Allow-Origin', home.headers)
        manifest = self.client.get('/manifest.json')
        self.assertEqual(manifest.headers['Access-Control-Allow-Origin'], '*')
        response = self.client.get('/stream/movie/invalid.json')
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        self.assertEqual(response.headers['Access-Control-Allow-Origin'], '*')
        self.assertEqual(self.client.get('/health').json['status'], 'online')

    def test_head_does_not_call_source_and_limit_applies(self):
        self.assertEqual(self.client.head('/stream/movie/tt123.json').status_code, 405)
        self.assertEqual(self.client.get('/stream/movie/invalid.json').status_code, 200)
        self.assertEqual(self.client.get('/stream/movie/invalid.json').status_code, 200)
        response = self.client.get('/stream/movie/invalid.json')
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers['Retry-After'], '60')
        self.assertEqual(response.headers['Access-Control-Allow-Origin'], '*')
        self.assertEqual(self.client.get('/health').status_code, 200)

    def test_proxy_header_is_not_trusted_by_default(self):
        with patch.dict('os.environ', {'TRUST_PROXY_HOPS': '0'}):
            app = create_app([])
        app.config['STREAM_RATE_LIMIT'] = 1
        client = app.test_client()
        self.assertEqual(client.get('/stream/movie/invalid.json', headers={'X-Forwarded-For': '1.2.3.4'}).status_code, 200)
        self.assertEqual(client.get('/stream/movie/invalid.json', headers={'X-Forwarded-For': '5.6.7.8'}).status_code, 429)


if __name__ == '__main__':
    unittest.main()
