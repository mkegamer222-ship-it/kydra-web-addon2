import unittest
from urllib.parse import urlsplit

from app import create_app
from app.services import responses


class StaticBandwidthTest(unittest.TestCase):
    def setUp(self):
        self.app = create_app([])
        self.client = self.app.test_client()

    def test_page_uses_content_hashed_assets_with_immutable_cache(self):
        page = self.client.get('/').get_data(as_text=True)
        for filename, version in self.app.extensions['static_asset_versions'].items():
            url = f'/static/{filename}?v={version}'
            self.assertIn(url, page)
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers['Cache-Control'], 'public, max-age=31536000, immutable')
            etag = response.headers['ETag']
            unchanged = self.client.get(url, headers={'If-None-Match': etag})
            self.assertEqual(unchanged.status_code, 304)
            self.assertEqual(unchanged.headers['Cache-Control'], response.headers['Cache-Control'])
            response.close()
            unchanged.close()

    def test_wrong_missing_or_duplicate_hash_not_cached_immutable(self):
        version = self.app.extensions['static_asset_versions']['css/home.css']
        for suffix in ('', '?v=wrong', '?v=' + version + '&v=wrong'):
            r = self.client.get('/static/css/home.css' + suffix)
            self.assertNotIn('immutable', r.headers.get('Cache-Control', ''))
            self.assertIn('max-age=86400', r.headers.get('Cache-Control', ''))
            r.close()
        missing = self.client.get('/static/not-found.css?v=' + version)
        self.assertNotIn('immutable', missing.headers.get('Cache-Control', ''))
        # O logo do manifest mantém URL e política anteriores para compatibilidade.
        manifest_logo = urlsplit(self.client.get('/manifest.json').json['logo'])
        self.assertFalse(manifest_logo.query)

    def test_losslessly_optimized_images_keep_png_format_and_size_budget(self):
        for path, limit in (('/static/img/kydra-logo.png', 85000),
                            ('/static/img/kydra-icon-192.png', 27000)):
            response = self.client.get(path)
            self.assertEqual(response.mimetype, 'image/png')
            self.assertTrue(response.data.startswith(b'\x89PNG\r\n\x1a\n'))
            self.assertLess(len(response.data), limit)
            response.close()

    def test_compressed_size_breaks_equal_quality_ties(self):
        entry = (b'original content', b'gz', 'application/json', b'larger br')
        with self.app.test_request_context(headers={'Accept-Encoding': 'br, gzip'}):
            r = responses.build(entry)
            self.assertEqual(r.headers['Content-Encoding'], 'gzip')
            self.assertEqual(r.data, b'gz')
        with self.app.test_request_context(headers={'Accept-Encoding': 'br;q=1, gzip;q=0.5'}):
            r = responses.build(entry)
            self.assertEqual(r.headers['Content-Encoding'], 'br')


if __name__ == '__main__':
    unittest.main()
