import copy
import unittest
from app.providers.carnaval.adapter import Carnaval, public_url


class FakeClient:
    origin = 'https://api.hcxoc.com'
    def __init__(self):
        self.calls = []
        self.details = {'1': {'id': '1', 'title': 'Filme', 'movieType': 2,
                             'episodes': [{'id': '11', 'number': 1,
                                           'tracks': [{'languageId': 1024, 'languageName': 'Portugues'}],
                                           'videos': [{'resolution': 2, 'resolutionDescription': 'HD 720P'},
                                                      {'resolution': 3, 'premiumProPermission': True}]}]}}
    def search(self, title):
        self.calls.append(('search', title))
        return [{'id': '1', 'title': 'Filme'}]
    def detail(self, mid):
        self.calls.append(('detail', mid))
        return copy.deepcopy(self.details.get(str(mid)))
    def play(self, mid, ep, resolution, language):
        self.calls.append(('play', mid, ep, resolution, language))
        return {'videoUrl': 'https://cdn.example/video.m3u8', 'isPreview': False}


class CarnavalTest(unittest.TestCase):
    def setUp(self):
        self.client = FakeClient()
        self.source = Carnaval(self.client)

    def test_movie_and_headers(self):
        result = self.source.streams_for_imdb('movie', {'name': 'Filme'})
        self.assertEqual(self.client.calls[-1], ('play', '1', '11', '2', '1024'))
        self.assertEqual(result, [{'url': 'https://cdn.example/video.m3u8', 'title': 'HD 720P',
            'behaviorHints': {'notWebReady': True, 'proxyHeaders': {'request': {
                'User-Agent': 'Mozilla/5.0', 'Origin': 'https://api.hcxoc.com',
                'Referer': 'https://api.hcxoc.com/'}}}}])

    def test_series_requires_exact_season_and_episode(self):
        self.client.search = lambda title: [{'id': '1', 'title': 'Série'}]
        self.client.details = {
            '1': {'id': '1', 'title': 'Série', 'movieType': 1,
                  'seasons': [{'number': 1, 'movieId': '1'}, {'number': 2, 'movieId': '2'}], 'episodes': []},
            '2': {'id': '2', 'title': 'Série', 'movieType': 1,
                  'episodes': [{'id': '25', 'number': 5, 'videos': [{'resolution': 2}]}]},
        }
        self.assertEqual(len(self.source.streams_for_imdb('series', {'name': 'Série'}, '2', '5')), 1)
        self.assertEqual(self.client.calls[-1], ('play', '2', '25', '2', '1024'))
        self.assertEqual(self.source.streams_for_imdb('series', {'name': 'Série'}, '3', '5'), [])
        self.assertEqual(self.source.streams_for_imdb('series', {'name': 'Série'}, '2', '6'), [])
        self.assertEqual(self.source.streams_for_imdb('series', {'name': 'Série'}, None, '1'), [])

    def test_rejects_wrong_kind_ambiguous_and_weak_title(self):
        self.assertEqual(self.source.streams_for_imdb('series', {'name': 'Filme'}, '1', '1'), [])
        self.assertEqual(self.source.streams_for_imdb('movie', {'name': 'Outro'}), [])
        second = copy.deepcopy(self.client.details['1']); second['id'] = '2'
        self.client.details['2'] = second
        self.client.search = lambda title: [{'id': '1', 'title': 'Filme'}, {'id': '2', 'title': 'Filme'}]
        self.assertEqual(self.source.streams_for_imdb('movie', {'name': 'Filme'}), [])

    def test_alternate_title(self):
        self.assertEqual(len(self.source.streams_for_imdb('movie', {'name': 'Outro', 'alternative_titles': ['Filme']})), 1)

    def test_denied_preview_and_premium_not_returned(self):
        for blocked in ({'permissionDenied': True}, {'isPreview': True}, {'vipFlag': 1}):
            self.client.play = lambda *args, blocked=blocked: {'videoUrl': 'https://cdn.example/v.m3u8', **blocked}
            self.assertEqual(self.source.streams_for_imdb('movie', {'name': 'Filme'}), [])
        self.client.details['1']['episodes'][0]['videos'] = [{'resolution': 3, 'premiumProPermission': True}]
        self.assertEqual(self.source.streams_for_imdb('movie', {'name': 'Filme'}), [])

    def test_rejects_unsafe_media_urls(self):
        for url in ['http://127.0.0.1/x', 'http://[::1]/x', 'http://169.254.169.254/x',
                    'http://example.com@localhost/x', 'javascript:alert(1)', 'http://server.local/x',
                    'http://example.com:8080/x', 'http://[broken']:
            self.assertFalse(public_url(url), url)

class CatalogTest(unittest.TestCase):
    def setUp(self):
        self.client = FakeClient()
        self.source = Carnaval(self.client)

    def test_search_movie_meta_and_stream(self):
        self.client.details['1'].update({'coverVerticalUrl': 'https://cdn.example/poster.jpg', 'introduction': 'Sinopse'})
        rows = self.source.search('movie', 'Filme')
        self.assertEqual(rows[0], {'id': 'kydra3:1', 'type': 'movie', 'name': 'Filme',
                                   'poster': 'https://cdn.example/poster.jpg', 'description': 'Sinopse'})
        self.assertEqual(self.source.search('series', 'Filme'), [])
        self.assertEqual(self.source.meta('movie', '1'), rows[0])
        self.assertEqual(self.source.streams('movie', '1')[0]['url'], 'https://cdn.example/video.m3u8')

    def test_series_catalog_lists_all_seasons_and_uses_correct_source_id(self):
        self.client.details = {
            '1': {'id': 1, 'title': 'Série', 'movieType': 1,
                  'seasons': [{'number': 1, 'movieId': 1}, {'number': 2, 'movieId': 2}],
                  'episodes': [{'id': 10, 'number': 1, 'title': 'Primeiro'}]},
            '2': {'id': 2, 'title': 'Série', 'movieType': 1,
                  'episodes': [{'id': 25, 'number': 5, 'title': 'Quinto', 'videos': [{'resolution': 2}]}]}}
        self.client.search = lambda query: [{'id': 1, 'title': 'Série'}]
        self.assertEqual(self.source.search('series', 'Série')[0]['id'], 'kydra3:1')
        videos = self.source.meta('series', '1')['videos']
        self.assertEqual([v['id'] for v in videos], ['kydra3:1:1:1', 'kydra3:1:2:5'])
        self.assertEqual(len(self.source.streams('series', '1', '2', '5')), 1)
        self.assertEqual(self.client.calls[-1], ('play', '2', '25', '2', '1024'))
        self.assertEqual(self.source.streams('series', '1', '2', '4'), [])

    def test_search_isolates_bad_detail_and_rejects_invalid_meta(self):
        self.client.search = lambda query: [{'id': '2'}, {'id': '1'}, {'id': '1'}, {'id': '../x'}]
        original = self.client.detail
        def detail(mid):
            if mid == '2': raise OSError('offline')
            return original(mid)
        self.client.detail = detail
        self.assertEqual(len(self.source.search('movie', 'Filme')), 1)
        self.assertIsNone(self.source.meta('series', '1'))
        self.assertEqual(self.source.streams('movie', 'bad'), [])
