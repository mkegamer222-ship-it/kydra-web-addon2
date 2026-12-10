import threading
import unittest
from unittest.mock import patch

from app import create_app
from app.providers.zapptv.adapter import SourceOne


class PerformanceTest(unittest.TestCase):
    def test_repeated_provider_metadata_is_cached(self):
        class Source:
            prefix = 'cache'
            def __init__(self): self.calls = 0
            def meta(self, kind, identifier):
                self.calls += 1
                return {'id': f'cache:{identifier}', 'type': kind, 'name': 'Teste'}
        source = Source()
        client = create_app([source]).test_client()
        for _ in range(2):
            response = client.get('/meta/movie/cache:123.json')
            self.assertEqual(response.json['meta']['name'], 'Teste')
            self.assertEqual(response.json['cacheMaxAge'], 300)
        self.assertEqual(source.calls, 1)

    def test_catalog_sources_run_in_parallel_preserving_order(self):
        barrier = threading.Barrier(2)
        class Source:
            prefix = None
            def __init__(self, name): self.name = name
            def search(self, kind, query):
                barrier.wait(timeout=2)
                return [{'id': self.name, 'type': kind, 'name': self.name}]
        app = create_app([Source('Primeira'), Source('Segunda')])
        app.config['ENABLE_CATALOGS'] = True
        response = app.test_client().get('/catalog/movie/kydra-search/search=Teste.json')
        self.assertEqual([row['name'] for row in response.json['metas']], ['Primeira', 'Segunda'])
        self.assertEqual(response.json['cacheMaxAge'], 60)

    @patch('app.routes.metadata.lookup', return_value={'name': 'Teste'})
    def test_repeated_metadata_resolution_is_cached(self, lookup):
        class Source:
            prefix = None
            def streams_for_imdb(self, *args): return []
        client = create_app([Source()]).test_client()
        for _ in range(2): self.assertEqual(client.get('/stream/movie/tt123.json').status_code, 200)
        self.assertEqual(lookup.call_count, 1)

    @patch('app.routes.metadata.lookup', side_effect=[{}, {'name': 'Teste'}])
    def test_missing_metadata_not_cached(self, lookup):
        class Source:
            prefix = None
            def streams_for_imdb(self, *args): return [{'url': 'https://example.com/stream'}]
        client = create_app([Source()]).test_client()
        self.assertEqual(client.get('/stream/movie/tt123.json').json['streams'], [])
        self.assertEqual(len(client.get('/stream/movie/tt123.json').json['streams']), 2)
        self.assertEqual(lookup.call_count, 2)

    def test_zapzap_series_does_not_fetch_same_detail_twice(self):
        class Client:
            def __init__(self): self.details = 0
            def search_items(self, title, count=20): return [{'resid': '12', 'title': 'Série'}]
            def detail_info(self, resid):
                self.details += 1
                return {'found': True, 'resid': '12', 'title': 'Série', 'is_series': True, 'season': 1}
            def episodes_items(self, resid): return [{'num': 1, 'resid': '34'}]
            def playback_info(self, resid, ep):
                return {'code': 200, 'streams': [{'url': 'https://example.com/a.mp4'}]}
        source = SourceOne(); source._client = Client()
        self.assertEqual(len(source.streams_for_imdb('series', {'name': 'Série'}, '1', '1')), 1)
        self.assertEqual(source._client.details, 1)

    def test_zapzap_catalog_skips_one_broken_detail(self):
        class Client:
            def search_items(self, title, count=20): return [{'resid': '1'}, {'resid': '2'}]
            def detail_info(self, resid):
                if resid == '1': raise OSError('offline')
                return {'found': True, 'resid': resid, 'title': 'Teste', 'is_series': False}
        source = SourceOne(); source._client = Client()
        self.assertEqual(source.search('movie', 'Teste')[0]['id'], 'kydra1:2')

    @patch('app.providers.zapptv.adapter.time.monotonic', side_effect=[0, 13])
    def test_zapzap_catalog_stops_when_budget_expires(self, clock):
        class Client:
            def search_items(self, *args, **kwargs): return [{'resid': '1'}]
            def detail_info(self, resid): raise AssertionError('não deveria carregar detalhes')
        source = SourceOne(); source._client = Client()
        self.assertEqual(source.search('movie', 'Teste'), [])

    @patch('app.providers.zapptv.reference.zapptv_api.urllib.request.urlopen')
    def test_zapzap_http_uses_configured_timeout(self, opener):
        from app.providers.zapptv.reference.zapptv_api import ZappTV
        class Response:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self): return b'data'
        opener.return_value = Response()
        client = ZappTV(); client.timeout = 6
        self.assertEqual(client.raw('test')[0], 200)
        self.assertEqual(opener.call_args.kwargs['timeout'], 6)
        client.raw('test', timeout=2)
        self.assertEqual(opener.call_args.kwargs['timeout'], 2)


if __name__ == '__main__': unittest.main()
