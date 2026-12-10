import unittest
from unittest.mock import patch

from app import create_app
from app.providers.ligeirinho.adapter import Ligeirinho

TOKEN_URL = 'https://addon.fastcine.cc/p/token-de-teste.mp4'


class SourceClient:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def streams(self, kind, identifier):
        self.calls.append((kind, identifier))
        return self.rows


class StreamFlowTest(unittest.TestCase):
    @patch('app.routes.metadata.lookup', return_value={'name': 'Matrix', 'id': 'tt0133093'})
    def test_imdb_stream_uses_alias_and_keeps_direct_url(self, lookup):
        client = SourceClient([{'title': 'Dublado · Full HD\nFonte 2', 'url': TOKEN_URL}])
        source = Ligeirinho(client)
        app = create_app([source])
        streams = app.test_client().get('/stream/movie/tt0133093.json').json['streams']
        self.assertEqual(len(streams), 2)
        self.assertEqual(streams[0]['url'], TOKEN_URL)
        self.assertEqual(streams[0]['name'], '🎬 Kydra Web · 🏃 Ligeirinho 🏃')
        self.assertEqual(streams[0]['title'], '✨ A melhor addon\n📺 Dublado · Full HD · Fonte 2')
        self.assertEqual(streams[0]['behaviorHints'], {'notWebReady': True})
        self.assertEqual(streams[1]['externalUrl'], 'https://discord.gg/yZqpxb8X3J')
        self.assertEqual(client.calls, [('movie', 'tt0133093')])

    @patch('app.routes.metadata.lookup', return_value={'name': 'Greys', 'id': 'tt0413573'})
    def test_series_episode_appends_pair(self, lookup):
        client = SourceClient([{'title': 'Legendado · 4K\nFonte 1', 'url': TOKEN_URL}])
        app = create_app([Ligeirinho(client)])
        streams = app.test_client().get('/stream/series/tt0413573:2:10.json').json['streams']
        self.assertEqual(streams[0]['title'], '✨ A melhor addon\n📺 Legendado · 4K · Fonte 1')
        self.assertEqual(client.calls, [('series', 'tt0413573:2:10')])

    def test_source_only_answers_imdb_ids(self):
        client = SourceClient([{'title': 'Dublado · Full HD', 'url': TOKEN_URL}])
        test = create_app([Ligeirinho(client)]).test_client()
        self.assertEqual(test.get('/stream/movie/kydra9:1.json').json['streams'], [])
        self.assertEqual(test.get('/meta/movie/kydra9:1.json').json['meta'], None)
        self.assertEqual(test.get('/manifest.json').json['idPrefixes'], ['tt'])
        self.assertEqual(client.calls, [])


if __name__ == '__main__':
    unittest.main()
