import unittest
from unittest.mock import patch

from app import create_app
from app.providers.carnavalflicks import CarnavalFlicksSource
from app.providers.poseidon import PoseidonSource
from app.providers.registry import get_sources
from app.providers.zapptv import ZappTVSource


class RegistryTest(unittest.TestCase):
    def test_default_registry_contains_the_configured_sources(self):
        sources = get_sources()
        self.assertEqual([type(source) for source in sources],
                         [ZappTVSource, CarnavalFlicksSource, PoseidonSource])
        self.assertEqual(
            [(source.prefix, source.display_name) for source in sources],
            [('zeus', '⚡Zeus⚡'), ('atena', '🦉Atena🦉'), ('poseidon', '🌊Poseidon🌊')],
        )
        self.assertEqual(
            [type(source) for source in create_app().config['SOURCES']],
            [ZappTVSource, CarnavalFlicksSource, PoseidonSource],
        )

        client = create_app().test_client()
        page = client.get('/').get_data(as_text=True)
        self.assertIn('03 <span class="status-detail">/ no addon</span>', page)
        self.assertIn('⚡Zeus⚡', page)
        self.assertIn('🦉Atena🦉', page)
        self.assertIn('🌊Poseidon🌊', page)
        self.assertNotIn('🌊Poisedon🌊', page)
        self.assertNotIn('RedeCanais', page)
        self.assertNotIn('Hades', page)
        self.assertNotIn('Pausado', page)
        self.assertIsNone(client.get('/meta/movie/hades:123.json').json['meta'])
        self.assertEqual(client.get('/stream/movie/hades:123.json').json['streams'], [])

        manifest = client.get('/manifest.json').json
        self.assertEqual(manifest['idPrefixes'],
                         ['tt', 'zeus:', 'atena:', 'poseidon:'])
        self.assertEqual(manifest['types'], ['movie', 'series'])
        self.assertEqual(manifest['resources'], ['meta', 'stream'])
        self.assertEqual(manifest['catalogs'], [
            {'type': 'movie', 'id': 'kydra-search', 'name': 'Kydra — Busca',
             'extra': [{'name': 'search', 'isRequired': True}]},
            {'type': 'series', 'id': 'kydra-search', 'name': 'Kydra — Busca',
             'extra': [{'name': 'search', 'isRequired': True}]},
        ])
        self.assertNotIn('hades:', manifest['idPrefixes'])
        self.assertNotIn('CANAIS', manifest['description'])
        self.assertNotIn('behaviorHints', manifest)

    def test_legacy_routes_keep_old_ids_without_polluting_canonical_metadata(self):
        for source, public, legacy in (
                (ZappTVSource(), 'zeus', 'zapptv'),
                (CarnavalFlicksSource(), 'atena', 'carnavalflicks')):
            with self.subTest(legacy=legacy):
                info = {'id': f'{public}:123', 'type': 'series', 'name': 'Série',
                        'videos': [{'id': f'{public}:123:1:2'}]}
                stream = {'url': 'https://example.com/series.mp4', 'title': 'HD'}
                client = create_app([source]).test_client()
                with patch.object(source, 'meta', return_value=info) as meta, \
                        patch.object(source, 'streams', return_value=[stream]) as streams:
                    for prefix in (legacy, public, legacy):
                        response = client.get(f'/meta/series/{prefix}:123.json').json['meta']
                        self.assertEqual(response['id'], f'{prefix}:123')
                        self.assertEqual(response['videos'][0]['id'], f'{prefix}:123:1:2')
                    meta.assert_called_once_with('series', '123')
                    for prefix in (legacy, public):
                        result = client.get(f'/stream/series/{prefix}:123:1:2.json').json['streams']
                        self.assertEqual(result[0]['url'], stream['url'])
                    self.assertEqual(streams.call_count, 2)
                self.assertEqual(info['videos'][0]['id'], f'{public}:123:1:2')

    def test_removed_provider_ids_are_not_resolved(self):
        client = create_app().test_client()
        for prefix in ('kydra1', 'kydra3', 'kydra4', 'kydra5', 'kairou', 'tmdb', 'stcine'):
            with self.subTest(prefix=prefix):
                self.assertIsNone(client.get(f'/meta/movie/{prefix}:123.json').json['meta'])
                self.assertEqual(client.get(f'/stream/movie/{prefix}:123.json').json['streams'], [])

    def test_unknown_catalogs_and_relay_are_not_registered(self):
        client = create_app(sources=[]).test_client()
        self.assertEqual(client.get('/catalog/tv/legacy.json').json['metas'], [])
        self.assertIsNone(client.get('/meta/movie/kydra-tv:channel.json').json['meta'])
        self.assertIsNone(client.get('/meta/tv/legacy:channel.json').json['meta'])
        self.assertEqual(client.get('/stream/tv/legacy:channel.json').json['streams'], [])
        self.assertEqual(client.get('/relay/legacy/index.m3u8').status_code, 404)
        self.assertEqual(client.get('/hls/').status_code, 404)


if __name__ == '__main__':
    unittest.main()
