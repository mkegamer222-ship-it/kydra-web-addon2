import json
import unittest
from unittest.mock import Mock, patch

from app import create_app
from app.services.bandwidth import BandwidthMeter


class Source:
    prefix = 'fake'
    display_name = 'Teste'

    def search(self, kind, query):
        return [{'id': 'fake:1', 'type': kind, 'name': 'Ação 🎬 ' + query}]


class BrokenSource:
    prefix = 'broken'

    def search(self, kind, query):
        raise RuntimeError('offline')


class BandwidthSavingsTest(unittest.TestCase):
    def client(self, sources):
        with patch.dict('os.environ', {'KYDRA_WARMUP': '0', 'KYDRA_DISK_CACHE': '0'}):
            return create_app(sources).test_client()

    def test_compact_utf8_json_preserves_values(self):
        client = self.client([Source()])
        r = client.get('/catalog/movie/kydra-search/search=Teste.json')
        self.assertEqual(r.json['metas'][0]['name'], 'Ação 🎬 Teste')
        self.assertIn('Ação 🎬'.encode(), r.data)
        ascii_representation = json.dumps(r.json, ensure_ascii=True, separators=(',', ':')).encode()
        self.assertLess(len(r.data), len(ascii_representation))

    def test_complete_catalog_is_private_and_conditional_across_encodings(self):
        client = self.client([Source()])
        path = '/catalog/movie/kydra-search/search=Teste.json'
        first = client.get(path, headers={'Accept-Encoding': 'gzip', 'Origin': 'https://web.stremio.com'})
        self.assertEqual(first.headers['Cache-Control'], 'private, max-age=30')
        self.assertTrue(first.headers['ETag'].startswith('W/'))
        again = client.get(path, headers={'Accept-Encoding': 'br', 'If-None-Match': first.headers['ETag'],
                                         'Origin': 'https://web.stremio.com'})
        self.assertEqual(again.status_code, 304)
        self.assertEqual(again.data, b'')
        self.assertIn('Accept-Encoding', again.vary)
        self.assertIn('Origin', again.vary)
        self.assertEqual(again.headers['Cache-Control'], 'private, max-age=30')

    def test_partial_and_empty_catalog_are_not_cached_by_clients(self):
        for sources in ([Source(), BrokenSource()], [BrokenSource()], []):
            client = self.client(sources)
            for _ in range(2):
                r = client.get('/catalog/movie/kydra-search/search=Teste.json')
                self.assertEqual(r.headers['Cache-Control'], 'no-store')
                self.assertNotIn('ETag', r.headers)
        client = self.client([Source()])
        self.assertEqual(client.get('/stream/movie/invalid.json').headers['Cache-Control'], 'no-store')

    def test_aggregate_meter_counts_compressed_bytes_without_identifiers(self):
        now = [0]
        logger = Mock()
        meter = BandwidthMeter(logger, interval=10, clock=lambda: now[0])
        response = Mock(status_code=200, content_length=123, headers={'Content-Encoding': 'gzip'})
        meter.record('/meta/movie/sensitive-id.json', 'GET', response)
        now[0] = 10
        meter.record('/static/img/kydra-logo.png', 'HEAD', response)
        logged = logger.warning.call_args.args
        self.assertIn('meta:req=1,bytes=123', logged[2])
        self.assertIn('gzip=123', logged[2])
        self.assertIn('logo:req=1,bytes=0', logged[2])
        self.assertNotIn('sensitive-id', str(logged))

    def test_meter_runs_after_compression(self):
        with patch.dict('os.environ', {'KYDRA_WARMUP': '0', 'KYDRA_BANDWIDTH_METRICS': '1'}):
            app = create_app([Source()])
        response = app.test_client().get('/', headers={'Accept-Encoding': 'br'})
        self.assertEqual(response.headers['Content-Encoding'], 'br')
        self.assertEqual(app.extensions['bandwidth_meter'].groups['home'][1], len(response.data))


if __name__ == '__main__':
    unittest.main()
