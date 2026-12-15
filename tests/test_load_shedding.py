"""Proteção contra sobrecarga: admissão, corte de carga e degradação graciosa.

Cobre o que impede o backend de cair ou ficar extremamente lento quando a
procura passa da capacidade do plano: portões com fila limitada, respostas de
cache que não gastam permissão, camada obsoleta quando a origem falha, portão de
uma vaga para fontes que se serializam e orçamento total de tempo nas chamadas HTTP.
"""
import os
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

from app import create_app
from app.services.admission import Admission, Gate, SerialGate
from app.services.cache import BoundedCache
from app.services.diskcache import DiskCache
from app.services.executor import BoundedExecutor
from app.services.http import _hop_timeout, _total_budget, open_request


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class MetaSource:
    prefix = 'fake'
    display_name = 'Fonte'

    def __init__(self):
        self.calls = 0

    def meta(self, kind, identifier):
        self.calls += 1
        return {'id': f'fake:{identifier}', 'type': kind, 'name': 'Título'}

    def streams_for_id(self, kind, identifier):
        return [{'url': 'https://example.com/a.mp4', 'title': '1080p'}]


class GateTest(unittest.TestCase):
    def test_bounded_wait_absorbs_a_short_burst(self):
        clock = FakeClock()
        gate = Gate(threading.BoundedSemaphore(1), 'heavy', 1, wait=5, clock=clock)
        self.assertTrue(gate.acquire(0))

        def free():
            time.sleep(0.15)
            gate.release()
        threading.Thread(target=free, daemon=True).start()
        self.assertTrue(gate.acquire(), 'a vaga que libera em seguida é aproveitada')
        gate.release()
        self.assertEqual(gate.snapshot()['admitted'], 2)

    def test_waiting_queue_is_bounded(self):
        gate = Gate(threading.BoundedSemaphore(1), 'heavy', 1, wait=5, max_waiters=1)
        self.assertTrue(gate.acquire(0))
        timings = []

        def waiter():
            started = time.monotonic()
            taken = gate.acquire(1.0)
            timings.append((time.monotonic() - started, taken))
        threads = [threading.Thread(target=waiter) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(4)
        # Um espera a vaga (teto de 1 esperador); o outro é recusado na hora em
        # vez de prender uma thread WSGI numa fila que não anda.
        self.assertEqual(len(timings), 2)
        self.assertLess(min(item[0] for item in timings), 0.2, 'acima do teto: recusa imediata')
        self.assertGreater(max(item[0] for item in timings), 0.9, 'dentro do teto: espera a vaga')
        self.assertFalse(any(taken for _, taken in timings))
        self.assertEqual(gate.snapshot()['waiting'], 0)
        gate.release()

    def test_adaptive_wait_shrinks_when_the_process_is_already_slow(self):
        admission = Admission(slow_seconds=1.0)
        gate = Gate(threading.BoundedSemaphore(2), 'heavy', 2, wait=0.25, saturated_wait=0.05)
        admission.register(gate)
        self.assertAlmostEqual(admission.wait_for(gate), 0.25)
        admission.observe(3.0)
        self.assertAlmostEqual(admission.wait_for(gate), 0.05,
                               msg='processo lento: cortar na hora, não fazer fila')

    def test_global_limit_tightens_only_under_saturation(self):
        admission = Admission(slow_seconds=1.0)
        self.assertEqual(admission.global_limit(900, 240), 900)
        gate = Gate(threading.BoundedSemaphore(1), 'heavy', 1)
        admission.register(gate)
        self.assertTrue(gate.acquire(0))
        self.assertTrue(admission.saturated)
        self.assertEqual(admission.global_limit(900, 240), 240)
        gate.release()
        self.assertEqual(admission.global_limit(900, 240), 900)

    def test_serial_gate_lets_one_call_through_and_sheds_the_rest(self):
        gate = SerialGate('fonte', wait=0.05)
        self.assertTrue(gate.enter())
        self.assertFalse(gate.enter(), 'fonte serializada: uma chamada por vez')
        self.assertEqual(gate.snapshot()['busy_skips'], 1)
        gate.leave()
        self.assertTrue(gate.enter())


class CacheFirstAdmissionTest(unittest.TestCase):
    def setUp(self):
        self.source = MetaSource()
        self.app = create_app([self.source])
        self.client = self.app.test_client()

    def exhaust(self, cleanup=True):
        gate = self.app.extensions['admission'].gate('heavy')
        held = 0
        while gate.acquire(0):
            held += 1
        if cleanup:
            self.addCleanup(lambda: [gate.release() for _ in range(held)])
        return gate, held

    def test_cached_answer_is_served_without_spending_a_permit(self):
        self.assertEqual(self.client.get('/meta/movie/fake:1.json').status_code, 200)
        gate = self.app.extensions['admission'].gate('heavy')
        self.exhaust()
        admitted_before = gate.snapshot()['admitted']

        cached = self.client.get('/meta/movie/fake:1.json')
        self.assertEqual(cached.status_code, 200, 'resposta pronta não pode ser recusada')
        self.assertEqual(cached.json['meta']['name'], 'Título')
        self.assertEqual(gate.snapshot()['admitted'], admitted_before,
                         'acerto de cache não consome permissão')

        cold = self.client.get('/meta/movie/fake:2.json')
        self.assertEqual(cold.status_code, 503, 'quem iria à rede é cortado')
        self.assertEqual(cold.headers['Retry-After'], '2')
        self.assertEqual(self.client.get('/health').status_code, 200)

    def test_every_permit_is_returned_after_a_burst(self):
        gate, held = self.exhaust(cleanup=False)
        try:
            for index in range(5):
                self.client.get(f'/meta/movie/fake:{index}.json')
        finally:
            for _ in range(held):
                gate.release()
        semaphore = self.app.extensions['heavy_gate']
        available = 0
        while semaphore.acquire(blocking=False):
            available += 1
        for _ in range(available):
            semaphore.release()
        self.assertEqual(available, self.app.config['HEAVY_PERMITS'],
                         'nenhuma permissão pode vazar sob recusas')
        self.assertEqual(gate.snapshot()['in_flight'], 0)


class StaleCacheTest(unittest.TestCase):
    def test_stale_value_is_served_when_the_source_fails(self):
        clock = FakeClock()
        cache = BoundedCache(ttl=10, capacity=8, clock=clock, stale_ttl=600)
        self.assertEqual(cache.get('k', lambda: {'v': 1}), {'v': 1})
        clock.advance(11)

        def offline():
            raise OSError('origem fora do ar')
        # Dado velho vale mais que erro: a queda do upstream não vira queda do addon.
        self.assertEqual(cache.get('k', offline), {'v': 1})
        self.assertEqual(cache.stats()['stale_served'], 1)
        self.assertEqual(cache.get('k', lambda: {'v': 2}), {'v': 2}, 'volta a atualizar')

    def test_stale_window_expires(self):
        clock = FakeClock()
        cache = BoundedCache(ttl=10, capacity=8, clock=clock, stale_ttl=30)
        cache.get('k', lambda: {'v': 1})
        clock.advance(11)
        clock.advance(31)

        def offline():
            raise OSError('origem fora do ar')
        with self.assertRaises(OSError):
            cache.get('k', offline)

    def test_waiting_request_falls_back_to_stale_when_the_leader_stalls(self):
        cache = BoundedCache(ttl=10, capacity=8, wait=0.1, stale_ttl=600)
        cache.get('k', lambda: {'v': 1})
        cache._items['k'] = (cache.clock() - 1, {'v': 1})  # força expiração
        started, release = threading.Event(), threading.Event()

        def slow_leader():
            started.set()
            release.wait(3)
            return {'v': 2}
        leader = threading.Thread(target=lambda: cache.get('k', slow_leader))
        leader.start()
        self.assertTrue(started.wait(1))
        try:
            self.assertEqual(cache.get('k', slow_leader), {'v': 1},
                             'quem esperava o líder recebe a última versão conhecida')
        finally:
            release.set()
            leader.join(3)

    def test_disabled_by_default(self):
        clock = FakeClock()
        cache = BoundedCache(ttl=10, capacity=8, clock=clock)
        cache.get('k', lambda: {'v': 1})
        clock.advance(11)

        def offline():
            raise OSError('origem fora do ar')
        with self.assertRaises(OSError):
            cache.get('k', offline)


class SerialSourceTest(unittest.TestCase):
    def test_locked_source_does_not_hold_workers_waiting_for_its_lock(self):
        entered, release = threading.Event(), threading.Event()

        class Serial:
            prefix = None
            display_name = 'Serial'
            serialized = True

            def streams_for_id(self, kind, identifier):
                entered.set()
                release.wait(4)
                return [{'url': 'https://example.com/serial.mp4'}]

        class Fast:
            prefix = None
            display_name = 'Rápida'

            def streams_for_id(self, kind, identifier):
                return [{'url': 'https://example.com/fast.mp4', 'title': '1080p'}]

        app = create_app([Serial(), Fast()])
        app.config['SOURCE_WAIT_SECONDS'] = 3
        client = app.test_client()
        self.assertIn('Serial#0', app.extensions['serial_gates'])

        first = []
        thread = threading.Thread(
            target=lambda: first.append(client.get('/stream/movie/tt1.json').json['streams']))
        thread.start()
        self.assertTrue(entered.wait(2))
        try:
            started = time.monotonic()
            streams = client.get('/stream/movie/tt2.json').json['streams']
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 1.5, 'a segunda requisição não espera o lock da fonte')
            self.assertEqual([stream['name'] for stream in streams],
                             ['🎬 Kydra Web · Rápida', '💛 Apoie o projeto'])
            gate = app.extensions['serial_gates']['Serial#0'].snapshot()
            self.assertEqual(gate['in_flight'], 1)
            self.assertGreaterEqual(gate['busy_skips'], 1)
        finally:
            release.set()
            thread.join(6)
        self.assertEqual(len(first), 1)
        self.assertEqual(app.extensions['serial_gates']['Serial#0'].snapshot()['in_flight'], 0)

    def test_serial_gate_is_not_created_for_stateless_sources(self):
        app = create_app([MetaSource()])
        self.assertEqual(app.extensions['serial_gates'], {})


class ExecutorWaitTest(unittest.TestCase):
    def test_bounded_wait_absorbs_a_burst_and_then_refuses(self):
        pool = BoundedExecutor(workers=1, capacity=1, wait=1.0, name='teste')
        started, release = threading.Event(), threading.Event()

        def work():
            started.set()
            release.wait(3)
            return 1
        first = pool.submit(work)
        self.assertTrue(started.wait(1))

        def free():
            time.sleep(0.2)
            release.set()
        threading.Thread(target=free, daemon=True).start()
        second = pool.submit(lambda: 2)
        self.assertIsNotNone(second, 'vaga que libera em 200 ms não descarta trabalho')
        self.assertEqual(second.result(timeout=3), 2)
        self.assertEqual(first.result(timeout=3), 1)

        blocking = pool.submit(lambda: (time.sleep(2.0), 3)[1])
        self.assertIsNotNone(blocking)
        started_at = time.monotonic()
        self.assertIsNone(pool.submit(lambda: 4), 'capacidade cheia: recusa imediata')
        self.assertLess(time.monotonic() - started_at, 1.5,
                        'a espera é limitada pelo wait do pool, não pela tarefa')
        self.assertEqual(pool.stats()['rejected'], 1)
        blocking.result(timeout=4)

    def test_default_wait_refuses_immediately(self):
        pool = BoundedExecutor(workers=1, capacity=1, name='teste')
        started, release = threading.Event(), threading.Event()

        def work():
            started.set()
            release.wait(3)
        future = pool.submit(work)
        self.assertTrue(started.wait(1))
        try:
            begin = time.monotonic()
            self.assertIsNone(pool.submit(lambda: None))
            self.assertLess(time.monotonic() - begin, 0.2)
        finally:
            release.set()
            future.result(timeout=3)


class HttpBudgetTest(unittest.TestCase):
    def test_total_budget_caps_the_whole_redirect_chain(self):
        self.assertLessEqual(_total_budget(12, None), 30.0)
        self.assertEqual(_total_budget(12, 5), 5.0)
        self.assertEqual(_hop_timeout(12, 3), 3, 'o resto do orçamento limita o salto')
        self.assertEqual(_hop_timeout(2, 30), 2)

    def test_slow_redirect_chain_is_cut_before_the_worker_timeout(self):
        class RedirectHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                time.sleep(0.3)
                self.send_response(302)
                self.send_header('Location', '/again')
                self.send_header('Content-Length', '0')
                self.end_headers()

            def log_message(self, *args):
                pass

        from urllib.request import Request
        server = HTTPServer(('127.0.0.1', 0), RedirectHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f'http://127.0.0.1:{server.server_address[1]}/'
            started = time.monotonic()
            with self.assertRaises(OSError):
                open_request(Request(url), timeout=5, total_timeout=0.7)
            elapsed = time.monotonic() - started
            # Sem orçamento total, 5 saltos de 5 s passariam do timeout do
            # gunicorn (60 s) e o worker seria morto com tudo o que estava em curso.
            self.assertLess(elapsed, 2.5)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(3)


class StatusEndpointTest(unittest.TestCase):
    def test_status_reports_pressure_without_using_the_gates(self):
        app = create_app([MetaSource()])
        client = app.test_client()
        gate = app.extensions['admission'].gate('heavy')
        held = 0
        while gate.acquire(0):
            held += 1
        try:
            response = client.get('/status.json')
            self.assertEqual(response.status_code, 200)
            payload = response.json
            self.assertTrue(payload['saturated'])
            self.assertEqual(payload['gates']['heavy']['capacity'], app.config['HEAVY_PERMITS'])
            self.assertEqual(payload['gates']['heavy']['in_flight'], held)
            self.assertIn('source_executor', payload['pools'])
            self.assertIn('metadata_cache', payload['caches'])
            self.assertEqual(payload['disk_cache'], {'enabled': False})
            self.assertGreater(payload['process']['threads'], 0)
        finally:
            for _ in range(held):
                gate.release()

    def test_status_can_be_turned_off(self):
        with patch.dict(os.environ, {'KYDRA_STATUS': '0'}):
            app = create_app([])
        self.assertEqual(app.test_client().get('/status.json').status_code, 404)

    def test_status_is_rate_limited_but_not_gated(self):
        app = create_app([])
        app.config['STATUS_RATE_LIMIT'] = 2
        client = app.test_client()
        self.assertEqual(client.get('/status.json').status_code, 200)
        self.assertEqual(client.get('/status.json').status_code, 200)
        self.assertEqual(client.get('/status.json').status_code, 429)


class ResponseCacheTest(unittest.TestCase):
    def test_home_and_manifest_are_rendered_once(self):
        from flask import render_template
        app = create_app([MetaSource()])
        client = app.test_client()
        with patch('app.routes.render_template', wraps=render_template) as rendered:
            for _ in range(3):
                self.assertEqual(client.get('/').status_code, 200)
            self.assertEqual(rendered.call_count, 1)
        for _ in range(3):
            manifest = client.get('/manifest.json')
        self.assertEqual(manifest.status_code, 200)
        self.assertEqual(manifest.headers['Cache-Control'], 'public, max-age=300')
        self.assertEqual(app.extensions['static_response_cache'].stats()['entries'], 2)

    def test_gzip_is_computed_once_and_reused(self):
        app = create_app([MetaSource()])
        client = app.test_client()
        plain = client.get('/')
        compressed = client.get('/', headers={'Accept-Encoding': 'gzip'})
        self.assertEqual(compressed.headers['Content-Encoding'], 'gzip')
        self.assertEqual(compressed.headers['Vary'], 'Accept-Encoding')
        self.assertLess(len(compressed.data), len(plain.data))
        import gzip
        self.assertEqual(gzip.decompress(compressed.data), plain.data)

    def test_catalog_pages_are_served_from_cache_while_the_gate_is_full(self):
        class Source:
            prefix = 'fake'
            calls = 0

            def search(self, kind, query):
                type(self).calls += 1
                return [{'id': 'fake:um', 'type': kind, 'name': query}]

        app = create_app([Source()])
        app.config['ENABLE_CATALOGS'] = True
        client = app.test_client()
        path = '/catalog/movie/kydra-search/search=Filme.json'
        self.assertEqual(client.get(path).json['metas'][0]['name'], 'Filme')
        gate = app.extensions['admission'].gate('heavy')
        held = 0
        while gate.acquire(0):
            held += 1
        try:
            response = client.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json['metas'][0]['name'], 'Filme')
            self.assertEqual(Source.calls, 1)
        finally:
            for _ in range(held):
                gate.release()


class DiskCacheCostTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.directory = tempfile.mkdtemp()
        self.path = os.path.join(self.directory, 'kydra.sqlite3')

    def tearDown(self):
        import shutil
        shutil.rmtree(self.directory, ignore_errors=True)

    def test_prune_runs_periodically_not_on_every_write(self):
        disk = DiskCache(path=self.path, prune_every=4)
        with patch.object(disk, '_prune', wraps=disk._prune) as prune:
            for index in range(8):
                disk.set(('k', index), {'v': index}, 60)
        self.assertEqual(prune.call_count, 2, 'COUNT(*) por escrita varria a tabela toda')
        self.assertEqual(disk.get(('k', 7)), {'v': 7})

    def test_oversized_values_are_skipped_without_breaking_the_disk(self):
        disk = DiskCache(path=self.path)
        disk.set(('k',), {'v': 'x' * 600_000}, 60)
        self.assertIsNone(disk.get(('k',)))
        self.assertEqual(disk.stats()['skipped_oversize'], 1)
        disk.set(('k',), {'v': 1}, 60)
        self.assertEqual(disk.get(('k',)), {'v': 1})
        self.assertFalse(disk.stats()['degraded'])




if __name__ == '__main__':
    unittest.main()
