"""Cache de servidor das playlists relayed (2 s) e falha-rápida do Cinemeta."""
import unittest
from unittest.mock import patch

from app import create_app
from app.services import cinemeta


class FakeResponse:
    def __init__(self, body, content_type='', status=200, final_url=''):
        self._body = body
        self._url = final_url
        self.status = status
        self.headers = {'Content-Type': content_type} if content_type else {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, limit=-1):
        return self._body if limit < 0 else self._body[:limit]

    def geturl(self):
        return self._url


class RelayCacheTest(unittest.TestCase):
    def _app_with_counter(self, body, content_type):
        calls = []

        def opener(request, timeout):
            calls.append(request.full_url)
            return FakeResponse(body, content_type, final_url=request.full_url)

        app = create_app([])
        app.config['LIVE_RELAY_OPENER'] = opener
        return app, calls

    def test_playlist_is_cached_server_side_for_two_seconds(self):
        from app.providers.live.relay import encode_payload
        url = 'http://zuply.top/user/pass/master.m3u8'
        app, calls = self._app_with_counter(
            b'#EXTM3U\n#EXTINF:4.0,\nsegment.ts\n', 'application/vnd.apple.mpegurl')
        client = app.test_client()
        path = f'/hls/{encode_payload(url)}.m3u8'
        for _ in range(3):
            response = client.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers['Cache-Control'], 'no-store')
        self.assertEqual(len(calls), 1, 'refreshes repetidos devem colapsar em 1 fetch')

    def test_segment_is_not_cached(self):
        from app.providers.live.relay import encode_payload
        url = 'http://zuply.top/user/pass/segment.ts'
        app, calls = self._app_with_counter(b'\x47' + b'\x00' * 187, 'video/mp2t')
        client = app.test_client()
        path = f'/hls/seg/{encode_payload(url)}'
        for _ in range(2):
            self.assertEqual(client.get(path).status_code, 200)
        self.assertEqual(len(calls), 2, 'segmentos não devem ser retidos')

    def test_oversized_playlist_is_not_retained(self):
        from app.providers.live.relay import encode_payload
        url = 'http://zuply.top/user/pass/huge.m3u8'
        body = b'#EXTM3U\n' + b'# comentario ' * 40_000
        self.assertGreater(len(body), 262_144)
        app, calls = self._app_with_counter(body, 'application/vnd.apple.mpegurl')
        client = app.test_client()
        path = f'/hls/{encode_payload(url)}.m3u8'
        for _ in range(2):
            response = client.get(path)
            self.assertEqual(response.status_code, 200)
        self.assertEqual(len(calls), 2, 'corpo grande não deve ficar em cache')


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
