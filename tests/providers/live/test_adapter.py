import io
import unittest
from unittest.mock import patch

from app.providers.live.adapter import LiveChannels

PLAYLIST = '\n'.join([
    '#EXTM3U',
    '#EXTINF:-1 tvg-id="Ae.br" tvg-logo="https://example.com/ae.png" group-title="✔️ FILMES & SÉRIES",A&E FHD',
    'http://zuply.top/user/pass/100.ts',
    '#EXTINF:-1 tvg-id="Espn.br" tvg-logo="https://example.com/espn.png" group-title="⚽ ESPN",ESPN 1 HD',
    'http://zuply.top/user/pass/101.m3u8?token=abc',
    '#EXTINF:-1 tvg-id="Gov.br" group-title="✔️ ABERTOS",Canal Gov',
    'javascript:alert(1)',
])


def response(body=PLAYLIST):
    return io.BytesIO(body.encode('utf-8'))


class LiveChannelsTest(unittest.TestCase):
    def test_catalog_meta_and_stream_use_kydra_identifiers(self):
        requests = []

        def opener(request, timeout):
            requests.append((request, timeout))
            return response()

        source = LiveChannels(opener)
        metas = source.catalog('tv')
        self.assertEqual([meta['id'] for meta in metas], ['kydratv:ae', 'kydratv:espn-1'])
        self.assertEqual(metas[0]['name'], 'A&E')
        self.assertEqual(metas[0]['poster'], 'https://example.com/ae.png')
        self.assertEqual(metas[0]['behaviorHints'], {'isLive': True})
        self.assertEqual(source.meta('tv', 'espn-1')['name'], 'ESPN 1')
        self.assertIsNone(source.meta('tv', 'unknown'))
        self.assertIsNone(source.meta('movie', 'ae'))

        streams = source.streams('tv', 'espn-1')
        self.assertEqual(len(streams), 1)
        self.assertEqual(streams[0]['title'], 'Compatibilidade')
        self.assertTrue(streams[0]['url'].startswith('/hls/'))
        self.assertTrue(streams[0]['url'].endswith('.m3u8'))
        self.assertTrue(streams[0]['_relative'])
        self.assertEqual(source.streams('tv', 'canal-gov'), [])
        self.assertEqual(source.streams('tv', 'espn-1', 1, 1), [])
        self.assertEqual(len(requests), 1)
        self.assertTrue(requests[0][0].full_url.startswith('https://textdb.online/'))

    def test_no_stream_is_exposed_when_relay_host_is_not_allowed(self):
        source = LiveChannels(lambda *args, **kwargs: response(PLAYLIST.replace('zuply.top', 'example.com')))
        self.assertEqual(source.streams('tv', 'espn-1'), [])

    def test_search_genre_and_pagination(self):
        source = LiveChannels(lambda *args, **kwargs: response())
        self.assertEqual([meta['name'] for meta in source.catalog('tv', search='a&e')], ['A&E'])
        self.assertEqual([meta['name'] for meta in source.catalog('tv', genre='⚽ ESPN')], ['ESPN 1'])
        self.assertEqual(source.catalog('tv', skip=1)[0]['name'], 'ESPN 1')
        self.assertEqual(source.catalog('tv', skip='invalid')[0]['name'], 'A&E')
        self.assertEqual(source.catalog('movie', search='A&E'), [])

    def test_search_index_and_order_are_reused_until_refresh(self):
        from app.providers.live import adapter
        source = LiveChannels(lambda *args, **kwargs: response())
        original = adapter.search_key
        with patch.object(adapter, 'search_key', wraps=original) as normalize:
            self.assertEqual([m['name'] for m in source.catalog('tv', search='espn')], ['ESPN 1'])
            initial = normalize.call_count
            self.assertEqual([m['name'] for m in source.catalog('tv', search='a&e')], ['A&E'])
            self.assertEqual(normalize.call_count, initial + 1)  # apenas a nova pesquisa

    def test_catalog_is_cached(self):
        calls = []
        now = [0.0]

        def opener(*args, **kwargs):
            calls.append(1)
            return response()

        source = LiveChannels(opener, cache_ttl=10, clock=lambda: now[0])
        source.catalog('tv')
        source.catalog('tv', search='ESPN')
        self.assertEqual(len(calls), 1)
        now[0] = 11.0
        source.catalog('tv')
        self.assertEqual(len(calls), 2)

    def test_stale_catalog_survives_temporary_failure(self):
        calls = []

        def opener(*args, **kwargs):
            calls.append(1)
            if len(calls) > 1:
                raise OSError('offline')
            return response()

        now = [0.0]
        source = LiveChannels(opener, cache_ttl=1, clock=lambda: now[0])
        self.assertEqual(len(source.catalog('tv')), 2)
        now[0] = 2.0
        self.assertEqual(len(source.catalog('tv')), 2)

    def test_invalid_initial_playlist_raises(self):
        source = LiveChannels(lambda *args, **kwargs: response('<html>erro</html>'))
        with self.assertRaises(ValueError):
            source.catalog('tv')


if __name__ == '__main__':
    unittest.main()
