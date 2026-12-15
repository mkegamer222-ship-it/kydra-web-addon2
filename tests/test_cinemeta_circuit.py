"""Falha-rápida do Cinemeta após erros de rede."""
import unittest
from unittest.mock import patch

from app import create_app
from app.services import cinemeta


class CinemetaCircuitTest(unittest.TestCase):
    def tearDown(self):
        cinemeta._reset()

    def test_failure_opens_circuit_and_fails_fast(self):
        attempts = []

        def failing(request, timeout):
            attempts.append(1)
            raise OSError('rede fora')

        with patch('app.services.cinemeta.urlopen', side_effect=failing):
            with self.assertRaises(OSError):
                cinemeta.search('movie', 'Matrix')
        self.assertEqual(len(attempts), 1)

        with patch('app.services.cinemeta.urlopen') as healthy:
            with self.assertRaises(RuntimeError):
                cinemeta.search('movie', 'Matrix')
            healthy.assert_not_called(), 'com o circuito aberto não há nova chamada'

    def test_success_closes_circuit(self):
        import io
        import json
        import time
        payload = json.dumps({'metas': []}).encode()
        with patch('app.services.cinemeta.urlopen', side_effect=OSError('fora')):
            with self.assertRaises(OSError):
                cinemeta.search('movie', 'Matrix')
        # Simula a expiração do cooldown: a próxima chamada é o probe.
        cinemeta._FAIL_UNTIL = time.monotonic() - 1
        with patch('app.services.cinemeta.urlopen') as healthy:
            healthy.return_value.__enter__.return_value = io.BytesIO(payload)
            self.assertEqual(cinemeta.search('movie', 'Matrix'), [])
        with patch('app.services.cinemeta.urlopen') as healthy:
            healthy.return_value.__enter__.return_value = io.BytesIO(payload)
            self.assertEqual(cinemeta.search('movie', 'Matrix'), [])
            healthy.assert_called()


if __name__ == '__main__':
    unittest.main()


class CacheDoesNotHoldFailuresTest(unittest.TestCase):
    """Uma falha de rede não pode inutilizar o IMDb para sempre.

    Regressão do "não puxa as fontes": ``lookup`` tinha ``@lru_cache``, então
    a exceção ficava guardada. Um OSError de um segundo fazia aquele ``tt``
    responder erro para sempre, mesmo com a rede de volta — e, sem título,
    todas as fontes IMDb respondem vazio.
    """

    def setUp(self):
        from app.services import cinemeta
        self.cinemeta = cinemeta
        cinemeta._CACHE.clear()
        cinemeta._reset()

    def test_recovers_after_a_network_failure(self):
        import io
        from unittest.mock import patch

        from app.services import cinemeta

        calls = []

        def offline(request, timeout=None):
            calls.append('falha')
            raise OSError('rede fora')

        def online(request, timeout=None):
            calls.append('ok')
            return io.BytesIO(b'{"meta": {"name": "Matrix"}}')

        with patch.object(cinemeta, 'urlopen', offline):
            with self.assertRaises(OSError):
                cinemeta.lookup('movie', 'tt0133093')

        # O disjuntor tem cooldown próprio; aqui interessa o cache.
        cinemeta._reset()
        with patch.object(cinemeta, 'urlopen', online):
            meta = cinemeta.lookup('movie', 'tt0133093')
        self.assertEqual(meta['name'], 'Matrix')
        self.assertEqual(calls, ['falha', 'ok'], 'a segunda tentativa foi à rede')

    def test_success_is_cached(self):
        import io
        from unittest.mock import patch

        from app.services import cinemeta

        def online(request, timeout=None):
            return io.BytesIO(b'{"meta": {"name": "Matrix"}}')

        with patch.object(cinemeta, 'urlopen', online):
            cinemeta.lookup('movie', 'tt0133093')
        with patch.object(cinemeta, 'urlopen',
                          side_effect=AssertionError('não deveria ir à rede')):
            meta = cinemeta.lookup('movie', 'tt0133093')
        self.assertEqual(meta['name'], 'Matrix')
