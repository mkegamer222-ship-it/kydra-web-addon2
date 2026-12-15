import unittest

from app.providers.carnavalflicks.matching import (
    metadata_titles, norm_title, rank_candidates, source_id, source_kind,
    title_similarity, year_from_value,
)


class CarnavalMatchingTest(unittest.TestCase):
    def test_normalizes_accents_and_season_suffixes(self):
        self.assertEqual(norm_title('Série & Ação Temporada 2'), 'serie e acao')
        self.assertEqual(title_similarity('Round 6', ['Squid Game', 'Round 6']), 1.0)
        self.assertLess(title_similarity('The Last Voyage of Demeter', ['The Last of Us']), 0.75)

    def test_metadata_titles_keep_alternatives_without_duplicates(self):
        self.assertEqual(metadata_titles({
            'name': 'Round 6',
            'originalTitle': 'Squid Game',
            'alternative_titles': ['Squid Game', 'El juego del calamar'],
        }), ['Round 6', 'Squid Game', 'El juego del calamar'])

    def test_source_kind_and_id_read_the_observed_api_fields(self):
        self.assertEqual(source_kind({'movieType': 1, 'movieTypeName': 'TV shows'}), 'series')
        self.assertEqual(source_kind({'movieType': 2, 'movieTypeName': 'Movies'}), 'movie')
        self.assertEqual(source_id({'movieId': 123}), '123')
        self.assertEqual(source_id({'id': 'invalid'}), '')

    def test_catalog_publish_time_is_only_a_weak_signal_for_strong_titles(self):
        target_year = 2021
        rows = [{'id': '123', 'title': 'Squid Game', 'movieType': 1,
                 'publishTime': 1794873298565}]

        candidates = rank_candidates(rows, ['Round 6', 'Squid Game'], target_year, 'series')

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]['similarity'], 1.0)
        self.assertEqual(source_id(candidates[0]['row']), '123')

    def test_weak_old_title_is_discarded_when_year_is_far_away(self):
        rows = [{'id': '123', 'title': 'Alpha Beta Gamma Delta', 'movieType': 1,
                 'year': 2000}]
        self.assertEqual(rank_candidates(
            rows, ['Alpha Beta Gamma Epsilon'], 2025, 'series'), [])

    def test_year_parser_accepts_years_and_millisecond_timestamps(self):
        self.assertEqual(year_from_value('2021-06-01'), 2021)
        self.assertEqual(year_from_value(1794873298565), 2026)


if __name__ == '__main__':
    unittest.main()
