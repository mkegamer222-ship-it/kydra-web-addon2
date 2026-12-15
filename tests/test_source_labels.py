import unittest

from app import create_app


class SourceLabelsTest(unittest.TestCase):
    def test_injected_sources_keep_their_configured_display_names(self):
        class Source:
            prefix = None

            def __init__(self, display_name, url):
                self.display_name = display_name
                self.url = url

            def streams_for_id(self, kind, identifier):
                return [{'url': self.url, 'title': 'HD'}]

        sources = [
            Source('Fonte A', 'https://example.com/a.mp4'),
            Source('Fonte B', 'https://example.com/b.mp4'),
        ]
        client = create_app(sources).test_client()
        streams = client.get('/stream/movie/tt1234567.json').json['streams']
        names = [stream['name'] for stream in streams]
        self.assertIn('🎬 Kydra Web · Fonte A', names)
        self.assertIn('🎬 Kydra Web · Fonte B', names)
        self.assertEqual(names.count('💛 Apoie o projeto'), 1)

        page = client.get('/').get_data(as_text=True)
        self.assertIn('Fonte A · Fonte B', page)
        self.assertNotIn('_source', str(streams))


if __name__ == '__main__':
    unittest.main()
