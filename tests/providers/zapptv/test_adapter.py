import unittest
from app.providers.zapptv.adapter import SourceOne


class Client:
    def detail_info(self, resid):
        return {'found': True, 'resid': resid, 'title': 'Série', 'is_series': True, 'season': 2}
    def search_items(self, title, count=20):
        return [{'resid': '123', 'title': 'Série Temporada 2'}]
    def episodes_items(self, resid):
        return [{'num': 1, 'resid': '789', 'title': 'Piloto'}]
    def playback_info(self, resid, ep):
        self.last = (resid, ep)
        return {'code': 200, 'previewduration': 0, 'streams': [
            {'url': 'https://example.com/free.m3u8', 'vipflag': 0, 'label': 'HD'},
            {'url': 'https://example.com/vip.m3u8', 'vipflag': 1}]}


class SourceTest(unittest.TestCase):
    def setUp(self):
        self.source = SourceOne()
        self.source._client = Client()

    def test_series_metadata_and_episode_stream(self):
        meta = self.source.meta('series', '123')
        self.assertEqual(meta['videos'][0]['id'], 'kydra1:123:2:1')
        streams = self.source.streams('series', '123', '2', '1')
        self.assertEqual(len(streams), 1)
        self.assertEqual(self.source._client.last, ('123', '789'))
        self.assertEqual(self.source.streams('series', '123', '1', '1'), [])

    def test_imdb_matching_requires_matching_title_and_season(self):
        self.assertEqual(len(self.source.streams_for_imdb('series', {'name': 'Série'}, '2', '1')), 1)
        self.assertEqual(self.source.streams_for_imdb('series', {'name': 'Outra'}, '2', '1'), [])
        self.assertEqual(self.source.streams_for_imdb('series', {'name': 'Série'}, '1', '1'), [])

    def test_alternative_title_is_used(self):
        streams = self.source.streams_for_imdb('series', {'name': 'Series', 'alternative_titles': ['Série']}, '2', '1')
        self.assertEqual(len(streams), 1)

    def test_movie_matching_rejects_different_year(self):
        self.source._client.search_items = lambda *args, **kwargs: [{'resid': '123', 'title': 'Filme'}]
        self.source._client.detail_info = lambda resid: {'found': True, 'resid': resid, 'title': 'Filme', 'is_series': False, 'year': 2001}
        self.assertEqual(self.source.streams_for_imdb('movie', {'name': 'Filme', 'releaseInfo': '2002'}), [])
        self.assertEqual(len(self.source.streams_for_imdb('movie', {'name': 'Filme', 'releaseInfo': '2001'})), 1)

    def test_collects_distinct_streams_and_deduplicates(self):
        client = self.source._client
        client.search_items = lambda *args, **kwargs: [{'resid': '123', 'title': 'Filme'}, {'resid': '456', 'title': 'Filme'}]
        client.detail_info = lambda resid: {'found': True, 'resid': resid, 'title': 'Filme', 'is_series': False, 'year': 2001}
        client.playback_info = lambda resid, ep: {'code': 200, 'streams': [
            {'url': 'https://example.com/shared.m3u8'}, {'url': f'https://example.com/{resid}.m3u8'}]}
        result = self.source.streams_for_imdb('movie', {'name': 'Filme', 'releaseInfo': '2001'})
        self.assertEqual(len(result), 3)

    def test_preview_is_not_returned(self):
        self.source._client.playback_info = lambda *args: {'code': 200, 'previewduration': 30, 'streams': [{'url': 'https://example.com/preview'}]}
        self.assertEqual(self.source.streams('movie', '123'), [])
