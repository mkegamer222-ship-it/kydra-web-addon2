import unittest
from unittest.mock import patch
from app import create_app
from app.providers.live.relay import encode_payload


class FakeRelayResponse:
    def __init__(self, body, content_type='', status=200, final_url=''):
        self._body = body
        self._url = final_url
        self.status = status
        self.headers = {'Content-Type': content_type} if content_type else {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, limit=-1):
        return self._body if limit < 0 else self._body[:limit]

    def geturl(self):
        return self._url


class FakeSource:
    prefix = 'kydra1'
    def search(self, kind, query):
        return [{'id': 'kydra1:123', 'type': kind, 'name': query}]
    def streams_for_imdb(self, kind, metadata, season, episode):
        return [{'name': 'Kydra', 'url': 'https://example.com/video.m3u8'}]
    def meta(self, kind, resid):
        return {'id': 'kydra1:' + resid, 'type': kind, 'name': 'Teste'}
    def streams(self, kind, resid, season, episode):
        return [{'name': 'Kydra', 'url': 'https://example.com/video.m3u8'}]


class FakeLiveSource:
    prefix = 'kydratv'
    catalog_id = 'kydra-tv'
    supports_tv = True

    def catalog(self, kind, genre='', search='', skip=0):
        if kind != 'tv':
            return []
        metas = [{'id': 'kydratv:espn', 'type': 'tv', 'name': 'ESPN'}]
        if search and search.casefold() not in 'espn':
            return []
        if genre and genre != 'Esportes':
            return []
        try:
            return metas[max(0, int(skip or 0)):]
        except (TypeError, ValueError):
            return metas

    def meta(self, kind, resid):
        if kind == 'tv' and resid == 'espn':
            return {'id': 'kydratv:espn', 'type': 'tv', 'name': 'ESPN'}
        return None

    def streams(self, kind, resid, season=None, episode=None):
        if kind == 'tv' and resid == 'espn':
            return [{'url': '/hls/compatibility.m3u8', 'title': 'Compatibilidade', '_relative': True}]
        return []


class AppTest(unittest.TestCase):
    def setUp(self):
        app = create_app([FakeSource()])
        app.config['ENABLE_CATALOGS'] = True  # legacy route behavior is opt-in in these protocol tests
        self.client = app.test_client()

    def test_home_and_health(self):
        response = self.client.get('/')
        self.assertIn('FONTES CONFIGURADAS', response.get_data(as_text=True))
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
        app = create_app([FakeSource(), FakeLiveSource()])
        app.config['ENABLE_CATALOGS'] = True
        client = app.test_client()
        manifest = client.get('/manifest.json').json
        self.assertEqual(manifest['resources'], ['meta', 'stream'])
        self.assertEqual(manifest['catalogs'], [])
        self.assertIn('tt', manifest['idPrefixes'])
        self.assertEqual(client.get('/catalog/movie/kydra-search/search=Teste.json').json['metas'][0]['id'], 'kydra1:123')
        self.assertEqual(client.get('/meta/movie/kydra1:123.json').json['meta']['id'], 'kydra1:123')
        # O primeiro item é o stream da fonte; a entrada de apoio fica em segundo.
        self.assertEqual(client.get('/stream/movie/kydra1:123.json').json['streams'][0]['url'], 'https://example.com/video.m3u8')
        self.assertEqual(client.get('/catalog/tv/kydra-tv.json').json['metas'][0]['id'], 'kydratv:espn')
        self.assertEqual(client.get('/stream/tv/kydratv:espn.json', base_url='https://addon.example').json['streams'][0]['url'], 'https://addon.example/hls/compatibility.m3u8')

    def test_optimized_home_images_and_static_cache(self):
        page = self.client.get('/').get_data(as_text=True)
        self.assertIn('hero-green.webp', page)
        self.assertIn('kydra-icon-192.png', page)
        image = self.client.get('/static/img/hero-green.webp')
        self.assertEqual(image.status_code, 200)
        self.assertLess(len(image.data), 150_000)
        self.assertIn('max-age=3600', image.headers['Cache-Control'])
        image.close()

    def test_catalog_shelves_are_not_advertised_or_executed_by_default(self):
        class Source:
            prefix = None
            def search(self, kind, query):
                raise AssertionError('catálogo desativado não deve chamar fontes')
        client = create_app([Source()]).test_client()
        manifest = client.get('/manifest.json').json
        self.assertEqual(manifest['resources'], ['meta', 'stream'])
        self.assertEqual(manifest['catalogs'], [])
        response = client.get('/catalog/movie/kydra-search/search=Teste.json')
        self.assertEqual(response.json['metas'], [])
        self.assertEqual(response.json['cacheMaxAge'], 300)

    def test_manifest(self):
        data = self.client.get('/manifest.json').json
        self.assertEqual(data['name'], 'Kydra Web')
        self.assertEqual(data['logo'], 'http://localhost/static/img/kydra-logo.png')
        logo = self.client.get('/static/img/kydra-logo.png')
        self.assertEqual(logo.status_code, 200)
        logo.close()
        self.assertIn('FILMES E SÉRIES', data['description'])
        self.assertEqual(data['stremioAddonsConfig'], {
            'issuer': 'https://stremio-addons.net',
            'signature': 'eyJhbGciOiJkaXIiLCJlbmMiOiJBMTI4Q0JDLUhTMjU2In0..J0AtuqY0bWE_3EcMLXYX6g.yMJYIe5V-zJoBbbaKXeCFvSwVunfr7JwHsCH7-4u9kKOYT2iPCP0BSfq3drhN6cRF859Oc2pBghx-qUE-_0lYlvuJ6ic5VeVpbcFVzoOeM-9Nea4RoGn4hSXBBqhSijh.6LKBG8nt2nDGXV73A4d84A',
        })
        self.assertEqual(data['idPrefixes'], ['tt', 'kydra1:'])
        self.assertEqual(data['types'], ['movie', 'series'])
        self.assertEqual(data['resources'], ['meta', 'stream'])
        self.assertEqual(data['catalogs'], [])
        self.assertEqual(self.client.get('/manifest.json').headers['Access-Control-Allow-Origin'], '*')

    @patch.dict('os.environ', {'RENDER_EXTERNAL_URL': 'https://example.onrender.com'})
    def test_manifest_logo_uses_public_https_origin(self):
        self.assertEqual(self.client.get('/manifest.json').json['logo'], 'https://example.onrender.com/static/img/kydra-logo.png')

    @patch.dict('os.environ', {
        'PUBLIC_BASE_URL': 'https://kydra.pages.dev',
        'RENDER_EXTERNAL_URL': 'https://example.onrender.com',
    })
    def test_cloudflare_public_origin_takes_precedence_over_render_origin(self):
        self.assertEqual(self.client.get('/manifest.json').json['logo'],
                         'https://kydra.pages.dev/static/img/kydra-logo.png')

    @patch.dict('os.environ', {'PUBLIC_BASE_URL': 'https://kydra.pages.dev'})
    def test_live_stream_uses_public_base_url(self):
        client = create_app([FakeLiveSource()]).test_client()
        streams = client.get('/stream/tv/kydratv:espn.json').json['streams']
        self.assertEqual(streams[0]['url'], 'https://kydra.pages.dev/hls/compatibility.m3u8')

    @patch.dict('os.environ', {'PUBLIC_BASE_URL': 'https://[invalid', 'RENDER_EXTERNAL_URL': ''})
    def test_invalid_public_base_url_falls_back_to_request_origin(self):
        response = self.client.get('/manifest.json', base_url='https://addon.example')
        self.assertEqual(response.json['logo'], 'https://addon.example/static/img/kydra-logo.png')

    def test_manifest_includes_live_catalog_when_configured(self):
        client = create_app([FakeSource(), FakeLiveSource()]).test_client()
        data = client.get('/manifest.json').json
        self.assertEqual(data['name'], 'Kydra Web')
        self.assertEqual(data['types'], ['movie', 'series', 'tv'])
        self.assertEqual(data['idPrefixes'], ['tt', 'kydra1:', 'kydratv:'])
        self.assertEqual(data['resources'], ['meta', 'stream'])
        self.assertEqual(data['catalogs'], [])
        self.assertIn('CANAIS AO VIVO', data['description'])

    def test_live_catalog_meta_and_stream(self):
        app = create_app([FakeSource(), FakeLiveSource()])
        app.config['ENABLE_CATALOGS'] = True
        client = app.test_client()
        response = client.get('/catalog/tv/kydra-tv.json')
        self.assertEqual(response.json['metas'][0]['id'], 'kydratv:espn')
        self.assertEqual(response.json['cacheMaxAge'], 300)
        self.assertEqual(response.headers['Access-Control-Allow-Origin'], '*')
        self.assertEqual(client.get('/catalog/tv/kydra-tv/search=ESPN.json').json['metas'][0]['name'], 'ESPN')
        self.assertEqual(client.get('/catalog/tv/kydra-tv.json?genre=Esportes').json['metas'][0]['name'], 'ESPN')
        self.assertEqual(client.get('/catalog/tv/kydra-tv.json?search=notfound').json['metas'], [])
        self.assertEqual(client.get('/meta/tv/kydratv:espn.json').json['meta']['name'], 'ESPN')
        self.assertIsNone(client.get('/meta/tv/kydratv:unknown.json').json['meta'])
        streams = client.get('/stream/tv/kydratv:espn.json').json['streams']
        self.assertEqual(len(streams), 2)
        self.assertEqual(streams[0]['name'], '📺 Kydra Web')
        self.assertEqual(streams[0]['title'], '🟢 Ao vivo\n📺 Compatibilidade')
        self.assertEqual(streams[0]['url'], 'http://localhost/hls/compatibility.m3u8')
        self.assertNotIn('_relative', streams[0])
        self.assertEqual(streams[1]['externalUrl'], 'https://discord.gg/yZqpxb8X3J')
        self.assertEqual(client.get('/stream/tv/kydratv:unknown.json').json['streams'], [])
        self.assertEqual(client.get('/stream/tv/kydra1:123.json').json['streams'], [])

    def test_live_relay_routes(self):
        app = create_app([FakeLiveSource()])
        playlist_url = 'http://zuply.top/user/pass/master.m3u8'
        segment_url = 'http://zuply.top/user/pass/segment.ts'
        calls = []

        def opener(request, timeout):
            calls.append(request.full_url)
            if request.full_url == playlist_url:
                return FakeRelayResponse(
                    b'#EXTM3U\n#EXTINF:4.0,\nsegment.ts\n',
                    'application/vnd.apple.mpegurl', final_url=playlist_url)
            return FakeRelayResponse(b'\x47' + b'\x00' * 187, 'video/mp2t',
                                     final_url=request.full_url)

        app.config['LIVE_RELAY_OPENER'] = opener
        client = app.test_client()
        playlist = client.get(f'/hls/{encode_payload(playlist_url)}.m3u8')
        self.assertEqual(playlist.status_code, 200)
        self.assertEqual(playlist.headers['Access-Control-Allow-Origin'], '*')
        self.assertEqual(playlist.headers['Cache-Control'], 'no-store')
        self.assertIn(b'/hls/seg/', playlist.data)

        segment = client.get(f'/hls/seg/{encode_payload(segment_url)}')
        self.assertEqual(segment.status_code, 200)
        self.assertEqual(segment.content_type, 'video/mp2t')
        self.assertEqual(segment.data, b'\x47' + b'\x00' * 187)
        self.assertEqual(segment.headers['Cache-Control'], 'public, max-age=14400')

        self.assertEqual(client.head(f'/hls/{encode_payload(playlist_url)}.m3u8').status_code, 405)
        self.assertEqual(len(calls), 2)
        self.assertEqual(client.get('/hls/***.m3u8').status_code, 400)

    def test_live_relay_upstream_failure_returns_502(self):
        app = create_app([FakeLiveSource()])
        url = 'http://zuply.top/user/pass/master.m3u8'
        app.config['LIVE_RELAY_OPENER'] = lambda request, timeout: FakeRelayResponse(
            b'', status=403, final_url=url)
        response = app.test_client().get(f'/hls/{encode_payload(url)}.m3u8')
        self.assertEqual(response.status_code, 502)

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
        self.assertEqual(self.client.get('/meta/movie/kydra1:123.json').json['meta']['name'], 'Teste')
        self.assertEqual(len(self.client.get('/stream/series/kydra1:123:1:2.json').json['streams']), 2)
        self.assertEqual(self.client.get('/stream/series/kydra1:123.json').json['streams'], [])
        self.assertEqual(self.client.get('/stream/movie/unknown:123.json').json['streams'], [])


if __name__ == '__main__':
    unittest.main()
