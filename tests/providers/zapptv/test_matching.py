import unittest
from app.providers.zapptv.matching import matches
from app.providers.zapptv.reference.zapptv_tmdb import norm_title


class MatchingTest(unittest.TestCase):
    def test_close_title_needs_corroboration(self):
        wanted = {norm_title('The Example Movie')}
        detail = {'found': True, 'is_series': False, 'title': 'The Example Movi', 'year': 2020}
        self.assertTrue(matches(detail, 'movie', wanted, 2020, None, set()))
        self.assertFalse(matches(detail, 'movie', wanted, 0, None, set()))
        self.assertFalse(matches(detail, 'movie', wanted, 2021, None, set()))

    def test_series_year_and_season(self):
        wanted = {norm_title('Example Show')}
        detail = {'found': True, 'is_series': True, 'title': 'Example Show', 'year': 2023, 'season': 2}
        self.assertTrue(matches(detail, 'series', wanted, 2021, '2', set()))
        self.assertFalse(matches(detail, 'series', wanted, 2021, '1', set()))
