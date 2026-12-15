import unittest
from unittest.mock import patch

from app import create_app
from app.providers.poseidon.adapter import PoseidonSource
from app.providers.poseidon.client import FilmoQuizAPIError, FilmoQuizRetryableError
from app.providers.poseidon.overlay import EpisodeOverlay


MOVIE = {
    'id': 124001, 'vod_name': 'Filme Exemplo', 'vod_year': 2020, 'vod_total': 1,
    'vod_serial': 1, 'vod_pic': 'https://uploaded.good-videos.org/images/a.jpg',
    'vod_blurb': 'Sinopse do filme.',
    'audio_type_option': [{'type': 1, 'type_name': 'Legendado'}],
    'vod_collection': [{
        'id': 1, 'collection': 1, 'title': '1',
        'vod_resolution': ['1080', '720'],
        'down_url': 'https://res.good-videos.net/2026/a/b/c/',
    }],
}
SERIES = {
    'id': 150944, 'vod_name': 'The Walsh Sisters - Temporada 2',
    'vod_year': 2026, 'vod_serial': 2, 'vod_total': 5,
    'audio_type_option': [{'type': 1, 'type_name': 'Legendado'}],
    'vod_collection': [
        {'id': 11, 'collection': 1, 'title': '1', 'vod_resolution': ['720'],
         'down_url': 'https://res.good-videos.net/2026/x/o_1'},
        {'id': 12, 'collection': 3, 'title': '3', 'vod_resolution': ['720', '1080'],
         'down_url': 'https://res.good-videos.net/2026/x/o_3/'},
        {'id': 13, 'collection': 4, 'title': '4', 'vod_resolution': ['720'],
         'down_url': 'https://res.good-videos.net/2026/x/o_4/'},
    ],
}
# Forma real de um cartão do /SearchV2: pôster, sinopse e total já vêm nele.
SEARCH_ROWS = [
    {'id': 124001, 'vod_name': 'Filme Exemplo', 'vod_year': 2020, 'vod_total': 1,
     'vod_serial': 1, 'vod_pic': MOVIE['vod_pic'], 'vod_blurb': MOVIE['vod_blurb']},
    {'id': 150944, 'vod_name': 'The Walsh Sisters - Temporada 2', 'vod_year': 2026,
     'vod_total': 5, 'vod_serial': 2},
    {'id': 150945, 'vod_name': 'The Walsh Sisters - Temporada 1', 'vod_year': 2024,
     'vod_total': 5, 'vod_serial': 1},
]


class FakeClient:
    def __init__(self):
        self.details = {'124001': MOVIE, '150944': SERIES, '150945': SERIES}
        self.search_calls = []
        self.detail_calls = []
        self.inits = 0

    def init(self):
        self.inits += 1
        return 'JWT-TESTE'

    def search(self, keyword, page=1, type_id=0, timeout=None):
        self.search_calls.append(keyword)
        return [dict(row) for row in SEARCH_ROWS]

    def detail(self, vod_id, audio_type=None, timeout=None):
        self.detail_calls.append(str(vod_id))
        return self.details.get(str(vod_id), {})


def source_with(fake, persistent=False):
    source = PoseidonSource()
    source._client = fake
    source._overlay = EpisodeOverlay(persistent=persistent)
    return source


class PlaybackUrlTest(unittest.TestCase):
    def test_movie_offers_one_stream_per_advertised_resolution(self):
        source = source_with(FakeClient())
        streams = source.streams('movie', '124001')
        self.assertEqual([stream['url'] for stream in streams], [
            'https://res.good-videos.net/2026/a/b/c/1080/hls/index.m3u8',
            'https://res.good-videos.net/2026/a/b/c/720/hls/index.m3u8',
        ])
        self.assertEqual([stream['title'] for stream in streams],
                         ['FHD 1080P · Legendado', 'HD 720P · Legendado'])
        self.assertEqual({stream['name'] for stream in streams}, {'FilmoQuiz'})

    def test_series_selects_the_episode_by_collection_number(self):
        source = source_with(FakeClient())
        streams = source.streams('series', '150944', 2, 3)
        self.assertEqual([stream['url'] for stream in streams], [
            'https://res.good-videos.net/2026/x/o_3/1080/hls/index.m3u8',
            'https://res.good-videos.net/2026/x/o_3/720/hls/index.m3u8',
        ])

    def test_series_rejects_a_season_the_title_does_not_hold(self):
        source = source_with(FakeClient())
        self.assertEqual(source.streams('series', '150944', 1, 1), [])

    def test_kind_mismatch_and_invalid_ids_return_nothing(self):
        source = source_with(FakeClient())
        self.assertEqual(source.streams('series', '124001'), [])
        self.assertEqual(source.streams('movie', 'not-a-number'), [])
        self.assertEqual(source.streams('movie', '999999'), [])

    def test_detail_without_a_playable_url_yields_no_stream(self):
        fake = FakeClient()
        fake.details['124001'] = {**MOVIE, 'vod_collection': [
            {'id': 1, 'collection': 1, 'vod_resolution': ['720'], 'down_url': ''}]}
        self.assertEqual(source_with(fake).streams('movie', '124001'), [])

    def test_private_and_non_http_urls_are_never_published(self):
        fake = FakeClient()
        for down_url in ('javascript:alert(1)', 'file:///etc/passwd',
                         'https://user:pass@res.good-videos.net/x/', 'ftp://x/y'):
            with self.subTest(down_url=down_url):
                fake.details['124001'] = {**MOVIE, 'vod_collection': [
                    {'id': 1, 'collection': 1, 'vod_resolution': ['720'],
                     'down_url': down_url}]}
                self.assertEqual(source_with(fake).streams('movie', '124001'), [])


class MetaTest(unittest.TestCase):
    def test_meta_reads_detail_and_lists_the_observed_episodes(self):
        source = source_with(FakeClient())
        item = source.meta('series', '150944')
        self.assertEqual(item['id'], 'poseidon:150944')
        self.assertEqual(item['name'], 'The Walsh Sisters - Temporada 2')
        self.assertEqual(item['releaseInfo'], '2026')
        self.assertEqual([video['episode'] for video in item['videos']], [1, 3, 4])
        self.assertEqual(item['videos'][0]['id'], 'poseidon:150944:2:1')
        self.assertEqual(item['videos'][0]['season'], 2)

    def test_movie_meta_has_no_videos_and_keeps_the_poster(self):
        source = source_with(FakeClient())
        item = source.meta('movie', '124001')
        self.assertEqual(item['poster'], MOVIE['vod_pic'])
        self.assertEqual(item['description'], 'Sinopse do filme.')
        self.assertNotIn('videos', item)
        self.assertIsNone(source.meta('series', '124001'))
        self.assertIsNone(source.meta('movie', 'abc'))

    def test_meta_falls_back_to_the_overlay_when_detail_fails(self):
        class OfflineClient(FakeClient):
            def detail(self, vod_id, audio_type=None, timeout=None):
                raise FilmoQuizRetryableError('sem rede')
        source = source_with(OfflineClient())
        self.assertIsNone(source.meta('movie', '124001'))
        source._overlay.put('124001', {'kind': 'movie', 'name': 'Do overlay'})
        self.assertEqual(source.meta('movie', '124001')['name'], 'Do overlay')


class MatchingTest(unittest.TestCase):
    def metadata(self, **extra):
        return {'name': 'The Walsh Sisters', **extra}

    def test_imdb_resolution_picks_the_requested_season_title(self):
        fake = FakeClient()
        source = source_with(fake)
        streams = source.streams_for_imdb('series', self.metadata(releaseInfo='2026'), 2, 3)
        self.assertEqual(streams[0]['url'],
                         'https://res.good-videos.net/2026/x/o_3/1080/hls/index.m3u8')
        # O título da temporada 1 existe no catálogo, mas o detalhe confirmado
        # é o da temporada 2: o id escolhido é 150944.
        self.assertIn('150944', fake.detail_calls)

    def test_movie_resolution_requires_a_confirmed_detail(self):
        source = source_with(FakeClient())
        streams = source.streams_for_imdb('movie', {'name': 'Filme Exemplo',
                                                    'releaseInfo': '2020'})
        self.assertEqual(len(streams), 2)
        self.assertEqual(source.streams_for_imdb('movie', {'name': 'Inexistente'}), [])

    def test_series_without_a_season_is_not_guessed(self):
        source = source_with(FakeClient())
        self.assertEqual(source.streams_for_imdb('series', self.metadata()), [])

    def test_matches_are_cached_and_a_stale_cache_entry_is_dropped(self):
        fake = FakeClient()
        source = source_with(fake)
        source.streams_for_imdb('movie', {'name': 'Filme Exemplo', 'releaseInfo': '2020'})
        searches = len(fake.search_calls)
        source.streams_for_imdb('movie', {'name': 'Filme Exemplo', 'releaseInfo': '2020'})
        self.assertEqual(len(fake.search_calls), searches)
        # O título desapareceu do catálogo: o cache de correspondência não pode
        # insistir em um id que a API já não confirma.
        fake.details.clear()
        fake.search = lambda keyword, page=1, type_id=0, timeout=None: []
        self.assertEqual(source.streams_for_imdb('movie', {
            'name': 'Filme Exemplo', 'releaseInfo': '2020'}), [])

    def test_search_errors_degrade_to_an_empty_selection(self):
        class BrokenClient(FakeClient):
            def search(self, keyword, page=1, type_id=0, timeout=None):
                raise FilmoQuizAPIError(429, '/SearchV2')
        source = source_with(BrokenClient())
        self.assertEqual(source.streams_for_imdb('movie', {'name': 'Filme Exemplo'}), [])


class BudgetTest(unittest.TestCase):
    """A fonte não pode passar do orçamento da rota esperando a API."""

    def test_every_call_receives_an_explicit_timeout(self):
        seen = []

        class SlowClient(FakeClient):
            def search(self, keyword, page=1, type_id=0, timeout=None):
                seen.append(('search', timeout))
                return super().search(keyword, page, type_id)

            def detail(self, vod_id=None, audio_type=None, timeout=None):
                seen.append(('detail', timeout))
                return self.details.get(str(vod_id), {})

        source = source_with(SlowClient())
        source.streams('movie', '124001')
        self.assertEqual([kind for kind, _ in seen], ['detail'])
        self.assertIsNotNone(seen[0][1])

        seen.clear()
        source.streams_for_imdb('movie', {'name': 'Filme Exemplo', 'releaseInfo': '2020'})
        self.assertTrue(seen)
        for kind, timeout in seen:
            self.assertIsInstance(timeout, float, kind)
            self.assertGreater(timeout, 0)
            self.assertLessEqual(timeout, 14.0)

    def test_budget_shrinks_instead_of_restarting_per_call(self):
        seen = []

        class SlowClient(FakeClient):
            def search(self, keyword, page=1, type_id=0, timeout=None):
                seen.append(timeout)
                return []

        source = source_with(SlowClient())
        source.streams_for_imdb('movie', {'name': 'Filme Exemplo'})
        # Cada tentativa seguinte recebe menos tempo que o total do orçamento.
        self.assertTrue(seen)
        self.assertTrue(all(value <= 14.0 for value in seen))
        self.assertGreaterEqual(min(seen), 0.5)

    def test_a_stuck_api_does_not_exceed_the_budget(self):
        import time as _time

        class StuckClient(FakeClient):
            def search(self, keyword, page=1, type_id=0, timeout=None):
                # Simula um socket que respeita o prazo recebido.
                _time.sleep(min(timeout or 0, 0.2))
                raise FilmoQuizAPIError(429, '/SearchV2')

        source = source_with(StuckClient())
        started = _time.monotonic()
        self.assertEqual(source.streams_for_imdb('movie', {'name': 'Filme Exemplo'}), [])
        self.assertLess(_time.monotonic() - started, 3.0)


class DiagnosticsTest(unittest.TestCase):
    def test_probe_reports_the_neutral_search_size(self):
        source = source_with(FakeClient())
        self.assertEqual(source.probe(),
                         {'ok': True, 'detail': '3 resultado(s) na busca neutra'})

    def test_probe_flags_an_empty_catalog(self):
        class EmptyClient(FakeClient):
            def search(self, keyword, page=1, type_id=0, timeout=None):
                return []
        source = source_with(EmptyClient())
        self.assertFalse(source.probe()['ok'])

    def test_diagnostics_before_any_session_is_safe(self):
        self.assertEqual(PoseidonSource().diagnostics(), {'reason': ''})


class RouteIntegrationTest(unittest.TestCase):
    def test_stream_route_formats_and_signs_the_source_name(self):
        source = source_with(FakeClient())
        client = create_app([source]).test_client()
        streams = client.get('/stream/movie/poseidon:124001.json').json['streams']
        self.assertEqual(streams[0]['name'], '🎬 Kydra Web · 🌊Poseidon🌊')
        self.assertEqual(streams[1]['name'], '💛 Apoie o projeto')
        self.assertTrue(streams[0]['url'].endswith('/1080/hls/index.m3u8'))
        # A qualidade é priorizada pelo pipeline comum do addon.
        self.assertIn('1080', streams[0]['title'])

    def test_series_route_requires_a_season_and_episode(self):
        source = source_with(FakeClient())
        client = create_app([source]).test_client()
        self.assertEqual(client.get('/stream/series/poseidon:150944.json').json['streams'], [])
        streams = client.get('/stream/series/poseidon:150944:2:3.json').json['streams']
        urls = [row['url'] for row in streams if row.get('url')]
        self.assertEqual(urls, ['https://res.good-videos.net/2026/x/o_3/1080/hls/index.m3u8',
                                'https://res.good-videos.net/2026/x/o_3/720/hls/index.m3u8'])

    def test_meta_route_serves_the_series_episode_list(self):
        source = source_with(FakeClient())
        client = create_app([source]).test_client()
        meta = client.get('/meta/series/poseidon:150944.json').json['meta']
        self.assertEqual(meta['id'], 'poseidon:150944')
        self.assertEqual(meta['videos'][0]['id'], 'poseidon:150944:2:1')
        self.assertEqual(client.get('/meta/series/poseidon:124001.json').json['meta'], None)

    @patch('app.routes.metadata.lookup')
    def test_imdb_request_reaches_the_source_with_metadata(self, lookup):
        lookup.return_value = {'name': 'Filme Exemplo', 'releaseInfo': '2020'}
        source = source_with(FakeClient())
        client = create_app([source]).test_client()
        streams = client.get('/stream/movie/tt1234567.json').json['streams']
        self.assertTrue(any(row.get('url') for row in streams))
        lookup.assert_called_once()


if __name__ == '__main__':
    unittest.main()


class CatalogSearchTest(unittest.TestCase):
    """Busca do catálogo: responde do cartão, sem /Detail por resultado."""

    def test_movies_and_series_come_from_the_card(self):
        calls = []

        class CardClient(FakeClient):
            def detail(self, vod_id=None, audio_type=None, timeout=None):
                calls.append(str(vod_id))
                return self.details.get(str(vod_id), {})

        source = source_with(CardClient())
        movies = source.search('movie', 'exemplo')
        self.assertEqual([row['id'] for row in movies], ['poseidon:124001'])
        self.assertEqual(movies[0]['type'], 'movie')
        self.assertEqual(movies[0]['releaseInfo'], '2020')
        self.assertEqual(movies[0]['poster'], MOVIE['vod_pic'])
        self.assertEqual(movies[0]['description'], 'Sinopse do filme.')

        # As duas temporadas do sample são séries; o filme não entra.
        series = source.search('series', 'walsh')
        self.assertEqual([row['id'] for row in series], ['poseidon:150944', 'poseidon:150945'])
        self.assertEqual({row['type'] for row in series}, {'series'})
        self.assertEqual(calls, [], 'a busca não deve abrir /Detail por cartão')

    def test_series_are_detected_by_total_not_only_by_name_suffix(self):
        class NoSuffix(FakeClient):
            def search(self, keyword, page=1, type_id=0, timeout=None):
                return [
                    {'id': 555, 'vod_name': 'Serie Sem Sufixo', 'vod_year': 2024,
                     'vod_total': 8},
                    {'id': 556, 'vod_name': 'Filme Unico', 'vod_year': 2024,
                     'vod_total': 1},
                ]

        source = source_with(NoSuffix())
        self.assertEqual([row['id'] for row in source.search('series', 'serie')],
                         ['poseidon:555'])
        self.assertEqual([row['id'] for row in source.search('movie', 'filme')],
                         ['poseidon:556'])

    def test_empty_results_are_explained_in_diagnostics(self):
        class Nothing(FakeClient):
            def search(self, keyword, page=1, type_id=0, timeout=None):
                return []

        source = source_with(Nothing())
        self.assertEqual(source.search('movie', 'inexistente'), [])
        self.assertIn('catálogo sem movie', source.last_reason)

    def test_search_failure_is_reported_without_leaking_credentials(self):
        class Broken(FakeClient):
            def search(self, keyword, page=1, type_id=0, timeout=None):
                raise FilmoQuizAPIError(10002, '/SearchV2')

        source = source_with(Broken())
        self.assertEqual(source.search('movie', 'x'), [])
        self.assertIn('FilmoQuizAPIError', source.last_reason)
        self.assertNotIn('token', source.last_reason.lower())
