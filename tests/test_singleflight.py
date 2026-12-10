import threading
import unittest
from unittest.mock import patch

from app import create_app
from app.services.executor import BoundedExecutor


class SharedExecutorTest(unittest.TestCase):
    def test_shares_running_task_without_caching_result_or_sharing_cancellation(self):
        pool = BoundedExecutor(workers=1, capacity=1)
        started, release = threading.Event(), threading.Event()
        calls = []
        def work():
            calls.append(1)
            started.set()
            release.wait(2)
            return len(calls)
        first = pool.submit_shared(('movie', 1), work)
        self.assertTrue(started.wait(1))
        second = pool.submit_shared(('movie', 1), work)
        self.assertIsNotNone(second)  # compartilha mesmo quando a capacidade está cheia
        self.assertIsNone(pool.submit_shared(('movie', 2), work))
        self.assertTrue(first.cancel())
        release.set()
        self.assertEqual(second.result(timeout=2), 1)
        self.assertEqual(pool.submit_shared(('movie', 1), work).result(timeout=2), 2)
        self.assertEqual(len(calls), 2)

    def test_cancels_abandoned_queued_work_without_affecting_other_tasks(self):
        pool = BoundedExecutor(workers=1, capacity=2)
        started, release = threading.Event(), threading.Event()
        ran = []
        def block():
            started.set()
            release.wait(2)
        running = pool.submit(block)
        self.assertTrue(started.wait(1))
        first = pool.submit_shared('queued', lambda: ran.append(1))
        second = pool.submit_shared('queued', lambda: ran.append(1))
        self.assertTrue(first.cancel())
        self.assertIsNone(pool.submit(lambda: None))
        self.assertTrue(second.cancel())
        replacement = pool.submit(lambda: 42)
        self.assertIsNotNone(replacement)
        release.set()
        running.result(timeout=2)
        self.assertEqual(replacement.result(timeout=2), 42)
        self.assertEqual(ran, [])

    def test_exception_is_shared_but_not_cached(self):
        pool = BoundedExecutor(workers=1, capacity=1)
        started, release = threading.Event(), threading.Event()
        def fail():
            started.set()
            release.wait(2)
            raise ValueError('falha')
        first = pool.submit_shared('key', fail)
        self.assertTrue(started.wait(1))
        second = pool.submit_shared('key', fail)
        release.set()
        for future in (first, second):
            with self.assertRaises(ValueError):
                future.result(timeout=2)
        self.assertEqual(pool.submit_shared('key', lambda: 'ok').result(timeout=2), 'ok')


class SharedRouteTest(unittest.TestCase):
    def test_simultaneous_stream_requests_share_only_inflight_work(self):
        started, release, joined = threading.Event(), threading.Event(), threading.Event()
        calls, results, errors = [], [], []
        class Source:
            prefix = None
            display_name = 'Teste'
            def streams_for_id(self, kind, identifier):
                calls.append((kind, identifier))
                started.set()
                release.wait(3)
                return [{'url': f'https://example.com/{len(calls)}'}]
        app = create_app([Source()])
        pool = app.extensions['source_executor']
        original = pool.submit_shared
        count = []
        def submit(*args):
            future = original(*args)
            count.append(1)
            if len(count) == 2:
                joined.set()
            return future
        def request():
            try:
                results.append(app.test_client().get('/stream/movie/tt123.json').json['streams'])
            except Exception as exc:
                errors.append(exc)
        with patch.object(pool, 'submit_shared', side_effect=submit):
            first = threading.Thread(target=request)
            second = threading.Thread(target=request)
            try:
                first.start()
                self.assertTrue(started.wait(1))
                second.start()
                self.assertTrue(joined.wait(1))
            finally:
                release.set()
                first.join(3)
                if second.ident is not None:
                    second.join(3)
        self.assertFalse(errors)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0][0]['url'], results[1][0]['url'])
        # Depois de concluído, uma nova consulta busca URLs atuais de novo.
        later = app.test_client().get('/stream/movie/tt123.json').json['streams']
        self.assertEqual(len(calls), 2)
        self.assertEqual(later[0]['url'], 'https://example.com/2')


if __name__ == '__main__':
    unittest.main()
