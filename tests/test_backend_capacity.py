import threading
import unittest
from app import create_app
from app.services.cache import BoundedCache


class CacheTest(unittest.TestCase):
    def test_cache_expiry_and_copy(self):
        now = [0]; calls = []
        cache = BoundedCache(ttl=10, capacity=2, clock=lambda: now[0])
        def load(): calls.append(1); return [{'id': 1}]
        result = cache.get('x', load); result[0]['id'] = 999
        self.assertEqual(cache.get('x', load)[0]['id'], 1)
        self.assertEqual(len(calls), 1)
        now[0] = 11; cache.get('x', load)
        self.assertEqual(len(calls), 2)
        cache.get('y', load); cache.get('z', load)
        self.assertEqual(len(cache._items), 2)

    def test_coalesces_concurrent_requests_and_failures_not_cached(self):
        cache = BoundedCache(wait=2)
        started, release = threading.Event(), threading.Event()
        calls, results = [], []
        def load():
            calls.append(1); started.set(); release.wait(2); return [1]
        def run(): results.append(cache.get('key', load))
        first = threading.Thread(target=run); first.start(); self.assertTrue(started.wait(1))
        second = threading.Thread(target=run); second.start(); release.set()
        first.join(2); second.join(2)
        self.assertEqual(results, [[1], [1]])
        self.assertEqual(len(calls), 1)
        def fail(): raise OSError('offline')
        with self.assertRaises(OSError): cache.get('bad', fail)
        self.assertEqual(cache.get('bad', lambda: [2]), [2])

    def test_copying_cached_value_does_not_block_other_keys(self):
        copying, release = threading.Event(), threading.Event()
        should_block = [False]
        class SlowCopy:
            def __deepcopy__(self, memo):
                if should_block[0]:
                    copying.set()
                    release.wait(3)
                return SlowCopy()
        cache = BoundedCache()
        cache.get('slow', SlowCopy)
        should_block[0] = True
        thread = threading.Thread(target=lambda: cache.get('slow', SlowCopy))
        thread.start()
        try:
            self.assertTrue(copying.wait(1))
            finished = threading.Event()
            other = threading.Thread(target=lambda: (cache.get('other', lambda: 42), finished.set()))
            other.start()
            self.assertTrue(finished.wait(1), 'Cópia de uma chave bloqueou as demais')
            other.join(1)
        finally:
            release.set()
            thread.join(2)

    def test_route_cache_and_gate(self):
        class Source:
            prefix = None
            def __init__(self): self.calls = 0
            def search(self, kind, query): self.calls += 1; return [{'id': 'tt1', 'name': query, 'type': kind}]
        source = Source(); app = create_app([source]); app.config['ENABLE_CATALOGS'] = True; client = app.test_client()
        for _ in range(2):
            self.assertEqual(client.get('/catalog/movie/kydra-search/search=Teste.json').status_code, 200)
        self.assertEqual(source.calls, 1)
        gate = app.extensions['heavy_gate']
        # Esgota a capacidade real do portão, qualquer que seja ela.
        held = 0
        while gate.acquire(blocking=False):
            held += 1
        self.assertGreater(held, 0)
        try:
            response = client.get('/stream/movie/tt123.json')
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.headers['Retry-After'], '2')
            self.assertEqual(client.get('/health').status_code, 200)
        finally:
            for _ in range(held): gate.release()
        self.assertEqual(client.get('/catalog/movie/kydra-search/search=Teste.json').status_code, 200)
