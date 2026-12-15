import json
import unittest
from unittest.mock import patch

from app import create_app
from app.services.cache import BoundedCache
from app.services.remote_cache import LayeredCache, RemoteCache, MAX_VALUE_BYTES


class Response:
    status = 200
    def __init__(self, value):
        self.data = json.dumps({'result': value}).encode()
    def read(self, size):
        return self.data[:size]
    def close(self):
        pass
    def release_conn(self):
        pass


class Pool:
    def __init__(self):
        self.data = {}
        self.calls = []
        self.fail = False
    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        if self.fail:
            raise OSError('sensitive error')
        command = json.loads(kwargs['body'])
        if command[0] == 'GET':
            return Response(self.data.get(command[1]))
        self.data[command[1]] = command[2]
        return Response('OK')


class RemoteCacheTest(unittest.TestCase):
    def setUp(self):
        self.pool = Pool()
        self.cache = RemoteCache('https://example.upstash.io', 'secret', pool=self.pool)

    def test_shared_across_process_caches(self):
        first = BoundedCache(disk=LayeredCache(None, self.cache), disk_ns='metadata')
        self.assertEqual(first.get(('movie', 'tt1'), lambda: {'name': 'Teste'}), {'name': 'Teste'})
        second = BoundedCache(disk=LayeredCache(None, self.cache), disk_ns='metadata')
        self.assertEqual(second.get(('movie', 'tt1'), lambda: self.fail('cache miss')), {'name': 'Teste'})
        cmd = json.loads(self.pool.calls[1][2]['body'])
        self.assertEqual(cmd[-2:], ['EX', 86400])
        self.assertNotIn('tt1', cmd[1])
        self.assertEqual(self.cache.stats()['hits'], 1)

    def test_failure_falls_back_and_cools_down(self):
        self.pool.fail = True
        layer = BoundedCache(disk=LayeredCache(None, self.cache), disk_ns='metadata')
        self.assertEqual(layer.get('key', lambda: {'id': 1}), {'id': 1})
        self.assertEqual(len(self.pool.calls), 1)
        self.assertTrue(self.cache.stats()['degraded'])

    def test_local_hit_and_oversize(self):
        class Local:
            def get(self, key): return {'local': True}
        self.assertEqual(LayeredCache(Local(), self.cache).get('key'), {'local': True})
        self.cache.set('key', 'x' * MAX_VALUE_BYTES, 60)
        self.assertEqual(self.pool.calls, [])

    def test_url_validation(self):
        for url in ['http://example.upstash.io', 'https://upstash.io.evil.com',
                    'https://user@example.upstash.io', 'https://example.upstash.io/path']:
            with self.assertRaises(ValueError):
                RemoteCache(url, 'secret')

    def test_application_wiring_and_streams_not_persisted(self):
        class Source:
            prefix = 'f'
            def meta(self, kind, identifier):
                return {'id': 'f:' + identifier, 'type': kind, 'name': 'Teste'}
            def streams(self, kind, identifier, season, episode):
                return [{'url': 'https://example.com/video.mp4'}]
        with patch.dict('os.environ', {'UPSTASH_REDIS_REST_URL': 'https://example.upstash.io',
                                     'UPSTASH_REDIS_REST_TOKEN': 'secret', 'KYDRA_DISK_CACHE': '0'}):
            with patch('app.RemoteCache', return_value=self.cache):
                client = create_app([Source()]).test_client()
        self.assertEqual(client.get('/meta/movie/f:1.json').status_code, 200)
        calls = len(self.pool.calls)
        self.assertGreater(calls, 0)
        client.get('/stream/movie/f:1.json')
        self.assertEqual(len(self.pool.calls), calls)
        status = client.get('/status.json').get_json()
        self.assertTrue(status['remote_cache']['enabled'])
        self.assertNotIn('secret', json.dumps(status))

class MetadataHttpCacheTest(unittest.TestCase):
    def test_only_successful_metadata_is_publicly_cacheable(self):
        class Source:
            prefix = 'f'
            def meta(self, kind, identifier):
                return {'id': 'f:' + identifier, 'name': 'Teste'} if identifier == '1' else None
        client = create_app([Source()]).test_client()
        self.assertEqual(client.get('/meta/movie/f:1.json').headers.get('Cache-Control'),
                         'public, max-age=300')
        self.assertEqual(client.get('/meta/movie/f:2.json').headers.get('Cache-Control'), 'no-store')
        self.assertEqual(client.get('/stream/movie/f:1.json').headers.get('Cache-Control'), 'no-store')


if __name__ == '__main__':
    unittest.main()
