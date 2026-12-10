import unittest
from unittest.mock import patch

from app import create_app
from app.providers.carnaval.adapter import Carnaval
from app.providers.live.adapter import LiveChannels
from app.providers.zapptv.adapter import SourceOne


class SourceLabelsTest(unittest.TestCase):
    def setUp(self):
        self.zap = SourceOne()
        self.tv = LiveChannels()
        self.carnaval = Carnaval()
        self.carnaval.streams_for_imdb = lambda *args: [{'url': 'https://example.com/carnaval.m3u8', 'title': 'HD', 'behaviorHints': {'notWebReady': True}}]
        self.zap_stream = {'url': 'https://example.com/zap.mp4', 'title': 'HD'}
        self.zap.streams = lambda *args: [self.zap_stream]
        self.zap.streams_for_imdb = lambda *args: [self.zap_stream]
        self.tv.streams = lambda *args: [{'url': '/hls/channel.m3u8',
                                          'title': 'Compatibilidade', '_relative': True}]
        self.client = create_app([self.zap, self.carnaval, self.tv]).test_client()

    def test_site_displays_only_existing_aliases(self):
        page = self.client.get('/').get_data(as_text=True)
        self.assertIn('⚡ ZapZap ⚡ · 🎭 Carnaval 🎭', page)
        self.assertNotIn('FenixFlix', page)
        self.assertNotIn('Pipoca', page)
        self.assertNotIn('Hydra', page)
        self.assertNotIn('O Rei', page)

    @patch('app.routes.metadata.lookup', return_value={'name': 'Teste'})
    def test_imdb_films_and_episodes_preserve_source_names(self, lookup):
        for path in ('/stream/movie/tt1234567.json', '/stream/series/tt1234567:1:2.json'):
            streams = self.client.get(path).json['streams']
            self.assertEqual([s['name'] for s in streams],
                             ['🎬 Kydra Web · ⚡ ZapZap ⚡', '💛 Apoie o projeto',
                              '🎬 Kydra Web · 🎭 Carnaval 🎭'])
            self.assertEqual([s['title'] for s in streams],
                             ['✨ A melhor addon\n📺 HD',
                              '❤️ Apoie o projeto\n💬 Entre no nosso Discord',
                              '✨ A melhor addon\n📺 HD'])
            self.assertTrue(streams[2]['behaviorHints']['notWebReady'])
            self.assertTrue(all('_source' not in item for item in streams))
        self.assertNotIn('name', self.zap_stream)

    def test_source_id_has_alias_but_channels_do_not(self):
        for path in ('/stream/movie/kydra1:123.json', '/stream/series/kydra1:123:1:2.json'):
            self.assertEqual(self.client.get(path).json['streams'][0]['name'], '🎬 Kydra Web · ⚡ ZapZap ⚡')
        item = self.client.get('/stream/tv/kydratv:channel.json').json['streams'][0]
        self.assertEqual(item['name'], '📺 Kydra Web')
        self.assertEqual(item['title'], '🟢 Ao vivo\n📺 Compatibilidade')
        self.assertEqual(item['url'], 'http://localhost/hls/channel.m3u8')
