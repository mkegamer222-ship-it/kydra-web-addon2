"""Cache em disco: busca e metadados sobrevivem a reinícios do processo."""
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

from app import create_app
from app.services.cache import BoundedCache
from app.services.diskcache import DiskCache, disk_cache_enabled


class DiskCacheTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, 'kydra.sqlite3')

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_new_memory_layer_serves_from_disk(self):
        calls = []

        def loader():
            calls.append(1)
            return {'name': 'Matrix', 'id': 'tt0133093'}

        first = BoundedCache(ttl=30, disk=DiskCache(path=self.path), disk_ns='metadata')
        self.assertEqual(first.get(('movie', 'tt0133093'), loader), {'name': 'Matrix', 'id': 'tt0133093'})
        self.assertEqual(len(calls), 1)

        # "Reinício": memória zerada, mesmo arquivo de disco.
        second = BoundedCache(ttl=30, disk=DiskCache(path=self.path), disk_ns='metadata')
        self.assertEqual(second.get(('movie', 'tt0133093'), loader), {'name': 'Matrix', 'id': 'tt0133093'})
        self.assertEqual(len(calls), 1, 'o loader não deve rodar de novo')

    def test_disk_entry_expires(self):
        now = [1000.0]
        disk = DiskCache(path=self.path, clock=lambda: now[0])
        disk.set(('k',), {'v': 1}, ttl=60)
        self.assertEqual(disk.get(('k',)), {'v': 1})
        now[0] += 61
        self.assertIsNone(disk.get(('k',)))

    def test_failures_are_never_persisted(self):
        cache = BoundedCache(ttl=30, disk=DiskCache(path=self.path), disk_ns='x')

        def bad():
            raise RuntimeError('boom')

        with self.assertRaises(RuntimeError):
            cache.get(('k',), bad)
        # Disco vazio: a próxima chamada tenta o loader de novo.
        again = BoundedCache(ttl=30, disk=DiskCache(path=self.path), disk_ns='x')
        self.assertEqual(again.get(('k',), lambda: {'ok': 1}), {'ok': 1})

    def test_none_results_are_not_persisted(self):
        calls = []
        first = BoundedCache(ttl=30, disk=DiskCache(path=self.path), disk_ns='x')
        self.assertIsNone(first.get(('missing',), lambda: (calls.append(1), None)[1]))

        # Null is the disk-cache miss sentinel; don't write negative values as hits.
        second = BoundedCache(ttl=30, disk=DiskCache(path=self.path), disk_ns='x')
        self.assertIsNone(second.get(('missing',), lambda: (calls.append(1), None)[1]))
        self.assertEqual(len(calls), 2)

    def test_corrupt_file_degrades_to_memory(self):
        with open(self.path, 'wb') as handle:
            handle.write(b'isto nao e sqlite')
        disk = DiskCache(path=self.path)
        self.assertIsNone(disk.get(('k',)))      # não levanta
        disk.set(('k',), {'v': 1}, 60)           # não levanta
        cache = BoundedCache(ttl=30, disk=disk, disk_ns='x')
        self.assertEqual(cache.get(('k',), lambda: 'memoria'), 'memoria')

    def test_non_json_values_are_skipped_without_breaking_disk(self):
        disk = DiskCache(path=self.path)
        disk.set(('k',), object(), 60)           # não serializável: ignora
        self.assertIsNone(disk.get(('k',)))
        disk.set(('k',), {'depois': True}, 60)   # disco continua saudável
        self.assertEqual(disk.get(('k',)), {'depois': True})

    def test_env_gate(self):
        with patch.dict(os.environ):
            os.environ.pop('KYDRA_DISK_CACHE', None)
            self.assertFalse(disk_cache_enabled())
            app = create_app([])
            self.assertIsNone(app.extensions['disk_cache'])
            self.assertIsNone(app.extensions['metadata_cache'].disk)

        with patch.dict(os.environ, {'KYDRA_DISK_CACHE': '1',
                                     'KYDRA_DISK_CACHE_PATH': self.path}):
            self.assertTrue(disk_cache_enabled())
            app = create_app([])
            self.assertIsNotNone(app.extensions['disk_cache'])
            self.assertIsNotNone(app.extensions['metadata_cache'].disk)
            self.assertIsNotNone(app.extensions['source_meta_cache'].disk)

    def test_source_meta_survives_a_restart_end_to_end(self):
        calls = []

        class Fonte:
            prefix = 'fake'

            def meta(self, kind, resid):
                calls.append(resid)
                return {'id': f'fake:{resid}', 'type': kind, 'name': 'Série Boa'}

        env = {'KYDRA_DISK_CACHE': '1', 'KYDRA_DISK_CACHE_PATH': self.path}
        with patch.dict(os.environ, env):
            first = create_app([Fonte()]).test_client()
            self.assertEqual(first.get('/meta/movie/fake:12.json').json['meta']['name'],
                             'Série Boa')
            self.assertEqual(len(calls), 1)

            # "Reinício": nova aplicação (memória nova), mesmo disco.
            second = create_app([Fonte()]).test_client()
            self.assertEqual(second.get('/meta/movie/fake:12.json').json['meta']['name'],
                             'Série Boa')
            self.assertEqual(len(calls), 1, 'a meta deve vir do disco')


if __name__ == '__main__':
    unittest.main()
