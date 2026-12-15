import unittest
from unittest.mock import patch
from app import create_app

class FakeSource:
    prefix = 'fake'
    def search(self, kind, query):
        return [{'id': 'fake:123', 'type': kind, 'name': query}]
    def streams_for_imdb(self, kind, metadata, season, episode):
        return [{'name': 'Kydra', 'url': 'https://example.com/video.m3u8'}]
    def meta(self, kind, resid):
        return {'id': 'fake:' + resid, 'type': kind, 'name': 'Teste'}
    def streams(self, kind, resid, season, episode):
        return [{'name': 'Kydra', 'url': 'https://example.com/video.m3u8'}]


class AppTest(unittest.TestCase):
    def setUp(self):
        app = create_app([FakeSource()])
        app.config['ENABLE_CATALOGS'] = True  # legacy route behavior is opt-in in these protocol tests
        self.client = app.test_client()

    def test_home_and_health(self):
        response = self.client.get('/')
        self.assertIn('PROVEDORES CONFIGURADOS', response.get_data(as_text=True))
        self.assertIn('ADDON PT-BR', response.get_data(as_text=True))
        self.assertIn('Kydra Web addon, addon grátis de conteúdos em até 4K!', response.get_data(as_text=True))
        self.assertEqual(self.client.get('/health').json['status'], 'online')

    def test_home_explains_nuvio_install_using_same_manifest(self):
        page = self.client.get('/', base_url='https://addon.example').get_data(as_text=True)
        self.assertIn('GUIA RÁPIDO · NUVIO', page)
        self.assertIn('Configurações → Addons → Adicionar addon', page)
        self.assertIn('value="https://addon.example/manifest.json"', page)
        self.assertIn('id="install-link" href="/manifest.json"', page)
        self.assertIn('id="nuvio-install-link" href="#instalar"', page)
        self.assertLess(page.index('Adicionar ao Stremio'), page.index('Adicionar ao Nuvio'))
        response = self.client.get('/static/js/home.js')
        script = response.get_data(as_text=True)
        response.close()
        self.assertIn('stremio://${window.location.host}/manifest.json', script)
        self.assertIn('Cole no Stremio ou no Nuvio', script)

    def test_stremio_protocol_flow_for_nuvio(self):
        app = create_app([FakeSource()])
        app.config['ENABLE_CATALOGS'] = True
        client = app.test_client()
        manifest = client.get('/manifest.json').json
        self.assertEqual(manifest['resources'], ['meta', 'stream'])
        self.assertEqual(manifest['types'], ['movie', 'series'])
        self.assertEqual([row['id'] for row in manifest['catalogs']], ['kydra-search', 'kydra-search'])
        self.assertEqual(manifest['idPrefixes'], ['tt', 'fake:'])
        self.assertEqual(client.get('/catalog/movie/kydra-search/search=Teste.json').json['metas'][0]['id'], 'fake:123')
        self.assertEqual(client.get('/meta/movie/fake:123.json').json['meta']['id'], 'fake:123')
        # URLs HLS diretas vindas de uma fonte de filmes continuam inalteradas.
        stream = client.get('/stream/movie/fake:123.json').json['streams'][0]
        self.assertEqual(stream['url'], 'https://example.com/video.m3u8')

    def test_catalog_is_announced_by_default_and_can_be_disabled(self):
        app = create_app([FakeSource()])
        catalogs = app.test_client().get('/manifest.json').json['catalogs']
        self.assertEqual([row['id'] for row in catalogs], ['kydra-search', 'kydra-search'])
        self.assertEqual([row['type'] for row in catalogs], ['movie', 'series'])
        self.assertEqual(catalogs[0]['extra'], [{'name': 'search', 'isRequired': True}])

        app = create_app([FakeSource()])
        app.config.update(ENABLE_CATALOGS=True, ANNOUNCE_CATALOGS=False)
        self.assertEqual(app.test_client().get('/manifest.json').json['catalogs'], [])

        app = create_app([FakeSource()])
        app.config.update(ENABLE_CATALOGS=False, ANNOUNCE_CATALOGS=False)
        self.assertEqual(app.test_client().get('/manifest.json').json['catalogs'], [])

    def test_optimized_home_images_and_static_cache(self):
        page = self.client.get('/').get_data(as_text=True)
        self.assertIn('hero-green.webp', page)
        self.assertIn('kydra-icon-192.png', page)
        image = self.client.get('/static/img/hero-green.webp')
        self.assertEqual(image.status_code, 200)
        self.assertLess(len(image.data), 150_000)
        self.assertIn('max-age=86400', image.headers['Cache-Control'])
        image.close()

    def test_movie_catalog_shelves_are_advertised_by_default_but_can_be_disabled(self):
        class Source:
            prefix = None
            def search(self, kind, query):
                return [{'id': 'fake:1', 'type': kind, 'name': query}]

        client = create_app([Source()]).test_client()
        manifest = client.get('/manifest.json').json
        self.assertEqual(manifest['resources'], ['meta', 'stream'])
        self.assertEqual([row['id'] for row in manifest['catalogs']], ['kydra-search', 'kydra-search'])
        response = client.get('/catalog/movie/kydra-search/search=Teste.json')
        self.assertEqual(response.json['metas'][0]['name'], 'Teste')

        class DisabledSource:
            prefix = None
            def search(self, kind, query):
                raise AssertionError('catálogo desativado não deve chamar fontes')
        app = create_app([DisabledSource()])
        app.config['ENABLE_CATALOGS'] = False
        client = app.test_client()
        manifest = client.get('/manifest.json').json
        self.assertEqual(manifest['catalogs'], [])
        response = client.get('/catalog/movie/kydra-search/search=Teste.json')
        self.assertEqual(response.json['metas'], [])
        self.assertEqual(response.json['cacheMaxAge'], 300)

    def test_manifest(self):
        data = self.client.get('/manifest.json').json
        self.assertEqual(data['name'], 'Kydra Web')
        self.assertEqual(data['version'], '2.2.8')
        self.assertEqual(data['logo'], 'http://localhost/static/img/kydra-logo.png')
        logo = self.client.get('/static/img/kydra-logo.png')
        self.assertEqual(logo.status_code, 200)
        logo.close()
        self.assertIn('FILMES E SÉRIES', data['description'])
        self.assertEqual(data['stremioAddonsConfig'], {
            'issuer': 'https://stremio-addons.net',
            'signature': 'eyJhbGciOiJkaXIiLCJlbmMiOiJBMTI4Q0JDLUhTMjU2In0..J0AtuqY0bWE_3EcMLXYX6g.yMJYIe5V-zJoBbbaKXeCFvSwVunfr7JwHsCH7-4u9kKOYT2iPCP0BSfq3drhN6cRF859Oc2pBghx-qUE-_0lYlvuJ6ic5VeVpbcFVzoOeM-9Nea4RoGn4hSXBBqhSijh.6LKBG8nt2nDGXV73A4d84A',
        })
        self.assertEqual(data['idPrefixes'], ['tt', 'fake:'])
        self.assertEqual(data['types'], ['movie', 'series'])
        self.assertEqual(data['resources'], ['meta', 'stream'])
        self.assertEqual([row['id'] for row in data['catalogs']], ['kydra-search', 'kydra-search'])
        self.assertEqual(self.client.get('/manifest.json').headers['Access-Control-Allow-Origin'], '*')

    @patch.dict('os.environ', {'RENDER_EXTERNAL_URL': 'https://example.onrender.com'})
    def test_manifest_logo_uses_public_https_origin(self):
        self.assertEqual(self.client.get('/manifest.json').json['logo'], 'https://example.onrender.com/static/img/kydra-logo.png')

    def test_search(self):
        response = self.client.get('/catalog/movie/kydra-search/search=Teste.json')
        self.assertEqual(response.json['metas'][0]['name'], 'Teste')

    def test_search_encoded_characters_and_query_override(self):
        response = self.client.get('/catalog/movie/kydra-search/search=A%C3%A7%C3%A3o%20%26%20Aventura.json')
        self.assertEqual(response.json['metas'][0]['name'], 'Ação & Aventura')
        response = self.client.get('/catalog/movie/kydra-search/search=Old&skip=0.json?search=Novo%20%26%20Bom')
        self.assertEqual(response.json['metas'][0]['name'], 'Novo & Bom')

    @patch('app.services.metadata.cinemeta.lookup', return_value={'name': 'Teste'})
    def test_imdb_stream(self, lookup):
        self.assertEqual(len(self.client.get('/stream/movie/tt1234567.json').json['streams']), 2)
        self.assertEqual(len(self.client.get('/stream/series/tt1234567:2:1.json').json['streams']), 2)
        self.assertEqual(self.client.get('/stream/series/tt1234567.json').json['streams'], [])
        self.assertEqual(self.client.get('/stream/movie/tt1234567:1:1.json').json['streams'], [])
        lookup.assert_any_call('movie', 'tt1234567')

    @patch('app.services.metadata.cinemeta.lookup', side_effect=RuntimeError('offline'))
    def test_direct_imdb_works_when_metadata_is_unavailable(self, lookup):
        class DirectSource:
            prefix = None
            def streams_for_id(self, kind, identifier):
                return [{'url': 'https://example.com/video.mp4', 'title': '1080p · Dublado'}]
        client = create_app([FakeSource(), DirectSource()]).test_client()
        stream = client.get('/stream/movie/tt1234567.json').json['streams'][0]
        self.assertEqual(stream['name'], '🎬 Kydra Web')
        self.assertEqual(stream['title'], '✨ A melhor addon\n📺 1080p · Dublado')

    def test_meta_and_stream(self):
        self.assertEqual(self.client.get('/meta/movie/fake:123.json').json['meta']['name'], 'Teste')
        self.assertEqual(len(self.client.get('/stream/series/fake:123:1:2.json').json['streams']), 2)
        self.assertEqual(self.client.get('/stream/series/fake:123.json').json['streams'], [])
        self.assertEqual(self.client.get('/stream/movie/unknown:123.json').json['streams'], [])


if __name__ == '__main__':
    unittest.main()
