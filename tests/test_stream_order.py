"""A lista de reprodução prioriza dublado e qualidade, sem fonte privilegiada."""
import unittest

from app import create_app
from app.services.stream_format import _quality_rank, prioritize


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
    def test_dubbed_and_quality_beat_source_position(self):
        streams = create_app([FonteA(), FonteB()]).test_client().get(
            '/stream/movie/tt0111161.json').json['streams']
        # Dublado antes do legendado; maior qualidade primeiro dentro do grupo;
        # o apoio continua em segundo; a Fonte A (1ª no registro) fica por último.
        self.assertEqual([s.get('url') or s.get('externalUrl') for s in streams], [
            'https://example.com/b-1080-dub.mp4',
            'https://discord.gg/yZqpxb8X3J',
            'https://example.com/b-480-dub.mp4',
            'https://example.com/a-4k-leg.mp4',
        ])

    def test_neutral_sits_between_dubbed_and_subtitled(self):
        rows = [
            {'url': 'https://example.com/leg.mp4', 'title': 'Legendado · 1080p'},
            {'url': 'https://example.com/sim.mp4', 'title': 'HD'},
            {'url': 'https://example.com/dub.mp4', 'title': 'Dublado · 720p'},
        ]
        ordered = [item['url'] for item in prioritize(
            [{'url': row['url'], 'title': f"✨ A melhor addon\n📺 {row['title']}"} for row in rows])]
        self.assertEqual(ordered, [
            'https://example.com/dub.mp4',
            'https://example.com/sim.mp4',
            'https://example.com/leg.mp4',
        ])

    def test_quality_order_within_the_same_audio(self):
        titles = ['Dublado · 480p', 'Dublado · Full HD', 'Dublado · 4K',
                  'Dublado · 720p', 'Dublado · 1080p']
        ordered = [prioritize([{'title': t} for t in titles])[i]['title']
                   for i in range(len(titles))]
        self.assertEqual(ordered, ['Dublado · 4K', 'Dublado · Full HD',
                                   'Dublado · 1080p', 'Dublado · 720p',
                                   'Dublado · 480p'])

    def test_ties_keep_arrival_order(self):
        rows = [{'url': f'https://example.com/{name}.mp4', 'title': 'Dublado · 1080p'}
                for name in ('primeiro', 'segundo', 'terceiro')]
        ordered = [item['url'] for item in prioritize(rows)]
        self.assertEqual(ordered, [row['url'] for row in rows])

    def test_quality_rank_recognizes_source_labels(self):
        self.assertEqual(_quality_rank('4K'), 7)
        self.assertEqual(_quality_rank('Legendado · 4K HDR'), 7)
        self.assertEqual(_quality_rank('1080p'), 5)
        self.assertEqual(_quality_rank('Dublado · Full HD · Fonte 2'), 5)
        self.assertEqual(_quality_rank('HD'), 3)
        self.assertEqual(_quality_rank('Qualidade não informada'), 0)
        self.assertEqual(_quality_rank(''), 0)

    def test_live_channels_keep_their_order(self):
        # TV ao vivo não passa pela ordenação de dublagem/qualidade.
        source = type('Live', (), {
            'prefix': 'kydratv',
            'supports_tv': True,
            'streams': staticmethod(lambda kind, *rest: [
                {'url': '/hls/um.m3u8', 'title': 'Canal Um', '_relative': True},
                {'url': '/hls/dois.m3u8', 'title': 'Canal Dois HD', '_relative': True},
            ]),
        })()
        streams = create_app([source]).test_client().get(
            '/stream/tv/kydratv:x.json').json['streams']
        self.assertEqual([s['title'] for s in streams], [
            '🟢 Ao vivo\n📺 Canal Um',
            '❤️ Apoie o projeto\n💬 Entre no nosso Discord',
            '🟢 Ao vivo\n📺 Canal Dois HD',
        ])


if __name__ == '__main__':
    unittest.main()
