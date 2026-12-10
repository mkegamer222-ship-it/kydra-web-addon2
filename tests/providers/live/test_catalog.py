import unittest

from app.providers.live.catalog import build_channels, clean_name, hls_url, parse_m3u, slugify, valid_http_url


class LiveCatalogTest(unittest.TestCase):
    def test_clean_name_and_slug(self):
        self.assertEqual(clean_name('A&E FHD'), 'A&E')
        self.assertEqual(clean_name('CAZE TV 01 HD²'), 'CAZE TV 01 ²')
        self.assertEqual(slugify('A&E'), 'ae')
        self.assertEqual(slugify('São Paulo'), 'sao-paulo')

    def test_playlist_is_parsed_and_deduplicated(self):
        playlist = '\n'.join([
            '#EXTM3U',
            '#EXTINF:-1 tvg-id="Ae.br" tvg-logo="https://example.com/ae.png" group-title="Filmes",A&E FHD',
            'http://example.com/user/pass/100.ts',
            '#EXTINF:-1 tvg-id="Ae.br" group-title="Filmes",A&E HD',
            'http://example.com/user/pass/101.ts',
            '#EXTINF:-1 tvg-id="Other.br" group-title="Esportes",ESPN HD',
            'http://example.com/user/pass/102.m3u8?token=abc',
        ])
        channels = build_channels(parse_m3u(playlist))
        self.assertEqual([channel['slug'] for channel in channels], ['ae', 'espn'])
        self.assertEqual(channels[0]['stream_id'], '100')
        self.assertEqual(channels[0]['display_name'], 'A&E')
        self.assertEqual(channels[1]['group'], 'Esportes')

    def test_slug_collision_gets_numeric_suffix(self):
        playlist = '\n'.join([
            '#EXTM3U',
            '#EXTINF:-1 tvg-id="Caze.br",CAZE TV 01 HD',
            'http://example.com/1.ts',
            '#EXTINF:-1 tvg-id="Caze.br",CAZE TV 01 HD²',
            'http://example.com/2.ts',
        ])
        self.assertEqual([channel['slug'] for channel in build_channels(parse_m3u(playlist))],
                         ['caze-tv-01', 'caze-tv-01-2'])

    def test_hls_url_preserves_query_and_rejects_other_schemes(self):
        self.assertEqual(hls_url('http://example.com/123.ts?token=abc'),
                         'http://example.com/123.m3u8?token=abc')
        self.assertEqual(hls_url('https://example.com/123.m3u8'),
                         'https://example.com/123.m3u8')
        self.assertEqual(hls_url('javascript:alert(1)'), '')

    def test_invalid_http_urls_are_rejected(self):
        self.assertFalse(valid_http_url('https://example.com/a b'))
        self.assertFalse(valid_http_url('https://[invalid'))
        self.assertFalse(valid_http_url('javascript:alert(1)'))
        self.assertTrue(valid_http_url('https://example.com/logo.png'))


if __name__ == '__main__':
    unittest.main()
