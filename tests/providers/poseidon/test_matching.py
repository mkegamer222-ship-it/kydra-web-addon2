import unittest

from app.providers.poseidon.matching import (
    base_title, metadata_titles, norm_title, rank_candidates, source_id,
    source_kind, source_year, split_season, title_similarity, year_from_value,
)


class TitleTest(unittest.TestCase):
    def test_norm_title_strips_accents_case_and_punctuation(self):
        self.assertEqual(norm_title('  Ação & Aventura!  '), 'acao e aventura')
        self.assertEqual(norm_title('Amélie'), 'amelie')
        self.assertEqual(norm_title(None), '')

    def test_split_season_reads_the_catalog_suffix(self):
        self.assertEqual(split_season('The Walsh Sisters - Temporada 2'),
                         ('The Walsh Sisters', 2))
        self.assertEqual(split_season('Squid Game: Season 2'), ('Squid Game', 2))
        self.assertEqual(split_season('So a Palavra Temporada'), ('So a Palavra Temporada', None))
        self.assertEqual(split_season('Filme Exemplo'), ('Filme Exemplo', None))
        self.assertEqual(base_title('Serie - Temporada 1'), 'Serie')

    def test_title_similarity_rewards_exact_and_token_overlap(self):
        self.assertEqual(title_similarity('Squid Game - Temporada 2', ['Squid Game']), 1.0)
        strong = title_similarity('The Walsh Sisters', ['The Walsh Sisters'])
        self.assertGreater(strong, 0.99)
        partial = title_similarity('Squid Game', ['Game of Thrones'])
        self.assertLess(partial, 0.5)
        self.assertEqual(title_similarity('', ['Squid Game']), 0.0)

    def test_metadata_titles_keeps_searchable_main_and_alternatives(self):
        titles = metadata_titles({
            'name': 'Squid Game', 'originalTitle': '오징어 게임',
            'alternative_titles': ['Round Six', 'squid game'],
        })
        # O catálogo do FilmoQuiz é latino: um título sem letras/números
        # normalizáveis (coreano) não serve de busca e sai da lista.
        self.assertEqual(titles, ['Squid Game', 'Round Six'])
        self.assertEqual(metadata_titles({'originalTitle': 'Amélie'}),
                         ['Amélie'])
        self.assertEqual(metadata_titles(None), [])


class YearTest(unittest.TestCase):
    def test_year_from_value_accepts_years_and_timestamps(self):
        self.assertEqual(year_from_value(2020), 2020)
        self.assertEqual(year_from_value('2020-05-01'), 2020)
        self.assertEqual(year_from_value(1794873298565), 2026)
        self.assertEqual(year_from_value('sem ano'), 0)
        self.assertEqual(year_from_value(None), 0)

    def test_source_year_and_id_validate_the_row(self):
        self.assertEqual(source_year({'vod_year': '2019'}), 2019)
        self.assertEqual(source_id({'id': 150944}), '150944')
        self.assertEqual(source_id({'vod_id': '150944'}), '150944')
        self.assertEqual(source_id({'id': 'tt150944'}), '')
        self.assertEqual(source_id(None), '')


class SourceKindTest(unittest.TestCase):
    def test_movies_are_not_promoted_to_series_by_vod_serial_one(self):
        # `vod_serial=1` aparece também nos filmes; o sufixo de temporada e o
        # total de episódios decidem primeiro.
        self.assertEqual(source_kind(
            {'vod_name': 'Filme Exemplo', 'vod_serial': 1, 'vod_total': 1}), 'movie')
        self.assertEqual(source_kind(
            {'vod_name': 'Serie Exemplo - Temporada 1', 'vod_serial': 1, 'vod_total': 10}),
            'series')
        self.assertEqual(source_kind(
            {'vod_name': 'Série - Temporada 3', 'vod_serial': 3}), 'series')
        self.assertEqual(source_kind({'vod_name': 'Serie', 'vod_total': 8}), 'series')
        self.assertEqual(source_kind({'vod_name': 'Serie', 'vod_serial': 2, 'vod_total': 1}),
                         'series')
        self.assertEqual(source_kind({'vod_name': 'Algo'}), 'movie')
        self.assertEqual(source_kind({'vod_name': 'Algo', 'movieTypeName': 'Série'}), 'series')
        self.assertEqual(source_kind(None), None)


class RankCandidatesTest(unittest.TestCase):
    ROWS = [
        {'id': 1, 'vod_name': 'Squid Game - Temporada 1', 'vod_year': 2021},
        {'id': 2, 'vod_name': 'Squid Game - Temporada 2', 'vod_year': 2024},
        {'id': 3, 'vod_name': 'Outro Título', 'vod_year': 2024},
        {'id': 'tt99', 'vod_name': 'Squid Game'},
    ]

    def test_ordering_prefers_similarity_then_year(self):
        ranked = rank_candidates(self.ROWS, ['Squid Game'], 2024, 'series')
        self.assertEqual([row['id'] for row in ranked], ['2', '1'])
        self.assertEqual([row['season'] for row in ranked], [2, 1])

    def test_weak_candidates_and_invalid_ids_are_dropped(self):
        self.assertEqual(rank_candidates(self.ROWS, ['Completely Different'], 2024, 'movie'), [])
        self.assertEqual(rank_candidates(self.ROWS, ['Squid Game'], 2024, 'series',
                                         exclude={'2'})[0]['id'], '1')

    def test_year_never_discards_a_strong_textual_match(self):
        ranked = rank_candidates([{'id': 7, 'vod_name': 'Squid Game', 'vod_year': 1999}],
                                 ['Squid Game'], 2024, 'movie')
        self.assertEqual(ranked[0]['id'], '7')
        self.assertGreater(ranked[0]['similarity'], 0.9)


if __name__ == '__main__':
    unittest.main()
