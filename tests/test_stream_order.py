"""Streams priorizam qualidade; áudio desempata empates."""
import unittest

from app import create_app
from app.services.stream_format import _audio_rank, _quality_rank, format_streams, prioritize


class FonteA:
    """Primeira do registro, mas só entrega legendado."""
    prefix = None
    display_name = 'Fonte A'

    def streams_for_id(self, kind, identifier):
        return [{'url': 'https://example.com/a-4k-leg.mp4', 'title': 'Legendado · 4K'}]


class FonteB:
    prefix = None
    display_name = 'Fonte B'

    def streams_for_id(self, kind, identifier):
        return [
            {'url': 'https://example.com/b-480-dub.mp4', 'title': 'Dublado · 480p'},
            {'url': 'https://example.com/b-1080-dub.mp4', 'title': 'Dublado · 1080p'},
        ]


class StreamOrderTest(unittest.TestCase):
    def test_quality_beats_audio_and_source_position(self):
        streams = create_app([FonteA(), FonteB()]).test_client().get(
            '/stream/movie/tt0111161.json').json['streams']
        # Qualidade primeiro, mesmo que o stream seja legendado;
        # o apoio continua em segundo.
        self.assertEqual([s.get('url') or s.get('externalUrl') for s in streams], [
            'https://example.com/a-4k-leg.mp4',
            'https://discord.gg/yZqpxb8X3J',
            'https://example.com/b-1080-dub.mp4',
            'https://example.com/b-480-dub.mp4',
        ])

    def test_neutral_sits_between_dubbed_and_subtitled(self):
        rows = [
            {'url': 'https://example.com/leg.mp4', 'title': 'Legendado · 1080p'},
            {'url': 'https://example.com/sim.mp4', 'title': '1080p'},
            {'url': 'https://example.com/dub.mp4', 'title': 'Dublado · 1080p'},
        ]
        ordered = [item['url'] for item in prioritize(
            [{'url': row['url'], 'title': f"✨ A melhor addon\n📺 {row['title']}"} for row in rows])]
        self.assertEqual(ordered, [
            'https://example.com/dub.mp4',
            'https://example.com/sim.mp4',
            'https://example.com/leg.mp4',
        ])

    def test_unlabelled_high_quality_is_first_in_stream_response(self):
        class Source:
            prefix = None
            display_name = 'Fonte'
            def streams_for_id(self, kind, identifier):
                return [
                    {'url': 'https://example.com/dub.mp4', 'title': 'Dublado · 720p'},
                    {'url': 'https://example.com/neutral.mp4', 'title': '1080p'},
                ]
        streams = create_app([Source()]).test_client().get(
            '/stream/movie/tt0111161.json').json['streams']
        self.assertEqual(streams[0]['url'], 'https://example.com/neutral.mp4')
        self.assertNotIn('Dublado', streams[0]['title'])
        self.assertNotIn('Legendado', streams[0]['title'])
        self.assertEqual(streams[2]['url'], 'https://example.com/dub.mp4')

    def test_quality_order_within_the_same_audio(self):
        titles = ['Dublado · 480p', 'Dublado · Full HD', 'Dublado · 4K',
                  'Dublado · 720p', 'Dublado · 1080p']
        ordered = [prioritize([{'title': t} for t in titles])[i]['title']
                   for i in range(len(titles))]
        self.assertEqual(ordered, ['Dublado · 4K', 'Dublado · Full HD',
                                   'Dublado · 1080p', 'Dublado · 720p',
                                   'Dublado · 480p'])

    def test_unlabelled_high_quality_beats_lower_quality_and_unknown_quality(self):
        rows = [
            {'url': 'dub', 'title': 'Dublado · 720p'},
            {'url': 'unknown', 'title': 'Dublado'},
            {'url': 'neutral', 'title': '1080p'},
        ]
        self.assertEqual([item['url'] for item in prioritize(rows)],
                         ['neutral', 'dub', 'unknown'])
        self.assertEqual(rows[2]['title'], '1080p')  # não inventa idioma

    def test_ties_keep_arrival_order(self):
        rows = [{'url': f'https://example.com/{name}.mp4', 'title': 'Dublado · 1080p'}
                for name in ('primeiro', 'segundo', 'terceiro')]
        ordered = [item['url'] for item in prioritize(rows)]
        self.assertEqual(ordered, [row['url'] for row in rows])

    def test_dubbed_detection_recognizes_source_variants(self):
        for marker in ('Dublado', 'dublagem', 'DUB', 'DUBL', 'Dubbed', 'Áudio em Português'):
            with self.subTest(marker=marker):
                self.assertEqual(_audio_rank(f'1080p · {marker}'), 0)
                title = format_streams([{
                    'url': 'https://example.com/video.mp4', 'title': f'1080p · {marker}',
                }])[0]['title']
                self.assertIn('Dublado', title)

    def test_format_detects_dubbed_audio_field(self):
        stream = format_streams([{
            'url': 'https://example.com/video.mp4', 'title': '1080p',
            'audioTrack': {'language': 'Dubbed Portuguese'},
        }])[0]
        self.assertIn('Dublado', stream['title'])

    def test_format_normalizes_subtitle_markers_from_sources(self):
        for marker in ('LEG', 'SUB', 'subbed', 'Legendado'):
            with self.subTest(marker=marker):
                stream = format_streams([{
                    'url': 'https://example.com/video.mp4',
                    'title': f'1080p · {marker}',
                }])[0]
                self.assertIn('Legendado', stream['title'])

    def test_format_detects_structured_subtitle_data_and_filename_tags(self):
        for stream in (
            {'url': 'https://example.com/video.mp4', 'title': '1080p', 'subtitles': [{'lang': 'pt'}]},
            {'url': 'https://example.com/video.mp4', 'title': '1080p', 'subtitleLanguage': 'pt-BR'},
            {'url': 'https://example.com/filme.SUB.mkv', 'title': '1080p'},
        ):
            with self.subTest(stream=stream):
                self.assertIn('Legendado', format_streams([stream])[0]['title'])

    def test_ambiguous_sub_abbreviation_requires_tag_boundary(self):
        self.assertEqual(_audio_rank('The Sub Shop · 1080p'), 1)
        self.assertEqual(_audio_rank('1080p · SUB'), 2)
        self.assertEqual(_audio_rank('[LEG] 720p'), 2)

    def test_format_reads_subtitle_marker_from_source_name(self):
        stream = format_streams([{
            'url': 'https://example.com/video.mp4', 'title': '1080p', 'name': 'Filme SUB',
        }])[0]
        self.assertIn('Legendado', stream['title'])

    def test_brand_only_is_not_treated_as_quality(self):
        item = format_streams([{'url': 'https://example.com/video.mp4',
                                'title': 'FastCine Grátis (SSMedia)'}])[0]
        self.assertIn('Qualidade não informada', item['title'])
        self.assertNotIn('FastCine', item['title'])
        self.assertNotIn('SSMedia', item['title'])

    def test_quality_rank_recognizes_source_labels(self):
        self.assertEqual(_quality_rank('4K'), 7)
        self.assertEqual(_quality_rank('Legendado · 4K HDR'), 7)
        self.assertEqual(_quality_rank('1080p'), 5)
        self.assertEqual(_quality_rank('Dublado · Full HD · Fonte 2'), 5)
        self.assertEqual(_quality_rank('HD'), 3)
        self.assertEqual(_quality_rank('Qualidade não informada'), 0)
        self.assertEqual(_quality_rank(''), 0)

    def test_two_http_sources_keep_priority_order_and_best_quality_first(self):
        class RegularSource:
            prefix = None
            display_name = 'Fonte comum'

            def streams_for_id(self, kind, identifier):
                return [{'url': 'https://example.com/regular-720.mp4', 'title': '720p'}]

        class SecondSource:
            prefix = None
            display_name = 'Segunda fonte'
            priority = 30

            def streams_for_id(self, kind, identifier):
                return [{'url': 'https://example.com/second-1080.mp4', 'title': '1080p'}]

        streams = create_app([RegularSource(), SecondSource()]).test_client().get(
            '/stream/movie/tt0111161.json').json['streams']

        playback = [stream for stream in streams if not stream.get('externalUrl')]
        self.assertEqual([stream['name'] for stream in playback], [
            '🎬 Kydra Web · Segunda fonte',
            '🎬 Kydra Web · Fonte comum',
        ])
        self.assertEqual(streams[0]['name'], '🎬 Kydra Web · Segunda fonte')

if __name__ == '__main__':
    unittest.main()
