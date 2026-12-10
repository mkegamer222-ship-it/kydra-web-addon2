import io
import json
import unittest
from urllib.error import HTTPError

from app.providers.bike.adapter import Bike, format_detail, public_url
from app.providers.bike.client import Client


class FakeResponse:
    def __init__(self, payload, status=200):
        self.status = status
        self._body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, limit=-1):
        return self._body if limit < 0 else self._body[:limit]


class FakeClock:
    def __init__(self):
        self.now = 1000.0
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def opener_for(payload, calls, status=200, headers=None):
    def opener(request, timeout):
        calls.append((request.full_url, timeout))
        if status >= 400:
            # Paridade com open_request(follow=False): ≥400 vira HTTPError.
            raise HTTPError(request.full_url, status, 'erro', headers or {},
                            io.BytesIO(b'{}'))
        return FakeResponse(payload, status)
    return opener


class ClientTest(unittest.TestCase):
    def test_builds_stream_url_and_rejects_bad_ids(self):
        calls = []
        client = Client(opener=opener_for({'streams': []}, calls))
        self.assertEqual(client.streams('series', 'tt0944947:1:1'), [])
        self.assertEqual(calls[0][0],
                         'https://bxteam.cloud/stream/series/tt0944947:1:1.json')
        self.assertEqual(calls[0][1], 10)
        # Fora da gramática da origem: sem requisição, sem gastar cota.
        for kind, ident in (('movie', 'tt123456'), ('movie', 'tt0111161:1:1'),
                            ('series', 'tt0944947'), ('series', 'tt0944947:1'),
                            ('tv', 'tt0111161'), ('movie', None)):
            self.assertEqual(client.streams(kind, ident), [], (kind, ident))
        self.assertEqual(len(calls), 1)

    def test_spaces_queries_and_caches_results(self):
        calls, clock = [], FakeClock()
        client = Client(opener=opener_for({'streams': []}, calls),
                        clock=clock, sleep=clock.sleep)
        client.streams('movie', 'tt0111161')
        client.streams('movie', 'tt0468569')
        self.assertEqual(len(calls), 2)
        # Segunda consulta paga o espaçamento mínimo de 6 s do servidor.
        self.assertEqual(len(clock.sleeps), 1)
        self.assertAlmostEqual(clock.sleeps[0], 6.0, places=3)
        # Repetir o mesmo id dentro do TTL não consulta nem dorme.
        self.assertEqual(client.streams('movie', 'tt0111161'), [])
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(clock.sleeps), 1)
        # Depois do TTL a consulta volta.
        clock.now += 121
        client.streams('movie', 'tt0111161')
        self.assertEqual(len(calls), 3)

    def test_429_opens_cooldown_from_retry_after(self):
        calls, clock = [], FakeClock()
        client = Client(opener=opener_for(None, calls, status=429,
                                          headers={'Retry-After': '26'}),
                        clock=clock, sleep=clock.sleep)
        self.assertEqual(client.streams('movie', 'tt0111161'), [])
        self.assertEqual(len(calls), 1)
        # Durante o descanso nenhuma consulta sai (não insiste → não zera 403).
        self.assertEqual(client.streams('movie', 'tt0468569'), [])
        self.assertEqual(len(calls), 1)
        # Depois de Retry-After + 1 s de margem, volta a consultar.
        clock.now += 27
        self.assertEqual(client.streams('movie', 'tt0468569'), [])
        self.assertEqual(len(calls), 2)

    def test_403_blocks_for_ten_minutes(self):
        calls, clock = [], FakeClock()
        client = Client(opener=opener_for(None, calls, status=403),
                        clock=clock, sleep=clock.sleep)
        self.assertEqual(client.streams('movie', 'tt0111161'), [])
        clock.now += 599
        client.streams('movie', 'tt0468569')
        self.assertEqual(len(calls), 1)
        clock.now += 2
        client.streams('movie', 'tt0468569')
        self.assertEqual(len(calls), 2)

    def test_transport_failure_returns_empty_and_is_not_cached(self):
        calls, clock = [], FakeClock()

        def opener(request, timeout):
            calls.append(request.full_url)
            raise OSError('offline')

        client = Client(opener=opener, clock=clock, sleep=clock.sleep)
        self.assertEqual(client.streams('movie', 'tt0111161'), [])
        self.assertEqual(client.streams('movie', 'tt0111161'), [])
        self.assertEqual(len(calls), 2)

    def test_promotional_cards_are_filtered(self):
        calls = []
        payload = {'streams': [
            {'name': 'BXStreams | Apoie o projeto', 'externalUrl': 'https://anuncio.example/x'},
            {'name': 'BXStreams | Servidor discord', 'externalUrl': 'https://discord.gg/x'},
            {'name': 'BXStreams | 1080p', 'title': '┌ x', 'url': 'http://a.example/v.mp4'},
        ]}
        client = Client(opener=opener_for(payload, calls))
        rows = client.streams('movie', 'tt0111161')
        self.assertEqual([row['url'] for row in rows], ['http://a.example/v.mp4'])

    def test_malformed_payloads_return_empty(self):
        for payload in ({'streams': {'a': 1}}, {'error': 'x'}, 'lixo',
                        {'streams': None}, b'not json'):
            calls = []
            client = Client(opener=opener_for(payload, calls))
            self.assertEqual(client.streams('movie', 'tt0111161'), [], payload)
        calls = []
        client = Client(opener=opener_for({}, calls, status=502))
        self.assertEqual(client.streams('movie', 'tt0111161'), [])


class AdapterTest(unittest.TestCase):
    def test_detail_parsing_drops_the_origin_branding(self):
        self.assertEqual(
            format_detail('BXStreams | 1080p',
                          '┌ 🎬 Um Sonho de Liberdade\n├ 🇧🇷 Dublado\n├ ⚡ Lucy\n└ 🔗 bxteam.cloud'),
            '1080p · Dublado · ⚡ Lucy')
        self.assertEqual(
            format_detail('BXStreams | 4K',
                          '┌ 🎬 X\n├ 💿 S01E01\n├ 🇺🇸 Legendado\n├ ⚡ Power\n└ 🔗 bxteam.cloud'),
            '4K · Legendado · ⚡ Power')
        self.assertEqual(format_detail('BXStreams | 1080p', '┌ 🎬 X\n└ 🔗 y'), '1080p')
        self.assertEqual(format_detail(None, None), '')

    def test_public_url_accepts_panel_ports_and_rejects_private_hosts(self):
        self.assertTrue(public_url('http://01.dvxc.link:8880/movie/x/1.mp4'))
        self.assertTrue(public_url('http://23.158.40.171/vauth/x.mp4?token=abc'))
        for url in ('http://127.0.0.1/x', 'http://[::1]/x', 'http://169.254.169.254/x',
                    'http://user@example.com/x', 'javascript:alert(1)',
                    'http://server.local/x', 'http://localhost:8880/x',
                    'https://example.com/a b', 'http://[broken'):
            self.assertFalse(public_url(url), url)

    def test_ids_outside_grammar_never_reach_the_client(self):
        calls = []
        source = Bike(Client(opener=opener_for({'streams': []}, calls)))
        self.assertEqual(source.streams_for_id('movie', 'tt123456'), [])
        self.assertEqual(source.streams_for_id('series', 'tt0944947'), [])
        self.assertEqual(source.streams_for_id('tv', 'tt0111161'), [])
        self.assertEqual(source.streams_for_id('movie', 'tt0111161:1:1'), [])
        self.assertEqual(source.streams_for_id('movie', None), [])
        self.assertEqual(len(calls), 0)

    def test_normalizes_and_dedupes_real_sources(self):
        calls = []
        payload = {'streams': [
            {'name': 'BXStreams | Apoie o projeto', 'title': '┌ x', 'externalUrl': 'https://anuncio.example/x'},
            {'name': 'BXStreams | 1080p',
             'title': '┌ 🎬 Um Sonho de Liberdade\n├ 🇧🇷 Dublado\n├ ⚡ Lucy\n└ 🔗 bxteam.cloud',
             'url': 'http://crcstreaming.info/movie/a/1.mp4'},
            # Mesmo (qualidade, áudio, codinome) em outro painel: duplicata.
            {'name': 'BXStreams | 1080p',
             'title': '┌ 🎬 Outra Grafia\n├ 🇧🇷 Dublado\n├ ⚡ Lucy\n└ 🔗 bxteam.cloud',
             'url': 'http://outro.painel.top/movie/b/2.mp4'},
            {'name': 'BXStreams | 1080p',
             'title': '┌ 🎬 Um Sonho de Liberdade\n├ 🇧🇷 Dublado\n├ ⚡ Misa Amane\n└ 🔗 bxteam.cloud',
             'url': 'http://dbonline.tech-cdn.top/movie/c/3.mp4'},
            {'name': 'BXStreams | 1080p', 'url': 'http://localhost/privado.mp4'},
        ]}
        source = Bike(Client(opener=opener_for(payload, calls)))
        streams = source.streams_for_id('movie', 'tt0111161')
        self.assertEqual(streams, [
            {'url': 'http://crcstreaming.info/movie/a/1.mp4',
             'title': '1080p · Dublado · ⚡ Lucy',
             'behaviorHints': {'notWebReady': True}},
            {'url': 'http://dbonline.tech-cdn.top/movie/c/3.mp4',
             'title': '1080p · Dublado · ⚡ Misa Amane',
             'behaviorHints': {'notWebReady': True}},
        ])
        self.assertIn('/stream/movie/tt0111161.json', calls[0][0])

    def test_series_requires_complete_episode_pair(self):
        calls = []
        payload = {'streams': [
            {'name': 'BXStreams | 4K',
             'title': '┌ 🎬 Game of Thrones\n├ 💿 S01E01\n├ 🇧🇷 Dublado\n├ ⚡ Power\n└ 🔗 bxteam.cloud',
             'url': 'http://catcine.giize.com/series/1.mp4'},
        ]}
        source = Bike(Client(opener=opener_for(payload, calls)))
        self.assertEqual(source.streams_for_id('series', 'tt0944947'), [])
        self.assertEqual(len(calls), 0)
        streams = source.streams_for_id('series', 'tt0944947:1:1')
        self.assertEqual(streams, [
            {'url': 'http://catcine.giize.com/series/1.mp4',
             'title': '4K · Dublado · ⚡ Power',
             'behaviorHints': {'notWebReady': True}},
        ])
        self.assertIn('/stream/series/tt0944947:1:1.json', calls[0][0])

    def test_client_failure_returns_empty_list(self):
        class Broken:
            def streams(self, kind, identifier):
                raise OSError('offline')
        self.assertEqual(Bike(Broken()).streams_for_id('movie', 'tt0111161'), [])


if __name__ == '__main__':
    unittest.main()
