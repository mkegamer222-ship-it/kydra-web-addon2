import io
import json
import unittest
from unittest.mock import patch

from app import create_app
from app.services import cinemeta


class NuvioSearchTest(unittest.TestCase):
    def setUp(self):
        class FakeSource:
            prefix = None
            display_name = 'Fonte de teste'
            def streams_for_imdb(self, kind, metadata, season=None, episode=None):
                return [{'url': 'https://cdn.example/movie.m3u8', 'title': 'HD'}]
        app = create_app([FakeSource()])
        app.config['ENABLE_CATALOGS'] = True
        self.client = app.test_client()

    @patch('app.routes.metadata.lookup', return_value={'name': 'Ação & Filme'})
    @patch('app.routes.cinemeta.lookup')
    @patch('app.routes.cinemeta.search')
    def test_nuvio_search_to_source_for_movie_and_episode(self, search, lookup, metadata):
        manifest = self.client.get('/manifest.json').json
        self.assertEqual(manifest['resources'], ['meta', 'stream'])
        self.assertEqual([row['id'] for row in manifest['catalogs']], ['kydra-search', 'kydra-search'])
        for kind in ('movie', 'series'):
            search.return_value = [{'id': 'tt1234567', 'type': kind, 'name': 'Ação & Filme'}]
            lookup.return_value = {'id': 'tt1234567', 'type': kind, 'name': 'Ação & Filme',
                                   'videos': [{'id': 'tt1234567:1:2', 'season': 1, 'episode': 2}]}
            results = self.client.get(f'/catalog/{kind}/kydra-imdb-search/search=A%C3%A7%C3%A3o%20%26%20Filme.json').json['metas']
            self.assertEqual(results[0]['id'], 'tt1234567')
            search.assert_called_with(kind, 'Ação & Filme')
            item = self.client.get(f'/meta/{kind}/tt1234567.json').json['meta']
            self.assertEqual(item['id'], results[0]['id'])
            video_id = item['videos'][0]['id'] if kind == 'series' else item['id']
            stream = self.client.get(f'/stream/{kind}/{video_id}.json').json['streams'][0]
            self.assertEqual(stream['name'], '🎬 Kydra Web · Fonte de teste')
            self.assertEqual(stream['url'], 'https://cdn.example/movie.m3u8')

    @patch('app.routes.cinemeta.search', side_effect=OSError('offline'))
    @patch('app.routes.cinemeta.lookup', side_effect=OSError('offline'))
    def test_metadata_errors_return_empty(self, lookup, search):
        self.assertEqual(self.client.get('/catalog/movie/kydra-imdb-search/search=Matrix.json').json['metas'], [])
        self.assertIsNone(self.client.get('/meta/movie/tt1234567.json').json['meta'])
        self.assertEqual(self.client.get('/catalog/movie/kydra-imdb-search.json').json['metas'], [])
        self.assertEqual(search.call_count, 1)


class CinemetaSearchTest(unittest.TestCase):
    @patch('app.services.cinemeta.urlopen')
    def test_search_escapes_query_and_filters_invalid_items(self, opener):
        payload = {'metas': [
            {'id': 'tt0133093', 'type': 'movie', 'name': 'The Matrix', 'releaseInfo': '1999'},
            {'id': 'tt0133093', 'type': 'movie', 'name': 'duplicate'},
            {'id': 'abc', 'type': 'movie', 'name': 'invalid'},
            {'id': 'tt1', 'type': 'series', 'name': 'wrong type'},
            {'id': 'tt2', 'type': 'movie', 'name': ''},
        ]}
        opener.return_value.__enter__.return_value = io.BytesIO(json.dumps(payload).encode())
        items = cinemeta.search('movie', 'Ação & filme')
        self.assertEqual(items, [{'id': 'tt0133093', 'type': 'movie', 'name': 'The Matrix', 'releaseInfo': '1999'}])
        self.assertIn('search=A%C3%A7%C3%A3o%20%26%20filme.json', opener.call_args.args[0].full_url)
        self.assertEqual(cinemeta.search('tv', 'x'), [])
        self.assertEqual(cinemeta.search('movie', '  '), [])
