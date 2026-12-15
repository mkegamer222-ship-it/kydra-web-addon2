import threading
import unittest
from unittest.mock import patch

from app import create_app

class PerformanceTest(unittest.TestCase):
    def test_repeated_source_metadata_is_cached(self):
        class Source:
            prefix = 'cache'

            def __init__(self):
                self.calls = 0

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

            def __init__(self, name):
                self.name = name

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

            def streams_for_imdb(self, *args):
                return []

        client = create_app([Source()]).test_client()
        for _ in range(2):
            self.assertEqual(client.get('/stream/movie/tt123.json').status_code, 200)
        self.assertEqual(lookup.call_count, 1)

    @patch('app.routes.metadata.lookup', side_effect=[{}, {'name': 'Teste'}])
    def test_missing_metadata_is_not_cached(self, lookup):
        class Source:
            prefix = None

            def streams_for_imdb(self, *args):
                return [{'url': 'https://example.com/stream'}]

        client = create_app([Source()]).test_client()
        self.assertEqual(client.get('/stream/movie/tt123.json').json['streams'], [])
        self.assertEqual(len(client.get('/stream/movie/tt123.json').json['streams']), 2)
        self.assertEqual(lookup.call_count, 2)


if __name__ == '__main__':
    unittest.main()
