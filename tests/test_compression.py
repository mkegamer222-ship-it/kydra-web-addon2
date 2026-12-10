"""Compressão gzip das respostas quando o cliente aceita."""
import gzip
import unittest

from app import create_app


class CompressibleSource:
    prefix = 'f'
    display_name = 'Fonte'

    def meta(self, kind, identifier):
        return {'id': f'f:{identifier}', 'type': kind, 'name': 'Título',
                'description': 'Descrição longa ' * 200}

    def search(self, kind, query):
        return [{'id': 'tt1', 'type': kind, 'name': query}]


class CompressionTest(unittest.TestCase):
    def setUp(self):
        self.client = create_app([CompressibleSource()]).test_client()

    def test_json_is_gzipped_when_accepted(self):
        plain = self.client.get('/meta/movie/f:1.json')
        self.assertGreater(len(plain.data), 1024)
        self.assertIsNone(plain.headers.get('Content-Encoding'))

        response = self.client.get('/meta/movie/f:1.json',
                                   headers={'Accept-Encoding': 'gzip'})
        self.assertEqual(response.headers['Content-Encoding'], 'gzip')
        self.assertEqual(response.headers['Vary'], 'Accept-Encoding')
        self.assertEqual(gzip.decompress(response.data), plain.data)

    def test_not_compressed_without_accept_encoding(self):
        response = self.client.get('/meta/movie/f:1.json',
                                   headers={'Accept-Encoding': 'br'})
        self.assertIsNone(response.headers.get('Content-Encoding'))

    def test_small_and_binary_responses_untouched(self):
        health = self.client.get('/health', headers={'Accept-Encoding': 'gzip'})
        self.assertLess(len(health.data), 1024)
        self.assertIsNone(health.headers.get('Content-Encoding'))

        image = self.client.get('/static/img/kydra-icon-192.png',
                                headers={'Accept-Encoding': 'gzip'})
        self.assertEqual(image.status_code, 200)
        self.assertIsNone(image.headers.get('Content-Encoding'))

    def test_home_html_is_gzipped(self):
        plain = self.client.get('/')
        response = self.client.get('/', headers={'Accept-Encoding': 'gzip'})
        self.assertEqual(response.headers['Content-Encoding'], 'gzip')
        self.assertEqual(gzip.decompress(response.data), plain.data)


if __name__ == '__main__':
    unittest.main()
