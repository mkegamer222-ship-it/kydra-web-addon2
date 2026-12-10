import unittest

from app import create_app
from app.providers.bike.adapter import Bike

ROWS = [
    {'name': 'BXStreams | Apoie o projeto', 'externalUrl': 'https://anuncio.example/x'},
    {'name': 'BXStreams | 1080p',
     'title': '┌ 🎬 Um Sonho de Liberdade\n├ 🇧🇷 Dublado\n├ ⚡ Lucy\n└ 🔗 bxteam.cloud',
     'url': 'http://crcstreaming.info/movie/a/1.mp4'},
]


class SourceClient:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def streams(self, kind, identifier):
        self.calls.append((kind, identifier))
        return self.rows


class StreamFlowTest(unittest.TestCase):
    def test_movie_stream_lists_bike_first_then_support(self):
        client = SourceClient(list(ROWS))
        app = create_app([Bike(client)]).test_client()
        streams = app.get('/stream/movie/tt0111161.json').json['streams']
        self.assertEqual([s['name'] for s in streams],
                         ['🎬 Kydra Web · 🚲 Bike 🚲', '💛 Apoie o projeto'])
        self.assertEqual(streams[0]['title'],
                         '✨ A melhor addon\n📺 1080p · Dublado · ⚡ Lucy')
        self.assertEqual(streams[0]['url'], 'http://crcstreaming.info/movie/a/1.mp4')
        self.assertTrue(streams[0]['behaviorHints']['notWebReady'])
        self.assertEqual(client.calls, [('movie', 'tt0111161')])

    def test_series_stream_passes_the_episode_pair(self):
        client = SourceClient(list(ROWS))
        app = create_app([Bike(client)]).test_client()
        streams = app.get('/stream/series/tt0944947:1:1.json').json['streams']
        self.assertEqual(len(streams), 2)
        self.assertEqual(streams[1]['externalUrl'], 'https://discord.gg/yZqpxb8X3J')
        self.assertEqual(client.calls, [('series', 'tt0944947:1:1')])

    def test_foreign_ids_and_promo_only_responses_stay_clean(self):
        client = SourceClient([row for row in ROWS if 'url' in row][:1])
        app = create_app([Bike(client)]).test_client()
        # Prefixo de outra fonte: nem chega na Bike.
        self.assertEqual(app.get('/stream/movie/kydra2:1.json').json['streams'], [])
        self.assertEqual(client.calls, [])
        # Lista sem fontes reais (só cartões promocionais) não vira entrada.
        promo_only = SourceClient([ROWS[0]])
        app = create_app([Bike(promo_only)]).test_client()
        self.assertEqual(app.get('/stream/movie/tt0111161.json').json['streams'], [])


if __name__ == '__main__':
    unittest.main()
