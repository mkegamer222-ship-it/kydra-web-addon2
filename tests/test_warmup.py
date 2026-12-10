"""Warm-up opcional de boot e limite de tamanho do BoundedCache."""
import io
import json
import os
import unittest
from unittest.mock import patch

from app.services.cache import BoundedCache
from app.warmup import start_warmup, warmup_enabled


class WarmupTest(unittest.TestCase):
    def test_disabled_by_default(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop('KYDRA_WARMUP', None)
            self.assertFalse(warmup_enabled())

    def test_enabled_flag(self):
        with patch.dict(os.environ, {'KYDRA_WARMUP': '1'}):
            self.assertTrue(warmup_enabled())

    def test_warmup_touches_sources_and_cinemeta(self):
        class FakeLive:
            prefix = 'kydratv'
            supports_tv = True
            def __init__(self): self.catalog_calls = 0
            def catalog(self, kind, **kwargs):
                self.catalog_calls += 1
                return []

        class FakeZap:
            prefix = 'kydra1'
            def __init__(self): self.logins = 0
            def _get_client(self):
                self.logins += 1
                return object()

        live, zap = FakeLive(), FakeZap()
        app = type('App', (), {'config': {'SOURCES': [live, zap]}})()
        payload = json.dumps({'meta': {'id': 'tt1', 'type': 'movie', 'name': 'X'}}).encode()
        with patch.dict(os.environ, {'KYDRA_WARMUP': '1'}), \
             patch('app.services.cinemeta.urlopen') as opener, \
             patch('app.services.cinemeta.lookup', wraps=None) as lookup:
            # lookup real chamaria o urlopen; aqui devolvemos o payload direto.
            opener.return_value.__enter__.return_value = io.BytesIO(payload)
            thread = start_warmup(app)
            self.assertIsNotNone(thread)
            thread.join(5)
            self.assertFalse(thread.is_alive())
        self.assertEqual(live.catalog_calls, 1)
        self.assertEqual(zap.logins, 1)


class BoundedCacheLimitTest(unittest.TestCase):
    def test_oversized_value_is_not_stored(self):
        cache = BoundedCache(ttl=60, capacity=4, max_value_bytes=100)
        calls = []
        big = b'x' * 500
        self.assertEqual(cache.get('big', lambda: (calls.append(1), big)[1]), big)
        cache.get('big', lambda: (calls.append(1), big)[1])
        self.assertEqual(len(calls), 2, 'valor grande não deve ser retido')

        small = b'y' * 10
        cache.get('small', lambda: (calls.append(1), small)[1])
        cache.get('small', lambda: (calls.append(1), small)[1])
        self.assertEqual(len(calls), 3, 'valor pequeno continua em cache')


if __name__ == '__main__':
    unittest.main()
