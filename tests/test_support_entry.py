"""A entrada de apoio (Discord) fica em segundo lugar em toda lista não vazia."""
import unittest
from unittest.mock import patch

from app import create_app


class SupportEntryTest(unittest.TestCase):
    def test_support_entry_is_second_in_every_non_empty_list(self):
        source = type('Source', (), {
            'prefix': 'kydra1',
            'streams': staticmethod(lambda kind, *rest: [{'url': 'https://example.com/v.m3u8', 'title': 'HD'}]),
        })()
        app = create_app([source]).test_client()

        for path in ('/stream/movie/kydra1:1.json', '/stream/series/kydra1:100:1:2.json'):
            streams = app.get(path).json['streams']
            self.assertEqual(len(streams), 2, path)
            # Primeiro: o stream real. Segundo: o apoio ao projeto.
            self.assertEqual(streams[0]['url'], 'https://example.com/v.m3u8', path)
            self.assertEqual(streams[1]['externalUrl'], 'https://discord.gg/yZqpxb8X3J', path)
            # Nunca `url`: o protocolo trataria o Discord como vídeo a dar play.
            self.assertNotIn('url', streams[1], path)
            self.assertEqual(streams[1]['name'], '💛 Apoie o projeto', path)
            self.assertIn('Discord', streams[1]['title'], path)

    @patch('app.routes.metadata.lookup', return_value={'name': 'Teste'})
    def test_support_entry_is_second_in_imdb_list(self, lookup):
        class MetadataSource:
            prefix = 'tt'
            def streams_for_imdb(self, kind, item, season, episode):
                return [{'url': 'https://example.com/ep.mp4', 'title': '1080p'}]

        streams = create_app([MetadataSource()]).test_client().get(
            '/stream/series/tt1234567:1:2.json').json['streams']
        self.assertEqual(streams[0]['url'], 'https://example.com/ep.mp4')
        self.assertEqual(streams[1]['externalUrl'], 'https://discord.gg/yZqpxb8X3J')
        self.assertNotIn('url', streams[1])

    def test_support_entry_sits_after_the_first_source_when_several_answer(self):
        class First:
            prefix = None
            display_name = 'Fonte A'
            def streams_for_id(self, kind, identifier):
                return [{'url': 'https://example.com/a.mp4'}]

        class Second:
            prefix = None
            display_name = 'Fonte B'
            def streams_for_id(self, kind, identifier):
                return [{'url': 'https://example.com/b.mp4'}]

        streams = create_app([First(), Second()]).test_client().get(
            '/stream/movie/tt0111161.json').json['streams']
        self.assertEqual([s.get('url') or s.get('externalUrl') for s in streams],
                         ['https://example.com/a.mp4',
                          'https://discord.gg/yZqpxb8X3J',
                          'https://example.com/b.mp4'])
        self.assertNotIn('url', streams[1])

    def test_empty_lists_stay_empty(self):
        source = type('Source', (), {
            'prefix': 'kydra9',
            'streams': staticmethod(lambda kind, *rest: []),
        })()
        app = create_app([source]).test_client()
        self.assertEqual(app.get('/stream/movie/kydra9:9.json').json['streams'], [])
        self.assertEqual(app.get('/stream/tv/kydra9:9.json').json['streams'], [])

    def test_support_entry_does_not_mutate_shared_state(self):
        source = type('Source', (), {
            'prefix': 'kydra1',
            'streams': staticmethod(lambda kind, *rest: [{'url': 'https://example.com/v.m3u8'}]),
        })()
        app = create_app([source]).test_client()
        first = app.get('/stream/movie/kydra1:1.json').json['streams']
        second = app.get('/stream/movie/kydra1:1.json').json['streams']
        self.assertEqual(len(first), 2)
        self.assertEqual(len(second), 2)
        self.assertIsNot(first[1], second[1])


if __name__ == '__main__':
    unittest.main()
