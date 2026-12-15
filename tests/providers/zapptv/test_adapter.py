import threading
import unittest
from unittest.mock import Mock, patch

from app import create_app
from app.providers.zapptv.adapter import ZappTVSource
from app.services.http import open_request


class FakeClient:
    def __init__(self):
        self.last_playback = None
        self.last_audio = None
        self.movie_detail = {
            'found': True, 'resid': '456', 'title': 'Filme', 'is_series': False,
            'year': 2001, 'vipflag': 0,
        }
        self.series_detail = {
            'found': True, 'resid': '123', 'title': 'Série Temporada 2',
            'is_series': True, 'season': 2, 'year': 2024, 'vipflag': 0,
        }
        self.episodes = [
            {'num': 1, 'resid': '789', 'title': 'Piloto', 'vipflag': 0},
            {'num': 2, 'resid': '790', 'title': 'Bloqueado', 'vipflag': 1},
        ]
        self.playback = {
            'code': 200, 'previewduration': 0, 'videovipflag': 0,
            'streams': [
                {'url': 'https://example.com/free.m3u8', 'vipflag': 0, 'label': '1080p'},
                {'url': 'ftp://example.com/file.m3u8', 'label': 'Invalid scheme'},
            ],
        }
        self.search_rows = [{'resid': '456', 'title': 'Filme'}]

    def detail_info(self, resid):
        if str(resid) == '123':
            return dict(self.series_detail)
        return dict(self.movie_detail)

    def search_items(self, title, count=20):
        return list(self.search_rows)

    def episodes_items(self, resid):
        return list(self.episodes)

    def playback_info(self, resid, episode_resid, audio=''):
        self.last_playback = (str(resid), str(episode_resid))
        self.last_audio = audio
        return dict(self.playback)


class ZappTVSourceTest(unittest.TestCase):
    def setUp(self):
        self.source = ZappTVSource()
        self.source._client = FakeClient()

    def test_warmup_uses_the_lazy_client_lock(self):
        started, initialized = threading.Event(), threading.Event()

        def run():
            started.set()
            self.source.warmup()

        with patch.object(self.source, '_get_client', side_effect=initialized.set):
            self.source._lock.acquire()
            try:
                thread = threading.Thread(target=run)
                thread.start()
                self.assertTrue(started.wait(1))
                thread.join(0.05)
                self.assertTrue(thread.is_alive(), 'warm-up deve aguardar o lock da sessão')
            finally:
                self.source._lock.release()
            thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertTrue(initialized.is_set())

    def test_lazy_client_initializes_guest_session_once_with_shared_http(self):
        source = ZappTVSource()
        client = Mock()
        with patch('app.providers.zapptv.adapter.ZappTV', return_value=client) as factory:
            self.assertIs(source._get_client(), client)
            self.assertIs(source._get_client(), client)
        factory.assert_called_once_with()
        client.guest_login.assert_called_once_with()
        self.assertEqual(client.timeout, 6)
        self.assertIs(client._open, open_request)

    def test_meta_and_episode_ids_use_the_public_source_prefix(self):
        meta = self.source.meta('series', '123')
        self.assertEqual(meta['id'], 'zeus:123')
        self.assertEqual(meta['videos'], [{
            'id': 'zeus:123:2:1', 'title': 'Piloto', 'season': 2, 'episode': 1,
        }])

    def test_series_playback_uses_api_granted_urls_and_rejects_non_http_streams(self):
        self.source._client.playback['streams'] = [
            {'url': 'https://example.com/free.m3u8', 'vipflag': 0, 'label': '1080p'},
            {'url': 'https://example.com/vip.m3u8', 'vipflag': 1, 'label': 'VIP'},
            {'url': 'https://example.com/login.m3u8', 'islogin': True, 'label': 'Login'},
            {'url': 'ftp://example.com/file.m3u8', 'label': 'Invalid scheme'},
        ]
        streams = self.source.streams('series', '123', '2', '1')
        self.assertEqual({stream['url'] for stream in streams}, {
            'https://example.com/free.m3u8', 'https://example.com/vip.m3u8',
            'https://example.com/login.m3u8',
        })
        self.assertEqual(self.source._client.last_playback, ('123', '789'))
        self.assertEqual(self.source._client.last_audio, 'pt_BR')
        self.assertEqual(self.source.streams('series', '123', '1', '1'), [])
        self.assertEqual(self.source.streams('series', '123', '2', '2'), [])

    def test_keeps_every_quality_even_when_the_master_url_is_shared(self):
        self.source._client.playback['streams'] = [
            {'url': 'https://example.com/master.m3u8', 'quality': '720p', 'label': 'Auto'},
            {'url': 'https://example.com/master.m3u8', 'quality': '1080p', 'label': 'Auto'},
            {'url': 'https://example.com/master.m3u8', 'quality': '720p', 'label': 'Auto'},
        ]

        streams = self.source.streams_for_imdb(
            'movie', {'name': 'Filme', 'releaseInfo': '2001'})

        self.assertEqual(len(streams), 2)
        self.assertEqual({stream['url'] for stream in streams},
                         {'https://example.com/master.m3u8'})
        self.assertEqual({stream['title'] for stream in streams},
                         {'720p · Auto', '1080p · Auto'})

    def test_returns_vip_labeled_1080p_when_api_provides_url_and_keeps_720p(self):
        self.source._client.playback['streams'] = [
            {'url': 'https://example.com/1080.m3u8', 'quality': 'FHD', 'label': '1080P',
             'vipflag': 1, 'islogin': True},
            {'url': 'https://example.com/720.m3u8', 'quality': 'HD', 'label': '720P',
             'vipflag': 0, 'islogin': False},
        ]

        streams = self.source.streams('movie', '456')

        self.assertEqual({stream['url'] for stream in streams}, {
            'https://example.com/1080.m3u8', 'https://example.com/720.m3u8',
        })

    def test_omits_flagged_quality_when_upstream_returns_no_url(self):
        self.source._client.playback['streams'] = [
            {'url': '', 'quality': 'FHD', 'label': '1080P', 'vipflag': 1, 'islogin': True},
            {'url': 'https://example.com/720.m3u8', 'quality': 'HD', 'label': '720P'},
        ]

        streams = self.source.streams('movie', '456')

        self.assertEqual([stream['url'] for stream in streams], ['https://example.com/720.m3u8'])

    @patch('app.routes.metadata.lookup', return_value={
        'name': 'Filme', 'releaseInfo': '2001', 'alternative_titles': [], 'image_paths': [],
    })
    def test_imdb_stream_route_exposes_all_quality_labels(self, lookup):
        self.source._client.playback['streams'] = [
            {'url': 'https://example.com/master.m3u8', 'quality': '720p', 'label': 'Auto'},
            {'url': 'https://example.com/master.m3u8', 'quality': '1080p', 'label': 'Auto'},
        ]
        client = create_app([self.source]).test_client()

        response = client.get('/stream/movie/tt1234567.json')
        video_streams = [stream for stream in response.json['streams'] if stream.get('url')]

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(video_streams), 2)
        self.assertIn('1080p', video_streams[0]['title'])
        self.assertIn('720p', video_streams[1]['title'])
        self.assertEqual(video_streams[0]['url'], video_streams[1]['url'])
        lookup.assert_called_once()

    def test_requests_brazilian_portuguese_and_keeps_its_full_quality_ladder(self):
        self.source._client.playback['streams'] = [
            {'url': 'https://example.com/720.m3u8', 'quality': 'HD', 'label': '720P',
             'language': 'pt_BR'},
            {'url': 'https://example.com/1080.m3u8', 'quality': 'FHD', 'label': '1080P',
             'language': 'pt_BR'},
            {'url': 'https://example.com/en-1080.m3u8', 'quality': 'FHD', 'label': '1080P',
             'language': 'en'},
        ]

        streams = self.source.streams('movie', '456')

        self.assertEqual(self.source._client.last_audio, 'pt_BR')
        self.assertEqual({stream['url'] for stream in streams}, {
            'https://example.com/720.m3u8', 'https://example.com/1080.m3u8',
        })

    def test_rejects_preview_and_unsuccessful_playback_even_when_flags_or_urls_exist(self):
        client = self.source._client
        client.playback['previewduration'] = 30
        self.assertEqual(self.source.streams('movie', '456'), [])
        client.playback['previewduration'] = 0
        client.playback['videovipflag'] = 1
        self.assertEqual(len(self.source.streams('movie', '456')), 1)
        client.playback['code'] = 403
        self.assertEqual(self.source.streams('movie', '456'), [])
        client.playback['code'] = 200
        client.playback['streams'] = [{'url': '', 'vipflag': 1, 'islogin': True}]
        self.assertEqual(self.source.streams('movie', '456'), [])

    def test_imdb_matching_uses_title_and_year_without_treating_resid_as_imdb(self):
        self.assertEqual(len(self.source.streams_for_imdb(
            'movie', {'name': 'Filme', 'releaseInfo': '2001'})), 1)
        self.assertEqual(self.source.streams_for_imdb(
            'movie', {'name': 'Filme', 'releaseInfo': '2002'}), [])

    def test_series_can_match_an_alternative_title_and_requested_season(self):
        client = self.source._client
        client.search_rows = [{'resid': '123', 'title': 'Série Temporada 2'}]
        streams = self.source.streams_for_imdb(
            'series', {'name': 'Series', 'alternative_titles': ['Série']}, '2', '1')
        self.assertEqual(len(streams), 1)
        self.assertEqual(client.last_playback, ('123', '789'))

    def test_cold_login_does_not_consume_search_deadline(self):
        source = ZappTVSource()
        fake = FakeClient()
        clock = {'t': 1000.0}

        def fake_monotonic():
            return clock['t']

        def slow_get_client():
            if source._client is None:
                clock['t'] += 19.0  # login mais lento que o prazo de busca (18s)
                source._client = fake
            return source._client

        source._get_client = slow_get_client
        with patch('app.providers.zapptv.adapter.time.monotonic', side_effect=fake_monotonic):
            streams = source.streams_for_imdb('movie', {'name': 'Filme', 'releaseInfo': '2001'})
        self.assertEqual(len(streams), 1, 'login lento não pode consumir o prazo da busca')

    def test_cold_login_does_not_consume_search_method_deadline(self):
        source = ZappTVSource()
        fake = FakeClient()
        clock = {'t': 1000.0}

        def fake_monotonic():
            return clock['t']

        def slow_get_client():
            if source._client is None:
                clock['t'] += 13.0  # login mais lento que o prazo de busca (12s)
                source._client = fake
            return source._client

        source._get_client = slow_get_client
        with patch('app.providers.zapptv.adapter.time.monotonic', side_effect=fake_monotonic):
            result = source.search('movie', 'Filme')
        self.assertEqual(len(result), 1, 'login lento não pode consumir o prazo da busca')


if __name__ == '__main__':
    unittest.main()
