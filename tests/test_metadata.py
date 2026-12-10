import unittest
import threading
from unittest.mock import patch
from app.services import metadata, tmdb


class MetadataTest(unittest.TestCase):
    @patch('app.services.metadata.cinemeta.lookup', side_effect=RuntimeError('offline'))
    @patch('app.services.metadata.tmdb.lookup', return_value={'id': 123, 'titles': ['Título em português', 'Original'], 'year': '2022', 'images': ['/poster.jpg']})
    def test_tmdb_fallback(self, _tmdb, _cinemeta):
        result = metadata.lookup('movie', 'tt1234567')
        self.assertEqual(result['name'], 'Título em português')
        self.assertEqual(result['tmdb_id'], 123)
        self.assertEqual(result['releaseInfo'], '2022')
        self.assertEqual(result['image_paths'], ['/poster.jpg'])

    @patch('app.services.metadata.cinemeta.lookup', return_value={'name': 'Original', 'releaseInfo': '2020'})
    @patch('app.services.metadata.tmdb.lookup', side_effect=RuntimeError('offline'))
    def test_cinemeta_fallback(self, _tmdb, _cinemeta):
        self.assertEqual(metadata.lookup('movie', 'tt123')['name'], 'Original')

    def test_cinemeta_and_tmdb_run_concurrently(self):
        barrier = threading.Barrier(2)
        def cine(*args):
            barrier.wait(timeout=2)
            return {'name': 'Original'}
        def t(*args):
            barrier.wait(timeout=2)
            return {'id': 1, 'titles': ['Título']}
        with patch('app.services.metadata.cinemeta.lookup', side_effect=cine), \
             patch('app.services.metadata.tmdb.lookup', side_effect=t):
            result = metadata.lookup('movie', 'tt123')
        self.assertEqual(result['name'], 'Original')
        self.assertEqual(result['tmdb_id'], 1)

    @patch('app.services.tmdb._request')
    def test_tmdb_translations_and_partial_detail_failure(self, request):
        request.side_effect = [
            {'movie_results': [{'id': 123, 'title': 'Título', 'original_title': 'Title', 'release_date': '2020-01-01'}]},
            {'alternative_titles': {'titles': [{'title': 'Outro'}]}, 'translations': {'translations': [{'iso_639_1': 'pt', 'data': {'title': 'Traduzido'}}]}}
        ]
        result = tmdb._lookup('movie', 'tt12345', 'test-key-1')
        self.assertEqual(result['titles'], ['Título', 'Title', 'Outro', 'Traduzido'])
        self.assertEqual(result['year'], '2020')
        request.side_effect = [{'movie_results': [{'id': 4, 'title': 'Title'}]}, OSError('offline')]
        self.assertEqual(tmdb._lookup('movie', 'tt12346', 'test-key-2')['titles'], ['Title'])
