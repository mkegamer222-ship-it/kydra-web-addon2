import io
import json
import unittest

from app.providers.ligeirinho.adapter import Ligeirinho, format_label, public_url
from app.providers.ligeirinho.client import Client, normalize_key

TOKEN_URL = ('https://addon.fastcine.cc/p/LOogDx2-Ywr8BvO7PGYotAUAeupSZE2wSkOqwlK6W-iKDsPu7'
             'MEj7miONbTo2jEiqvDofQasRFnH65x9YdLUrYfe6T7wooJNRtTDtP9gs7R2iNDi_28jg0i1fm51IQ0QybejqYp'
             'xHLOjDqdKCtK74LeoEsUMZfJK2V9ml67eHnNgAh_Pm8Fqk.mp4')


class FakeResponse:
    def __init__(self, payload, status=200):
        self.status = status
        self._body = json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, limit=-1):
        return self._body if limit < 0 else self._body[:limit]


def opener_for(payload, calls, status=200):
    def opener(request, timeout):
        calls.append((request.full_url, timeout))
        return FakeResponse(payload, status)
    return opener


class ClientTest(unittest.TestCase):
    def test_accepts_plain_free_and_vip_keys(self):
        self.assertEqual(normalize_key('trmk5et7'), ('https://addon.fastcine.cc', 'trmk5et7'))
        self.assertEqual(normalize_key('c:trmk5et7'), ('https://addon.fastcine.cc', 'trmk5et7'))
        self.assertEqual(normalize_key('v:trmk5et7'), ('https://vip.fastcine.cc', 'trmk5et7'))
        self.assertEqual(normalize_key('/trmk5et7/'), ('https://addon.fastcine.cc', 'trmk5et7'))
        for invalid in (None, '', 'curta', 'chave com espaço', 'ABC123', 'c:', 'v:../x'):
            self.assertIsNone(normalize_key(invalid), invalid)
        with self.assertRaises(ValueError):
            Client('chave com espaço')

    def test_stream_url_uses_imdb_and_episode_pair(self):
        calls = []
        client = Client('trmk5et7', opener=opener_for({'streams': []}, calls))
        self.assertEqual(client.streams('series', 'tt0944947:1:1'), [])
        self.assertEqual(calls[0][0], 'https://addon.fastcine.cc/c/trmk5et7/stream/series/tt0944947:1:1.json')
        self.assertEqual(calls[0][1], 6)
        self.assertEqual(client.streams('movie', 'fc:vod_matrix_1999'), [])
        self.assertEqual(client.streams('movie', 'tt0944947:1:1'), [])
        self.assertEqual(client.streams('series', 'tt0944947'), [])
        self.assertEqual(client.streams('tv', 'tt1'), [])
        self.assertEqual(len(calls), 1)

    def test_http_error_and_malformed_body_return_no_streams(self):
        calls = []
        client = Client(opener=opener_for({'error': 'x'}, calls, status=502))
        self.assertEqual(client.streams('movie', 'tt603'), [])
        client = Client(opener=opener_for({'streams': {'a': 1}}, calls))
        self.assertEqual(client.streams('movie', 'tt603'), [])


class AdapterTest(unittest.TestCase):
    def test_labels_are_normalized(self):
        self.assertEqual(format_label('Dublado · Full HD\nFonte 2'), 'Dublado · Full HD · Fonte 2')
        self.assertEqual(format_label('Legendado · 4K HDR\nFonte 1'), 'Legendado · 4K HDR · Fonte 1')
        self.assertEqual(format_label('Dublado · 4K'), 'Dublado · 4K')
        self.assertEqual(format_label('texto solto'), '')

    def test_rejects_unsafe_media_urls(self):
        for url in ('http://127.0.0.1/x', 'http://[::1]/x', 'http://169.254.169.254/x',
                    'http://example.com@localhost/x', 'javascript:alert(1)',
                    'http://server.local/x', 'http://example.com:8080/x', 'http://[broken'):
            self.assertFalse(public_url(url), url)

    def test_movie_streams_come_from_imdb_id(self):
        calls = []
        payload = {'streams': [
            {'name': 'FastCine\nFull HD', 'title': 'Dublado · Full HD\nFonte 2', 'url': TOKEN_URL,
             'behaviorHints': {'bingeGroup': 'fastcine-vod_x-Dublado-Full HD'}},
            {'name': 'FastCine\nFull HD', 'title': 'Dublado · Full HD\nFonte 2', 'url': TOKEN_URL},
            {'title': 'Legendado · 4K\nFonte 3', 'url': 'https://addon.fastcine.cc/p/outro.mp4'},
            {'title': 'Dublado · Full HD\nFonte 1', 'url': 'http://127.0.0.1/private.mp4'},
            'lixo'],
        }
        source = Ligeirinho(Client(opener=opener_for(payload, calls)))
        streams = source.streams_for_imdb('movie', {'name': 'Matrix', 'id': 'tt0133093'})
        self.assertEqual(streams, [
            {'url': TOKEN_URL, 'title': 'Dublado · Full HD · Fonte 2',
             'behaviorHints': {'notWebReady': True}},
            {'url': 'https://addon.fastcine.cc/p/outro.mp4', 'title': 'Legendado · 4K · Fonte 3',
             'behaviorHints': {'notWebReady': True}},
        ])
        self.assertIn('/stream/movie/tt0133093.json', calls[0][0])

    def test_series_requires_season_and_episode(self):
        calls = []
        payload = {'streams': [{'title': 'Dublado · Full HD\nFonte 1', 'url': TOKEN_URL}]}
        source = Ligeirinho(Client(opener=opener_for(payload, calls)))
        metadata = {'name': 'Greys', 'id': 'tt0413573'}
        self.assertEqual(source.streams_for_imdb('series', metadata, None, '1'), [])
        self.assertEqual(source.streams_for_imdb('series', metadata, '1', None), [])
        self.assertEqual(source.streams_for_imdb('series', {'name': 'x'}, '1', '1'), [])
        self.assertEqual(len(source.streams_for_imdb('series', metadata, '1', '2')), 1)
        self.assertIn('/stream/series/tt0413573:1:2.json', calls[0][0])

    def test_failures_return_empty_lists(self):
        class Broken:
            def streams(self, kind, identifier):
                raise OSError('offline')
        source = Ligeirinho(Broken())
        self.assertEqual(source.streams_for_imdb('movie', {'id': 'tt0133093'}), [])
        self.assertEqual(source.streams_for_imdb('tv', {'id': 'tt0133093'}), [])
        self.assertEqual(source.streams_for_imdb('movie', {'id': 'fc:vod_matrix_1999'}), [])
        self.assertEqual(source.streams_for_imdb('movie', None), [])


if __name__ == '__main__':
    unittest.main()
