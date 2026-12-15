import copy
import time
import unittest
from unittest.mock import patch

from app import create_app
from app.providers.carnavalflicks.adapter import CarnavalFlicksSource
from app.providers.carnavalflicks.client import CarnavalAPIError


FREE_QUALITIES = [
    {'resolution': 1, 'resolutionDescription': 'SD 480P', 'premiumProPermission': False},
    {'resolution': 2, 'resolutionDescription': 'HD 720P', 'premiumProPermission': False},
    {'resolution': 3, 'resolutionDescription': 'FHD 1080P', 'premiumProPermission': True},
]
PORTUGUESE_TRACK = {
    'languageId': 1024, 'languageName': 'Português', 'abbreviate': 'pt',
    'isDefault': False, 'existIndividualVideo': False,
}


def episode(identifier, number, title):
    return {
        'id': str(identifier), 'number': number, 'title': title,
        'videos': copy.deepcopy(FREE_QUALITIES),
        'tracks': [
            {'languageId': 1003, 'languageName': 'English', 'abbreviate': 'en', 'isDefault': True},
            copy.deepcopy(PORTUGUESE_TRACK),
        ],
        'audioLabel': 'DUB',
    }


class FakeClient:
    def __init__(self):
        self.details = {
            '456': {
                'id': '456', 'title': 'Filme Exemplo', 'movieType': 2, 'movieTypeName': 'Movies',
                'year': 2020, 'coverVerticalImage': 'https://img.example/poster.jpg',
                'coverHorizontalImage': 'https://img.example/background.jpg',
                'briefIntroduction': 'Sinopse do filme.',
                'episodes': [episode('457', 1, 'Filme Exemplo')],
            },
            '123': {
                'id': '123', 'title': 'Squid Game', 'movieType': 1, 'movieTypeName': 'TV shows',
                'seasonNumber': 1, 'publishTime': 1794873298565,
                'seasons': [
                    {'movieId': '123', 'number': 1, 'isCurrent': False},
                    {'movieId': '223', 'number': 2, 'isCurrent': True},
                ],
                'episodes': [episode('101', 1, 'Red Light, Green Light')],
            },
            '223': {
                'id': '223', 'title': 'Squid Game', 'movieType': 1, 'movieTypeName': 'TV shows',
                'seasonNumber': 2,
                'episodes': [
                    episode('201', 1, 'Bread and Circuses'),
                    episode('202', 2, 'Halloween Party'),
                ],
            },
        }
        self.search_rows = [{'id': '123', 'title': 'Squid Game', 'movieType': 1}]
        self.search_calls = []
        self.playback_calls = []
        self.playback = {
            'code': 200,
            'data': {
                'videoUrl': 'https://cdn.example/free.m3u8',
                'expireTime': int((time.time() + 3600) * 1000),
                'isPreview': False,
                'permissionDenied': False,
                'inBlacklist': False,
                'vipDomain': False,
                'videos': copy.deepcopy(FREE_QUALITIES),
            },
        }
        self.playback_by_resolution = {}
        self.playback_errors = {}

    def warmup(self):
        return None

    def search_items(self, query, count=20):
        self.search_calls.append(query)
        return copy.deepcopy(self.search_rows[:count])

    def detail_info(self, identifier):
        detail = self.details.get(str(identifier))
        return copy.deepcopy(detail) if detail else None

    def playback_info(self, movie_id, episode_id, language_id='1024', resolution='3'):
        resolution = str(resolution)
        self.playback_calls.append((str(movie_id), str(episode_id), str(language_id), resolution))
        if resolution in self.playback_errors:
            raise self.playback_errors[resolution]
        return copy.deepcopy(self.playback_by_resolution.get(resolution, self.playback))


class CarnavalFlicksSourceTest(unittest.TestCase):
    def setUp(self):
        self.source = CarnavalFlicksSource()
        self.source._client = FakeClient()

    def test_public_identity_and_meta_use_the_source_prefix(self):
        self.assertEqual(self.source.prefix, 'atena')
        self.assertEqual(self.source.display_name, '🦉Atena🦉')

        meta = self.source.meta('movie', '456')

        self.assertEqual(meta['id'], 'atena:456')
        self.assertEqual(meta['type'], 'movie')
        self.assertEqual(meta['name'], 'Filme Exemplo')
        self.assertEqual(meta['poster'], 'https://img.example/poster.jpg')
        self.assertEqual(meta['background'], 'https://img.example/background.jpg')
        self.assertEqual(meta['description'], 'Sinopse do filme.')
        self.assertEqual(meta['releaseInfo'], '2020')
        self.assertIsNone(self.source.meta('series', '456'))

    def test_series_meta_enumerates_episodes_by_season(self):
        meta = self.source.meta('series', '123')

        self.assertEqual(meta['id'], 'atena:123')
        self.assertEqual(meta['videos'], [
            {'id': 'atena:123:1:1', 'title': 'Red Light, Green Light',
             'season': 1, 'episode': 1},
            {'id': 'atena:123:2:1', 'title': 'Bread and Circuses',
             'season': 2, 'episode': 1},
            {'id': 'atena:123:2:2', 'title': 'Halloween Party',
             'season': 2, 'episode': 2},
        ])

    def test_movie_keeps_720p_when_api_denies_1080p(self):
        self.source._client.playback_errors['3'] = CarnavalAPIError(403, 'getVideo2')

        streams = self.source.streams('movie', '456')

        self.assertEqual(self.source._client.playback_calls, [
            ('456', '457', '1024', '3'), ('456', '457', '1024', '2'),
        ])
        self.assertEqual(streams, [{
            'name': 'CarnavalFlicks', 'title': 'HD 720P · Dublado',
            'url': 'https://cdn.example/free.m3u8',
        }])

    def test_returns_api_provided_1080p_even_when_tier_flags_remain_set_and_keeps_720p(self):
        streams = self.source.streams('movie', '456')

        self.assertEqual(self.source._client.playback_calls, [
            ('456', '457', '1024', '3'), ('456', '457', '1024', '2'),
        ])
        self.assertEqual([stream['title'] for stream in streams], [
            'FHD 1080P · Dublado', 'HD 720P · Dublado',
        ])

    def test_denied_1080p_falls_back_to_free_720p(self):
        self.source._client.playback_errors['3'] = CarnavalAPIError(403, 'getVideo2')

        streams = self.source.streams('movie', '456')

        self.assertEqual(self.source._client.playback_calls, [
            ('456', '457', '1024', '3'), ('456', '457', '1024', '2'),
        ])
        self.assertEqual([stream['title'] for stream in streams], ['HD 720P · Dublado'])

    def test_explicit_1080p_permission_denial_falls_back_without_returning_it(self):
        denied_1080 = copy.deepcopy(self.source._client.playback)
        denied_1080['data']['permissionDenied'] = True
        self.source._client.playback_by_resolution['3'] = denied_1080

        streams = self.source.streams('movie', '456')

        self.assertEqual([stream['title'] for stream in streams], ['HD 720P · Dublado'])
        self.assertEqual(self.source._client.playback_calls, [
            ('456', '457', '1024', '3'), ('456', '457', '1024', '2'),
        ])

    def test_series_resolves_requested_season_and_episode_at_available_qualities(self):
        streams = self.source.streams('series', '123', '2', '1')

        self.assertEqual(self.source._client.playback_calls, [
            ('223', '201', '1024', '3'), ('223', '201', '1024', '2'),
        ])
        self.assertEqual([stream['title'] for stream in streams], [
            'FHD 1080P · Dublado', 'HD 720P · Dublado',
        ])
        self.assertTrue(all(stream['url'] == 'https://cdn.example/free.m3u8'
                            for stream in streams))
        self.assertEqual(self.source.streams('series', '123', '3', '1'), [])
        self.assertEqual(self.source.streams('series', '123', '2', '99'), [])

    def test_imdb_match_uses_an_alternative_title_and_does_not_reject_catalog_year(self):
        streams = self.source.streams_for_imdb(
            'series', {'name': 'Round 6', 'alternative_titles': ['Squid Game'],
                       'releaseInfo': '2021'}, '1', '1')

        self.assertEqual(len(streams), 2)
        self.assertEqual(self.source._client.search_calls, ['Round 6'])
        self.assertEqual(self.source._client.playback_calls, [
            ('123', '101', '1024', '3'), ('123', '101', '1024', '2'),
        ])

    def test_720p_is_not_requested_when_restricted_after_1080p_denial(self):
        self.source._client.details['456']['episodes'][0]['videos'][1]['premiumProPermission'] = True
        self.source._client.playback_errors['3'] = CarnavalAPIError(403, 'getVideo2')

        self.assertEqual(self.source.streams('movie', '456'), [])
        self.assertEqual(self.source._client.playback_calls, [('456', '457', '1024', '3')])

    def test_rejects_denied_preview_blacklisted_vip_expired_and_non_http_streams(self):
        original = copy.deepcopy(self.source._client.playback)
        mutations = (
            ('permissionDenied', True), ('isPreview', True), ('inBlacklist', True),
            ('vipDomain', True), ('versionTooLow', True), ('expireTime', 1),
            ('videoUrl', 'ftp://cdn.example/a.m3u8'),
        )
        for field, value in mutations:
            with self.subTest(field=field):
                blocked = copy.deepcopy(original)
                blocked['data'][field] = value
                self.source._client.playback_by_resolution = {'3': blocked, '2': blocked}
                self.assertEqual(self.source.streams('movie', '456'), [])

        self.source._client.playback_by_resolution = {}
        self.source._client.playback['data']['videos'][1]['premiumProPermission'] = True
        self.source._client.playback_errors['3'] = CarnavalAPIError(403, 'getVideo2')
        self.assertEqual(self.source.streams('movie', '456'), [])

    def test_unknown_or_mismatched_imdb_title_does_not_return_a_stream(self):
        self.source._client.search_rows = [{'id': '123', 'title': 'Unrelated Title', 'movieType': 1}]
        self.assertEqual(self.source.streams_for_imdb(
            'series', {'name': 'Completely Different', 'releaseInfo': '2021'}, '1', '1'), [])

    def test_addon_route_labels_stream_with_public_name(self):
        client = create_app([self.source]).test_client()

        response = client.get('/stream/movie/atena:456.json')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['streams'][0]['name'], '🎬 Kydra Web · 🦉Atena🦉')
        self.assertEqual(response.json['streams'][0]['url'], 'https://cdn.example/free.m3u8')


if __name__ == '__main__':
    unittest.main()
