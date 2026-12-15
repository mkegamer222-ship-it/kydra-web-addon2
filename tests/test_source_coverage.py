"""Cobertura do registro padrão e do fluxo de streams sem chamadas à API real."""
import os
import unittest
from unittest.mock import patch

from app import create_app
from app.providers.registry import get_sources


class SourceCoverageTest(unittest.TestCase):
    def test_default_manifest_home_and_status_advertise_configured_sources(self):
        app = create_app()
        sources = get_sources()
        self.assertEqual([source.prefix for source in sources],
                         ['zeus', 'atena', 'poseidon'])
        self.assertEqual([source.display_name for source in sources],
                         ['⚡Zeus⚡', '🦉Atena🦉', '🌊Poseidon🌊'])
        self.assertEqual([source.prefix for source in app.config['SOURCES']],
                         ['zeus', 'atena', 'poseidon'])

        client = app.test_client()
        manifest = client.get('/manifest.json').json
        self.assertEqual(manifest['idPrefixes'],
                         ['tt', 'zeus:', 'atena:', 'poseidon:'])
        self.assertEqual(manifest['resources'], ['meta', 'stream'])
        self.assertEqual(manifest['catalogs'], [
            {'type': 'movie', 'id': 'kydra-search', 'name': 'Kydra — Busca',
             'extra': [{'name': 'search', 'isRequired': True}]},
            {'type': 'series', 'id': 'kydra-search', 'name': 'Kydra — Busca',
             'extra': [{'name': 'search', 'isRequired': True}]},
        ])
        page = client.get('/').get_data(as_text=True)
        self.assertIn('⚡Zeus⚡', page)
        self.assertIn('🦉Atena🦉', page)
        self.assertIn('🌊Poseidon🌊', page)
        self.assertNotIn('🌊Poisedon🌊', page)
        self.assertNotIn('RedeCanais', page)
        self.assertNotIn('Hades', page)

        with patch('app.routes.source_probe', return_value=(True, 'ok', [])):
            status = client.get('/status.json').json
            source_status = client.get('/status/sources.json').json
        self.assertEqual(status['providers_configured'], 3)
        self.assertEqual([row['name'] for row in status['source_health']],
                         ['⚡Zeus⚡', '🦉Atena🦉', '🌊Poseidon🌊'])
        self.assertEqual([row['prefix'] for row in source_status['sources']],
                         ['zeus', 'atena', 'poseidon'])
        self.assertNotIn('playback_paused', status)
        self.assertNotIn('PLAYBACK_PAUSED', app.config)

    def test_zapptv_playback_keeps_its_public_source_label(self):
        class FakeZappTV:
            prefix = 'zeus'
            display_name = '⚡Zeus⚡'

            def streams(self, kind, resid, season=None, episode=None):
                return [{'url': 'https://example.com/free.m3u8', 'title': 'HD'}]

        with patch.dict(os.environ, {'KYDRA_PLAYBACK_PAUSED': '1'}):
            client = create_app([FakeZappTV()]).test_client()
        response = client.get('/stream/movie/zeus:123.json')
        streams = response.json['streams']
        self.assertEqual(response.status_code, 200)
        self.assertEqual(streams[0]['url'], 'https://example.com/free.m3u8')
        self.assertEqual(streams[0]['name'], '🎬 Kydra Web · ⚡Zeus⚡')
        self.assertEqual(streams[1]['name'], '💛 Apoie o projeto')

    @patch('app.routes.metadata.lookup')
    def test_no_source_returns_empty_for_imdb_and_unknown_provider_ids(self, lookup):
        client = create_app(sources=[]).test_client()
        for path in (
                '/stream/movie/tt1234567.json',
                '/stream/series/tt1234567:1:2.json',
                '/stream/movie/tmdb:550.json',
                '/stream/movie/kydra1:123.json',
                '/stream/series/kydra3:123:1:2.json'):
            with self.subTest(path=path):
                response = client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json['streams'], [])
        lookup.assert_not_called()


if __name__ == '__main__':
    unittest.main()
