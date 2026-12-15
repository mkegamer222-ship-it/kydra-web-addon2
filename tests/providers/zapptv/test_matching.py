import unittest

from app.providers.zapptv.matching import (
    matches, norm_title, similarity, split_season, tmdb_image_path,
)


class MatchingTest(unittest.TestCase):
    def test_title_normalization_and_season_splitting(self):
        self.assertEqual(norm_title('O Segredo & Ação'), 'o segredo e acao')
        self.assertEqual(split_season('Percy Jackson Temporada 2'), ('Percy Jackson', 2))
        self.assertEqual(split_season('Série T3'), ('Série', 3))

    def test_close_movie_title_needs_matching_year_or_image(self):
        wanted = {norm_title('The Example Movie')}
        detail = {'found': True, 'is_series': False, 'title': 'The Example Movi', 'year': 2020}
        self.assertTrue(matches(detail, 'movie', wanted, 2020, None, set()))
        self.assertFalse(matches(detail, 'movie', wanted, 0, None, set()))
        self.assertFalse(matches(detail, 'movie', wanted, 2021, None, set()))

        detail['year'] = 0
        detail['posterurl'] = 'https://image.aiphotoalbum1.com/t/p/w600/poster.jpg'
        self.assertTrue(matches(detail, 'movie', wanted, 0, None, {'/poster.jpg'}))

    def test_series_match_checks_kind_and_season(self):
        wanted = {norm_title('Example Show')}
        detail = {'found': True, 'is_series': True, 'title': 'Example Show',
                  'year': 2023, 'season': 2}
        self.assertTrue(matches(detail, 'series', wanted, 2021, '2', set()))
        self.assertFalse(matches(detail, 'series', wanted, 2021, '1', set()))
        self.assertFalse(matches(detail, 'movie', wanted, 2023, None, set()))
        self.assertFalse(matches(detail, 'series', wanted, 2021, None, set()))

    def test_tmdb_image_path_ignores_unrelated_hosts(self):
        self.assertEqual(tmdb_image_path(
            'https://image.aiphotoalbum1.com/t/p/w600_and_h900_bestv2/abc.jpg'), '/abc.jpg')
        self.assertEqual(tmdb_image_path(
            'https://untrusted.example/t/p/w600/abc.jpg'), '')


if __name__ == '__main__':
    unittest.main()
