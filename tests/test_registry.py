import unittest

from app import create_app
from app.providers.bike.adapter import Bike
from app.providers.carnaval.adapter import Carnaval
from app.providers.ligeirinho.adapter import Ligeirinho
from app.providers.live.adapter import LiveChannels
from app.providers.registry import get_sources
from app.providers.zapptv.adapter import SourceOne


class RegistryTest(unittest.TestCase):
    def test_only_remaining_sources_are_registered(self):
        self.assertEqual([type(source) for source in get_sources()],
                         [SourceOne, Carnaval, Ligeirinho, Bike, LiveChannels])

    def test_home_source_count_reflects_removal(self):
        client = create_app().test_client()
        page = client.get('/').get_data(as_text=True)
        self.assertIn('05 <span class="status-detail">/ No addon</span>', page)
        self.assertIn('⚡ ZapZap ⚡ · 🎭 Carnaval 🎭 · 🏃 Ligeirinho 🏃 · 🚲 Bike 🚲', page)
        self.assertEqual(client.get('/manifest.json').json['idPrefixes'],
                         ['tt', 'kydra1:', 'kydra3:', 'kydratv:'])

    def test_removed_source_ids_no_longer_resolve(self):
        client = create_app().test_client()
        self.assertIsNone(client.get('/meta/movie/kydra2:123.json').json['meta'])
        self.assertEqual(client.get('/stream/movie/kydra2:123.json').json['streams'], [])
        self.assertEqual(client.get('/stream/series/kydra2:123:1:1.json').json['streams'], [])
