"""Disponibilidade das fontes: sonda barata, cache curto, rota e boot."""
import time
import unittest
from unittest.mock import patch

from app import create_app
from app.routes import source_probe


class ProbeSource:
    prefix = 'probe'

    def __init__(self, display_name='Sonda', result=None, delay=0.0):
        self.display_name = display_name
        self.calls = 0
        self.result = result
        self.delay = delay

    def probe(self):
        self.calls += 1
        if self.delay:
            time.sleep(self.delay)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result or {'ok': True, 'detail': 'teste'}


class SourceHealthTest(unittest.TestCase):
    def test_health_reports_each_source_and_counts_the_available_ones(self):
        good = ProbeSource('Boa', {'ok': True, 'detail': 'sessão ok'})
        bad = ProbeSource('Ruim', {'ok': False, 'detail': 'timeout'})
        client = create_app([good, bad]).test_client()
        payload = client.get('/status/sources.json').json
        self.assertEqual(payload['configured'], 2)
        self.assertEqual(payload['available'], 1)
        by_name = {row['name']: row for row in payload['sources']}
        self.assertTrue(by_name['Boa']['available'])
        self.assertEqual(by_name['Boa']['detail'], 'sessão ok')
        self.assertFalse(by_name['Ruim']['available'])
        self.assertEqual(by_name['Ruim']['detail'], 'timeout')

    def test_route_is_no_store_and_never_returns_tokens(self):
        client = create_app([ProbeSource()]).test_client()
        response = client.get('/status/sources.json')
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        self.assertNotIn('mediaToken', response.get_data(as_text=True))

    def test_result_is_cached_between_calls_unless_forced(self):
        source = ProbeSource()
        client = create_app([source]).test_client()
        client.get('/status/sources.json')
        client.get('/status/sources.json')
        self.assertEqual(source.calls, 1)
        client.get('/status/sources.json?force=1')
        self.assertEqual(source.calls, 2)

    def test_exception_becomes_unavailable_with_the_error_type_only(self):
        source = ProbeSource('Explode', RuntimeError('token=segredo'))
        row = create_app([source]).test_client().get('/status.json').json['source_health'][0]
        self.assertFalse(row['available'])
        self.assertEqual(row['detail'], 'RuntimeError')
        self.assertNotIn('segredo', str(row))

    def test_slow_probe_is_cut_by_the_deadline(self):
        source = ProbeSource('Lenta', delay=30)
        app = create_app([source])
        started = time.monotonic()
        ok, detail, _steps = source_probe(source, timeout=0.2)
        self.assertLess(time.monotonic() - started, 2)
        self.assertFalse(ok)
        self.assertEqual(detail, 'sem resposta no prazo')
        # A rota respeita o mesmo prazo e não fica refém da fonte.
        started = time.monotonic()
        row = app.test_client().get('/status.json').json['source_health'][0]
        self.assertLess(time.monotonic() - started, 8)
        self.assertFalse(row['available'])

    def test_multiple_slow_probes_share_one_deadline_instead_of_serial_timeouts(self):
        sources = [ProbeSource(f'Lenta {index}', delay=0.4) for index in range(3)]
        app = create_app(sources)
        with patch('app.routes._HEALTH_DEADLINE', 0.1):
            started = time.monotonic()
            rows = app.test_client().get('/status/sources.json').json['sources']
            elapsed = time.monotonic() - started
        self.assertLess(elapsed, 0.35)
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(row['detail'] == 'sem resposta no prazo' for row in rows))

    def test_source_without_probe_is_reported_as_not_checked(self):
        class NoProbe:
            prefix = None
            display_name = 'Sem sonda'

        row = create_app([NoProbe()]).test_client().get('/status.json').json['source_health'][0]
        self.assertIsNone(row['available'])
        self.assertEqual(row['detail'], 'fonte sem checagem barata')

    def test_rate_limited_source_is_not_polled_again_soon(self):
        source = ProbeSource('Limitada', {'ok': False, 'detail': 'challenge: HTTP 429'})
        client = create_app([source]).test_client()
        client.get('/status/sources.json')
        client.get('/status/sources.json')
        # Um 429 pune por mais tempo: a sonda não repete de 20 em 20 s.
        self.assertEqual(source.calls, 1)

    def test_status_can_be_disabled_entirely(self):
        with patch.dict('os.environ', {'KYDRA_STATUS': '0'}):
            client = create_app([ProbeSource()]).test_client()
        self.assertEqual(client.get('/status/sources.json').status_code, 404)


class WarmupHealthTest(unittest.TestCase):
    def test_boot_logs_each_source_availability_outside_a_request(self):
        source = ProbeSource('Sonda', {'ok': True, 'detail': 'ok'})
        with patch.dict('os.environ', {'KYDRA_WARMUP': '1'}):
            with patch('app.services.cinemeta.lookup', side_effect=RuntimeError('offline')):
                with self.assertLogs('app.warmup', level='INFO') as logs:
                    create_app([source])
                    for _ in range(100):
                        if any('Fonte Sonda' in line for line in logs.output):
                            break
                        time.sleep(0.05)
        self.assertTrue(any('disponível' in line for line in logs.output))


if __name__ == '__main__':
    unittest.main()
