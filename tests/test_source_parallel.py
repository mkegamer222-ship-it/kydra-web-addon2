import threading
import unittest
from unittest.mock import patch

from app import create_app
from app.services.executor import BoundedExecutor


class SourceParallelTest(unittest.TestCase):
    @patch('app.routes.metadata.lookup', return_value={'name': 'Teste'})
    def test_sources_run_in_parallel_and_results_follow_priority(self, lookup):
        rendezvous = threading.Barrier(3)
        class Source:
            prefix = None
            def __init__(self, label, direct=False): self.display_name, self.direct = label, direct
            def run(self):
                rendezvous.wait(timeout=2)
                return [{'url': 'https://example.com/video', 'title': self.display_name}]
        class MetadataSource(Source):
            def streams_for_imdb(self, *args): return self.run()
        class DirectSource(Source):
            def streams_for_id(self, *args): return self.run()
        app = create_app([MetadataSource('Fonte A'), MetadataSource('Fonte B'), DirectSource('Fonte C')])
        streams = app.test_client().get('/stream/movie/tt123.json').json['streams']
        self.assertEqual([s['name'] for s in streams], ['🎬 Kydra Web · Fonte A', '💛 Apoie o projeto', '🎬 Kydra Web · Fonte B', '🎬 Kydra Web · Fonte C'])
        self.assertEqual(lookup.call_count, 1)

    @patch('app.routes.metadata.lookup', return_value={'name': 'Teste'})
    def test_all_slow_sources_return_within_the_short_collection_window(self, lookup):
        import time
        release = threading.Event()
        class Slow:
            prefix = None
            display_name = 'Slow'
            def streams_for_imdb(self, *args):
                release.wait(2)
                return []
        app = create_app([Slow()])
        try:
            with (patch('app.routes._FIRST_SOURCE_WAIT', 0.05),
                  patch('app.routes._SOURCE_GRACE', 0.05)):
                started = time.monotonic()
                response = app.test_client().get('/stream/movie/tt123.json')
                elapsed = time.monotonic() - started
            self.assertEqual(response.json['streams'], [])
            self.assertLess(elapsed, 0.5)
            lookup.assert_called_once()
        finally:
            release.set()

    def test_default_window_keeps_a_stream_that_resolves_after_four_seconds(self):
        import time

        class SlowButSuccessful:
            prefix = None
            display_name = 'Fonte lenta'

            def streams_for_id(self, *args):
                time.sleep(4.5)
                return [{'url': 'https://example.com/late.m3u8'}]

        app = create_app([SlowButSuccessful()])
        started = time.monotonic()
        streams = app.test_client().get('/stream/movie/tt123.json').json['streams']
        elapsed = time.monotonic() - started

        self.assertTrue(any(row.get('url') == 'https://example.com/late.m3u8'
                            for row in streams))
        self.assertGreaterEqual(elapsed, 4.0)
        self.assertLess(elapsed, 8.0)

    def test_deadline_keeps_fast_results_and_does_not_wait_for_slow_source(self):
        started, release = threading.Event(), threading.Event()
        class Slow:
            prefix = None
            display_name = 'Slow'
            def streams_for_id(self, *args):
                started.set(); release.wait(5); return []
        class Fast:
            prefix = None
            display_name = 'Fast'
            def streams_for_id(self, *args): return [{'url': 'https://example.com/a'}]
        app = create_app([Slow(), Fast()]); app.config['SOURCE_WAIT_SECONDS'] = 0.2
        try:
            result = app.test_client().get('/stream/movie/tt123.json').json['streams']
            self.assertTrue(started.is_set())
            self.assertEqual([s['name'] for s in result], ['🎬 Kydra Web · Fast', '💛 Apoie o projeto'])
        finally:
            release.set()

    def test_secondary_completing_after_preferred_is_included(self):
        import time
        class Preferred:
            prefix = None
            def streams_for_id(self, *args): return [{'url': 'https://example.com/a'}]
        class Secondary:
            prefix = None
            priority = 30
            def streams_for_id(self, *args):
                time.sleep(0.05)
                return [{'url': 'https://example.com/b'}]
        app = create_app([Preferred(), Secondary()])
        streams = app.test_client().get('/stream/movie/tt123.json').json['streams']
        self.assertEqual([s.get('url') for s in streams if s.get('url')],
                         ['https://example.com/a', 'https://example.com/b'])
        self.assertEqual(app.config['SECONDARY_WAIT_SECONDS'], app.config['SOURCE_WAIT_SECONDS'])

    def test_secondary_does_not_delay_preferred_results(self):
        started, release = threading.Event(), threading.Event()
        class Preferred:
            prefix = None
            display_name = 'Fonte A'
            def streams_for_id(self, *args): return [{'url': 'https://example.com/a'}]
        class Secondary:
            prefix = None
            priority = 30
            display_name = 'Fonte B'
            def streams_for_id(self, *args):
                started.set(); release.wait(5); return [{'url': 'https://example.com/b'}]
        app = create_app([Preferred(), Secondary()])
        app.config.update(SOURCE_WAIT_SECONDS=2, SECONDARY_WAIT_SECONDS=0.2)
        try:
            streams = app.test_client().get('/stream/movie/tt123.json').json['streams']
            self.assertTrue(started.is_set())
            self.assertEqual([s['name'] for s in streams], ['🎬 Kydra Web · Fonte A', '💛 Apoie o projeto'])
        finally:
            release.set()

    def test_secondary_saturation_leaves_priority_capacity(self):
        lock, release, first_started = threading.Lock(), threading.Event(), threading.Event()
        count = []
        class Preferred:
            prefix = None
            display_name = 'Fonte A'
            def streams_for_id(self, *args): return [{'url': 'https://example.com/a'}]
        class Secondary:
            prefix = None
            priority = 30
            display_name = 'Fonte B'
            def streams_for_id(self, *args):
                with lock:
                    count.append(1)
                    first_started.set()
                release.wait(3)
                return []
        app = create_app([Preferred(), Secondary()])
        app.config.update(SOURCE_WAIT_SECONDS=1, SECONDARY_WAIT_SECONDS=0.1)
        threads = [threading.Thread(target=lambda identifier=identifier: app.test_client().get(
            f'/stream/movie/{identifier}.json')) for identifier in ('tt123', 'tt124')]
        try:
            for thread in threads: thread.start()
            self.assertTrue(first_started.wait(2))
            streams = app.test_client().get('/stream/movie/tt123.json').json['streams']
            self.assertEqual([s['name'] for s in streams], ['🎬 Kydra Web · Fonte A', '💛 Apoie o projeto'])
            # Só uma chamada secundária fica ativa; a capacidade da fonte prioritária permanece livre.
            self.assertEqual(len(count), 1)
        finally:
            release.set()
            for thread in threads: thread.join(2)

    def test_slow_metadata_does_not_block_direct_stream_past_deadline(self):
        started, release = threading.Event(), threading.Event()
        class MetadataSource:
            prefix = None
            def streams_for_imdb(self, *args): return []
        class DirectSource:
            prefix = None
            display_name = 'Direta'
            def streams_for_id(self, *args): return [{'url': 'https://example.com/a'}]
        def slow_metadata(*args):
            started.set()
            release.wait(3)
            return {'name': 'Teste'}
        app = create_app([MetadataSource(), DirectSource()])
        app.config.update(SOURCE_WAIT_SECONDS=0.2, METADATA_WAIT_SECONDS=0.2)
        try:
            with patch('app.routes.metadata.lookup', side_effect=slow_metadata):
                streams = app.test_client().get('/stream/movie/tt123.json').json['streams']
                self.assertTrue(started.is_set())
                self.assertEqual([s['name'] for s in streams], ['🎬 Kydra Web · Direta', '💛 Apoie o projeto'])
        finally:
            release.set()

    def test_executor_capacity_and_release(self):
        pool = BoundedExecutor(workers=1, capacity=1)
        started, release = threading.Event(), threading.Event()
        def work(): started.set(); release.wait(2)
        future = pool.submit(work); self.assertTrue(started.wait(1))
        self.assertIsNone(pool.submit(lambda: None))
        release.set(); future.result(timeout=2)
        self.assertEqual(pool.submit(lambda: 2).result(timeout=2), 2)
