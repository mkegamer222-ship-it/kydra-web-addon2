import unittest

from app import create_app
from app.providers.carnaval.adapter import Carnaval


class CatalogClient:
    origin = 'https://api.hcxoc.com'

    def search(self, query):
        self.query = query
        return [{'id': 101}]

    def detail(self, identifier):
        return {'id': 101, 'title': 'Ação & Aventura', 'movieType': 1,
                'coverVerticalImage': 'https://cdn.example/cover.jpg',
                'episodes': [{'id': 11, 'number': 1, 'title': 'Piloto',
                              'videos': [{'resolution': 2}]}]}

    def play(self, mid, episode, resolution, language):
        return {'videoUrl': 'https://cdn.example/master.m3u8'}


class CatalogFlowTest(unittest.TestCase):
    def test_manifest_search_catalog_to_meta_and_stream(self):
        source = Carnaval(CatalogClient())
        app = create_app([source])
        app.config['ENABLE_CATALOGS'] = True
        client = app.test_client()
        manifest = client.get('/manifest.json').json
        self.assertIn('kydra3:', manifest['idPrefixes'])
        self.assertEqual(manifest['resources'], ['meta', 'stream'])
        self.assertEqual(manifest['catalogs'], [])
        result = client.get('/catalog/series/kydra-search/search=A%C3%A7%C3%A3o%20%26%20Aventura.json').json['metas']
        self.assertEqual(source.client.query, 'Ação & Aventura')
        self.assertEqual(result[0]['id'], 'kydra3:101')
        self.assertEqual(result[0]['poster'], 'https://cdn.example/cover.jpg')
        meta = client.get('/meta/series/kydra3:101.json').json['meta']
        self.assertEqual(meta['videos'][0]['id'], 'kydra3:101:1:1')
        stream = client.get('/stream/series/kydra3:101:1:1.json').json['streams'][0]
        self.assertEqual(stream['name'], '🎬 Kydra Web · 🎭 Carnaval 🎭')
        self.assertEqual(stream['url'], 'https://cdn.example/master.m3u8')
        self.assertTrue(stream['behaviorHints']['notWebReady'])
        self.assertEqual(client.get('/catalog/series/kydra-search.json').json['metas'], [])

    def test_failed_metadata_returns_empty(self):
        source = Carnaval(CatalogClient())
        source.client.detail = lambda identifier: (_ for _ in ()).throw(OSError('offline'))
        app = create_app([source])
        app.config['ENABLE_CATALOGS'] = True
        client = app.test_client()
        self.assertIsNone(client.get('/meta/series/kydra3:101.json').json['meta'])
        self.assertEqual(client.get('/catalog/series/kydra-search/search=Teste.json').json['metas'], [])
