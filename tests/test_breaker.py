"""Disjuntores: uma fonte fora do ar não pode arrastar o backend inteiro."""
import unittest
from unittest.mock import patch

from app import create_app
from app.services.breaker import CLOSED, HALF_OPEN, OPEN, Breaker, BreakerSet, CircuitOpen, guarded


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class BreakerTest(unittest.TestCase):
    def test_opens_after_consecutive_failures_and_fails_fast(self):
        clock = FakeClock()
        breaker = Breaker('fonte', failures=2, cooldown=10, clock=clock)
        self.assertTrue(breaker.enter())
        breaker.observe(0.1, ok=False)
        self.assertTrue(breaker.enter(), 'uma falha ainda não abre o circuito')
        breaker.observe(0.1, ok=False)
        self.assertEqual(breaker.state, OPEN)
        self.assertFalse(breaker.enter(), 'aberto: nenhuma chamada vai à rede')
        self.assertEqual(breaker.shed, 1)

    def test_success_closes_and_resets_the_counter(self):
        clock = FakeClock()
        breaker = Breaker('fonte', failures=2, cooldown=10, clock=clock)
        breaker.observe(0.1, ok=False)
        breaker.observe(0.1, ok=True)
        breaker.observe(0.1, ok=False)
        self.assertEqual(breaker.state, CLOSED, 'sucesso zera a contagem')

    def test_single_probe_is_allowed_when_the_cooldown_expires(self):
        clock = FakeClock()
        breaker = Breaker('fonte', failures=1, cooldown=10, clock=clock)
        breaker.observe(0.1, ok=False)
        self.assertFalse(breaker.enter())
        clock.advance(11)
        self.assertTrue(breaker.enter(), 'cooldown vencido libera um probe')
        self.assertEqual(breaker.state, HALF_OPEN)
        self.assertFalse(breaker.enter(), 'só um probe por vez')
        breaker.observe(0.1, ok=True)
        self.assertEqual(breaker.state, CLOSED)
        self.assertTrue(breaker.enter())

    def test_cooldown_grows_while_the_source_stays_down(self):
        clock = FakeClock()
        breaker = Breaker('fonte', failures=1, cooldown=10, max_cooldown=40, clock=clock)
        delays = []
        for _ in range(4):
            breaker.observe(0.1, ok=False)
            delays.append(breaker.snapshot()['retry_in'])
            clock.advance(60)
            breaker.enter()
        self.assertEqual([round(delay) for delay in delays], [10, 20, 40, 40])

    def test_slow_but_successful_calls_also_open_the_circuit(self):
        clock = FakeClock()
        breaker = Breaker('fonte', failures=2, cooldown=10, slow_seconds=1.0, clock=clock)
        breaker.observe(2.0, ok=True)
        self.assertEqual(breaker.state, CLOSED)
        breaker.observe(2.0, ok=True)
        self.assertEqual(breaker.state, OPEN, 'lentidão persistente também é cortada')
        self.assertEqual(breaker.snapshot()['slow'], 0)

    def test_slow_successful_probe_closes_circuit_instead_of_sticking_half_open(self):
        clock = FakeClock()
        breaker = Breaker('fonte', failures=3, cooldown=10, slow_seconds=1.0, clock=clock)
        for _ in range(3):
            self.assertTrue(breaker.enter())
            breaker.observe(2.0, ok=True)
        self.assertEqual(breaker.state, OPEN)

        clock.advance(11)
        self.assertTrue(breaker.enter(), 'cooldown vencido libera um probe')
        self.assertEqual(breaker.state, HALF_OPEN)
        breaker.observe(2.0, ok=True)  # probe lento, mas a origem respondeu

        self.assertEqual(breaker.state, CLOSED,
                         'probe bem-sucedido não pode ficar preso em HALF_OPEN')
        self.assertTrue(breaker.enter(), 'circuito fechado: requisições voltam a passar')
        self.assertTrue(breaker.enter(), 'não pode cair em modo de um-probe-por-vez')

    def test_slow_successful_probe_keeps_slow_count_so_persistent_slowness_reopens(self):
        clock = FakeClock()
        breaker = Breaker('fonte', failures=3, cooldown=10, slow_seconds=1.0, clock=clock)
        for _ in range(3):
            breaker.enter()
            breaker.observe(2.0, ok=True)
        clock.advance(11)
        breaker.enter()
        breaker.observe(2.0, ok=True)  # probe lento fecha, mas conta como 1 strike lento
        self.assertEqual(breaker.state, CLOSED)

        breaker.observe(2.0, ok=True)
        self.assertEqual(breaker.state, CLOSED)
        breaker.observe(2.0, ok=True)
        self.assertEqual(breaker.state, OPEN, 'lentidão persistente volta a abrir')

    def test_failed_probe_reopens_with_cooldown_instead_of_sticking_half_open(self):
        clock = FakeClock()
        breaker = Breaker('fonte', failures=3, cooldown=10, clock=clock)
        for _ in range(3):
            breaker.enter()
            breaker.observe(0.1, ok=False)
        self.assertEqual(breaker.state, OPEN)

        clock.advance(11)
        self.assertTrue(breaker.enter(), 'cooldown vencido libera um probe')
        self.assertEqual(breaker.state, HALF_OPEN)
        breaker.observe(0.1, ok=False)  # probe falhou

        self.assertEqual(breaker.state, OPEN,
                         'probe falho deve reabrir com cooldown, não ficar em HALF_OPEN')
        self.assertFalse(breaker.enter(), 'cooldown ativo após probe falho')
        clock.advance(21)
        self.assertTrue(breaker.enter(), 'novo probe só depois do cooldown')

    def test_fast_calls_do_not_open_the_circuit(self):
        clock = FakeClock()
        breaker = Breaker('fonte', failures=2, cooldown=10, slow_seconds=1.0, clock=clock)
        for _ in range(5):
            breaker.observe(0.2, ok=True)
        self.assertEqual(breaker.state, CLOSED)

    def test_guarded_does_not_call_the_function_while_open(self):
        clock = FakeClock()
        breaker = Breaker('fonte', failures=1, cooldown=10, clock=clock)
        calls = []

        def failing():
            calls.append(1)
            raise OSError('fora do ar')

        with self.assertRaises(OSError):
            guarded(breaker, failing)
        with self.assertRaises(CircuitOpen):
            guarded(breaker, failing)
        self.assertEqual(len(calls), 1, 'com o circuito aberto a origem não é tocada')

    def test_breaker_set_is_bounded_and_named(self):
        breakers = BreakerSet(failures=1, cooldown=5, capacity=2)
        self.assertIs(breakers.get('a'), breakers.get('a'))
        breakers.get('b')
        breakers.get('c')  # acima da capacidade: descartável, não cresce memória
        self.assertEqual(sorted(breakers.snapshot()), ['a', 'b'])
        breakers.get('a').observe(0.1, ok=False)
        self.assertTrue(breakers.any_open())
        breakers.reset()
        self.assertFalse(breakers.any_open())


class DeadSource:
    prefix = None
    display_name = 'Morta'

    def __init__(self):
        self.calls = 0

    def streams_for_id(self, kind, identifier):
        self.calls += 1
        raise OSError('origem fora do ar')


class HealthySource:
    prefix = None
    display_name = 'Saudável'

    def streams_for_id(self, kind, identifier):
        return [{'url': 'https://example.com/ok.mp4', 'title': '1080p'}]


class RouteBreakerTest(unittest.TestCase):
    def setUp(self):
        self.dead = DeadSource()
        self.app = create_app([self.dead, HealthySource()])
        self.app.config['SOURCE_WAIT_SECONDS'] = 2
        self.client = self.app.test_client()

    def streams(self, identifier):
        with patch('app.routes.metadata.lookup', return_value={}):
            return self.client.get(f'/stream/movie/{identifier}.json').json['streams']

    def test_dead_source_is_dropped_and_the_healthy_one_keeps_answering(self):
        for index in range(4):
            streams = self.streams(f'tt100{index}')
            self.assertIn('https://example.com/ok.mp4',
                          [stream.get('url') for stream in streams])
        breaker = self.app.extensions['breakers'].get('DeadSource#0')
        self.assertEqual(breaker.state, OPEN)
        # 3 falhas abrem o circuito; a 4ª requisição já nem chama a origem.
        self.assertEqual(self.dead.calls, 3)
        calls = self.dead.calls
        shed = breaker.snapshot()['shed']
        self.streams('tt999')
        self.assertEqual(self.dead.calls, calls, 'fonte em cooldown não é chamada de novo')
        self.assertEqual(breaker.snapshot()['shed'], shed + 1)

    def test_dead_source_recovers_after_the_cooldown(self):
        for index in range(3):
            self.streams(f'tt200{index}')
        breaker = self.app.extensions['breakers'].get('DeadSource#0')
        self.assertEqual(breaker.state, OPEN)
        breaker.reset()
        calls = self.dead.calls
        self.streams('tt300')
        self.assertEqual(self.dead.calls, calls + 1, 'probe único depois do cooldown')

    def test_slow_source_is_dropped_without_sticking_half_open(self):
        import time as _time

        class SlowSource:
            prefix = None
            display_name = 'Lenta'

            def __init__(self):
                self.delay = 0.2
                self.calls = 0

            def streams_for_id(self, kind, identifier):
                self.calls += 1
                _time.sleep(self.delay)
                return [{'url': 'https://example.com/slow.mp4', 'title': '1080p'}]

        slow = SlowSource()
        app = create_app([slow, HealthySource()])
        app.config['SOURCE_WAIT_SECONDS'] = 2
        # limiar baixo para o teste: 3 chamadas lentas abrem o circuito
        app.extensions['breakers'] = BreakerSet(failures=3, cooldown=10, slow_seconds=0.05)
        client = app.test_client()

        def streams(identifier):
            with patch('app.routes.metadata.lookup', return_value={}):
                return client.get(f'/stream/movie/{identifier}.json').json['streams']

        # 3 respostas lentas (mas bem-sucedidas) abrem o circuito
        for index in range(3):
            urls = [stream.get('url') for stream in streams(f'tt400{index}')]
            self.assertIn('https://example.com/slow.mp4', urls)
            self.assertIn('https://example.com/ok.mp4', urls)

        breaker = app.extensions['breakers'].get('SlowSource#0')
        self.assertEqual(breaker.state, OPEN)
        calls = slow.calls

        # circuito aberto: só a fonte saudável aparece (a lenta não é chamada)
        urls = [stream.get('url') for stream in streams('tt499')]
        self.assertNotIn('https://example.com/slow.mp4', urls)
        self.assertIn('https://example.com/ok.mp4', urls)
        self.assertEqual(slow.calls, calls)

        # cooldown vence: o probe (lento mas bem-sucedido) fecha o circuito,
        # em vez de prender em HALF_OPEN e descartar as próximas requisições.
        breaker._open_until = 0.0  # expira o cooldown
        slow.delay = 0.2  # ainda lenta, mas responde
        urls = [stream.get('url') for stream in streams('tt500')]
        self.assertIn('https://example.com/slow.mp4', urls,
                      'probe bem-sucedido deve devolver a fonte lenta')
        self.assertEqual(breaker.state, CLOSED,
                         'não pode ficar preso em HALF_OPEN após probe bem-sucedido')

        # requisição seguinte também recebe a fonte lenta (não é descartada)
        urls = [stream.get('url') for stream in streams('tt501')]
        self.assertIn('https://example.com/slow.mp4', urls)
        self.assertIn('https://example.com/ok.mp4', urls)


if __name__ == '__main__':
    unittest.main()
