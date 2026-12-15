"""Chaves do painel do Render: nomes tolerantes e nenhum valor exposto."""
import base64
import unittest
from unittest.mock import patch

from app import create_app
from app.providers.carnavalflicks.client import CarnavalClient
from app.services import tmdb
from app.services.env_keys import find_key, key_status


def _security_key():
    # Chave de 10 bytes: vira 16 depois do segredo nativo do app.
    return base64.b64encode(b'a' * 10).decode()


class FindKeyTest(unittest.TestCase):
    def test_canonical_name_has_precedence(self):
        with patch.dict('os.environ', {'TMDB_KEY': 'solto', 'TMDB_API_KEY': 'canonica'},
                        clear=True):
            self.assertEqual(find_key(('TMDB',), ('TMDB_API_KEY',))[1], 'canonica')

    def test_accepts_the_name_typed_in_the_panel(self):
        with patch.dict('os.environ', {'TMDB_KEY': 'abc'}, clear=True):
            self.assertEqual(find_key(('TMDB',), ('TMDB_API_KEY',)), ('TMDB_KEY', 'abc'))

    def test_ignores_unrelated_and_url_like_values(self):
        with patch.dict('os.environ', {'TMDB_ENABLED': '1', 'TMDB_HOME': 'https://x'},
                        clear=True):
            self.assertEqual(find_key(('TMDB',)), ('', ''))

    def test_shortest_matching_name_wins(self):
        with patch.dict('os.environ', {'TMDB_KEY_BACKUP': 'b', 'TMDB_KEY': 'a'}, clear=True):
            self.assertEqual(find_key(('TMDB',))[0], 'TMDB_KEY')
        with patch.dict('os.environ', {'CARNAVAL_SECURITY': 'x'}, clear=True):
            self.assertEqual(key_status(('CARNAVAL',)), 'CARNAVAL_SECURITY')


class ProviderKeyTest(unittest.TestCase):
    def test_carnavalflicks_prefers_the_configured_security_key(self):
        key = _security_key()
        with patch.dict('os.environ', {'CARNAVAL_SECURITY_KEY': key}, clear=True):
            client = CarnavalClient()
            client._read_bytes = lambda *a, **k: (_ for _ in ()).throw(
                AssertionError('não deve pedir securityKey remota'))
            self.assertEqual(client._get_security_key(client.host), key)

    def test_carnavalflicks_ignores_a_key_that_does_not_decrypt(self):
        with patch.dict('os.environ', {'CARNAVAL_SECURITY_KEY': 'curta'}, clear=True):
            self.assertEqual(CarnavalClient()._pinned_security_key(), '')

    def test_tmdb_reports_configuration_from_the_environment(self):
        with patch.dict('os.environ', {'TMDB_KEY': 'abc'}, clear=True):
            self.assertTrue(tmdb.configured())
        with patch.dict('os.environ', {}, clear=True):
            # A key do teste anterior pode continuar no ambiente do processo.
            self.assertEqual(tmdb.configured(), bool(find_key(('TMDB',))[1]))


class KeyDiagnosticsTest(unittest.TestCase):
    def test_status_lists_variable_names_but_never_values(self):
        key = _security_key()
        with patch.dict('os.environ', {'TMDB_KEY': 'tmdb-segredo', 'KAIR_KEY': 'kair-segredo',
                                       'CARNAVAL_SECURITY_KEY': key}, clear=True):
            client = create_app().test_client()
            body = client.get('/status.json').get_data(as_text=True)
            payload = client.get('/status/sources.json').json
        self.assertIn('TMDB_KEY', body)
        self.assertNotIn('KAIR_KEY', body)
        for secret in ('tmdb-segredo', 'kair-segredo', key):
            with self.subTest(secret=secret):
                self.assertNotIn(secret, body)
        self.assertTrue(payload['keys']['tmdb']['configured'])
        self.assertNotIn('kairou', payload['keys'])
        self.assertEqual(payload['keys']['carnavalflicks']['variable'], 'CARNAVAL_SECURITY_KEY')


if __name__ == '__main__':
    unittest.main()
