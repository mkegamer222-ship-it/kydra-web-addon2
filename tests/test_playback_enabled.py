"""A reprodução não pode ser bloqueada por variáveis de pausa legadas."""
import os
import unittest
from unittest.mock import patch

from app import create_app


class Source:
    prefix = 'fake'
    display_name = 'Fonte de teste'

    def streams(self, kind, resid, season=None, episode=None):
        return [{'url': 'https://example.com/video.m3u8', 'title': 'HD'}]


class PlaybackEnabledTest(unittest.TestCase):
    def test_legacy_pause_environment_does_not_block_streams(self):
        for value in ('1', 'true', 'yes', 'on'):
            with self.subTest(value=value), patch.dict(os.environ, {'KYDRA_PLAYBACK_PAUSED': value}):
                app = create_app([Source()])
                self.assertNotIn('PLAYBACK_PAUSED', app.config)
                streams = app.test_client().get('/stream/movie/fake:123.json').json['streams']
                self.assertEqual(streams[0]['url'], 'https://example.com/video.m3u8')

    def test_home_and_status_no_longer_report_a_playback_pause(self):
        client = create_app([Source()]).test_client()
        page = client.get('/').get_data(as_text=True)
        status = client.get('/status.json').json
        self.assertIn('Online <span class="status-detail">/ Respondendo agora</span>', page)
        self.assertNotIn('pausad', page.lower())
        self.assertNotIn('playback_paused', status)


if __name__ == '__main__':
    unittest.main()
