import json
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

from app.providers.poseidon.overlay import EpisodeOverlay


class OverlayTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp(prefix='poseidon-overlay-')
        self.path = os.path.join(self.directory, 'cache.sqlite3')

    def tearDown(self):
        shutil.rmtree(self.directory, ignore_errors=True)

    def _overlay(self, **options):
        options.setdefault('path', self.path)
        overlay = EpisodeOverlay(**options)
        self.addCleanup(overlay.close)
        return overlay

    def test_memory_answer_survives_without_disk(self):
        overlay = self._overlay(persistent=False)
        overlay.put('123', {'kind': 'movie', 'name': 'Filme'})
        self.assertEqual(overlay.get('123')['name'], 'Filme')
        self.assertFalse(os.path.exists(self.path))
        self.assertEqual(overlay.stats()['memory_entries'], 1)

    def test_persistent_overlay_survives_a_new_instance(self):
        first = self._overlay(persistent=True)
        first.put('150944', {'kind': 'series', 'name': 'Serie', 'season': 2})
        first.close()
        second = self._overlay(persistent=True)
        self.assertEqual(second.get('150944')['season'], 2)
        self.assertTrue(second.stats()['persistent'])

    def test_expired_entries_are_evicted_before_use(self):
        now = {'value': 1_000.0}
        overlay = self._overlay(ttl=10, persistent=True,
                                clock=lambda: now['value'])
        overlay.put('1', {'kind': 'movie', 'name': 'Antigo'})
        now['value'] += 11
        self.assertIsNone(overlay.get('1'))
        now['value'] += 11
        self.assertIsNone(overlay.get('1'))

    def test_put_videos_preserves_previous_metadata(self):
        overlay = self._overlay(persistent=False)
        overlay.put('9', {'kind': 'series', 'name': 'Serie', 'season': 1})
        overlay.put_videos('9', [{'episode': 1, 'name': 'Episódio 1'}])
        record = overlay.get('9')
        self.assertEqual(record['name'], 'Serie')
        self.assertEqual(record['videos'], [{'episode': 1, 'name': 'Episódio 1'}])
        overlay.put_videos('9', [])
        self.assertEqual(overlay.get('9')['videos'], record['videos'])

    def test_only_serializable_payloads_are_stored(self):
        overlay = self._overlay(persistent=False)
        overlay.put('5', 'texto')
        self.assertIsNone(overlay.get('5'))

    def test_a_broken_database_degrades_instead_of_raising(self):
        with patch('app.providers.poseidon.overlay.sqlite3.connect',
                   side_effect=OSError('sem disco')):
            overlay = self._overlay(persistent=True)
            overlay.put('7', {'kind': 'movie', 'name': 'Filme'})
            # O disco falhou, mas o processo continua servindo da memória e o
            # status reporta a degradação em vez de derrubar a rota.
            self.assertEqual(overlay.get('7')['name'], 'Filme')
            self.assertTrue(overlay.stats()['degraded'])
            overlay._memory.clear()
            self.assertIsNone(overlay.get('7'))

    def test_disk_is_only_enabled_through_the_addon_flag(self):
        with patch.dict(os.environ, {'KYDRA_DISK_CACHE': '0'}):
            self.assertFalse(EpisodeOverlay().persistent)
        with patch.dict(os.environ, {'KYDRA_DISK_CACHE': '1'}):
            self.assertTrue(EpisodeOverlay(path=self.path).persistent)


if __name__ == '__main__':
    unittest.main()
