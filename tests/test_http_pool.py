"""Cobertura do cliente HTTP com pooling (reuso de conexão e redirecionamentos)."""
import http.server
import gzip
import brotli
import socketserver
import threading
import unittest
import urllib.error
import urllib.request
from urllib.request import Request

from app.services.http import _get_pool, open_request, reset_pool


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def handle(self):
        self.server.connection_count += 1
        super().handle()

    def _send_capture(self):
        self.server.captured_headers = {key.lower(): value for key, value in self.headers.items()}
        body = b'{"captured": true}'
        self.send_response(200)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == '/brotli':
            self.server.captured_headers = {key.lower(): value for key, value in self.headers.items()}
            body = brotli.compress(b'conteudo de teste ' * 100)
            self.send_response(200)
            self.send_header('Content-Encoding', 'br')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == '/gzip':
            self.server.captured_headers = {key.lower(): value for key, value in self.headers.items()}
            body = gzip.compress(b'conteudo de teste ' * 100)
            self.send_response(200)
            self.send_header('Content-Encoding', 'gzip')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == '/redirect':
            self.send_response(302)
            self.send_header('Location', '/final')
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        if self.path == '/cross-origin-redirect':
            self.send_response(302)
            self.send_header('Location', self.server.redirect_target + '/capture')
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        if self.path == '/capture':
            self._send_capture()
            return
        if self.path == '/missing':
            body = b'nope'
            self.send_response(404)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        body = b'{"ok": true}'
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get('Content-Length', '0'))
        if length:
            self.rfile.read(length)
        if self.path == '/cross-origin-redirect-post':
            self.send_response(307)
            self.send_header('Location', self.server.redirect_target + '/capture')
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        if self.path == '/capture':
            self._send_capture()
            return
        self.send_error(404)

    def log_message(self, *args):
        pass


class _Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.connection_count = 0
        self.captured_headers = None
        self.redirect_target = ''


class HttpPoolTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.target_server = _Server(('127.0.0.1', 0), _Handler)
        cls.target_port = cls.target_server.server_address[1]
        cls.target_base = f'http://127.0.0.1:{cls.target_port}'
        cls.target_thread = threading.Thread(target=cls.target_server.serve_forever, daemon=True)
        cls.target_thread.start()

        cls.server = _Server(('127.0.0.1', 0), _Handler)
        cls.port = cls.server.server_address[1]
        cls.server.redirect_target = cls.target_base
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f'http://127.0.0.1:{cls.port}'

    @classmethod
    def tearDownClass(cls):
        reset_pool()
        cls.server.shutdown()
        cls.server.server_close()
        cls.target_server.shutdown()
        cls.target_server.server_close()

    def setUp(self):
        # O pool é global por processo: zera para contar conexões por teste.
        reset_pool()

    def test_upstream_gzip_and_explicit_encoding(self):
        with open_request(Request(self.base + '/gzip')) as response:
            self.assertEqual(response.read(), b'conteudo de teste ' * 100)
        self.assertEqual(self.server.captured_headers['accept-encoding'], 'br, gzip')
        with open_request(Request(self.base + '/brotli')) as response:
            self.assertEqual(response.read(), b'conteudo de teste ' * 100)
        with open_request(Request(self.base + '/capture', headers={'Accept-Encoding': 'identity'})) as response:
            response.read()
        self.assertEqual(self.server.captured_headers['accept-encoding'], 'identity')
        with open_request(Request(self.base + '/capture', headers={'Range': 'bytes=0-2'})) as response:
            response.read()
        self.assertNotEqual(self.server.captured_headers.get('accept-encoding'), 'br, gzip')

    def test_pool_has_finite_default_timeouts(self):
        timeout = _get_pool().connection_pool_kw['timeout']
        self.assertEqual(timeout.connect_timeout, 5.0)
        self.assertEqual(timeout.read_timeout, 10.0)

    def test_pooled_requests_reuse_one_connection(self):
        start = self.server.connection_count
        for _ in range(5):
            request = Request(f'{self.base}/data')
            with open_request(request, timeout=5) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.read(), b'{"ok": true}')
        pooled = self.server.connection_count - start

        start = self.server.connection_count
        for _ in range(5):
            with urllib.request.urlopen(f'{self.base}/data', timeout=5) as response:
                response.read()
        unpooled = self.server.connection_count - start

        self.assertEqual(pooled, 1, 'o pool deve manter uma única conexão')
        self.assertEqual(unpooled, 5, 'urlopen abre conexão nova por chamada')

    def test_follows_redirects_and_reports_final_url(self):
        request = Request(f'{self.base}/redirect')
        with open_request(request, timeout=5) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.geturl(), f'{self.base}/final')
            self.assertEqual(response.read(), b'{"ok": true}')

    def test_follow_false_raises_http_error_on_redirect(self):
        request = Request(f'{self.base}/redirect')
        with self.assertRaises(urllib.error.HTTPError) as caught:
            open_request(request, timeout=5, follow=False)
        self.assertEqual(caught.exception.code, 302)

    def test_cross_origin_redirect_strips_application_credentials(self):
        self.target_server.captured_headers = None
        request = Request(
            f'{self.base}/cross-origin-redirect',
            headers={
                'Token': 'session-secret',
                'GuestId': 'private-id',
                'Referer': 'https://private.example/account',
                'User-Agent': 'Kydra-Test/1.0',
                'Accept': 'application/json',
            },
        )
        with open_request(request, timeout=5) as response:
            self.assertEqual(response.status, 200)
            response.read()
        captured = self.target_server.captured_headers
        self.assertIsNotNone(captured)
        self.assertNotIn('token', captured)
        self.assertNotIn('guestid', captured)
        self.assertNotIn('referer', captured)
        self.assertEqual(captured['user-agent'], 'Kydra-Test/1.0')
        self.assertEqual(captured['accept'], 'application/json')

    def test_cross_origin_redirect_does_not_forward_write_body(self):
        self.target_server.captured_headers = None
        request = Request(
            f'{self.base}/cross-origin-redirect-post',
            data=b'{"token":"private"}',
            headers={'Authorization': 'Bearer private', 'Content-Type': 'application/json'},
        )
        with self.assertRaises(urllib.error.HTTPError) as caught:
            open_request(request, timeout=5)
        self.assertEqual(caught.exception.code, 307)
        self.assertIsNone(self.target_server.captured_headers)

    def test_http_error_on_404(self):
        request = Request(f'{self.base}/missing')
        with self.assertRaises(urllib.error.HTTPError) as caught:
            open_request(request, timeout=5)
        self.assertEqual(caught.exception.code, 404)
        self.assertEqual(caught.exception.read(), b'nope')

    def test_transport_errors_surface_as_urlerror(self):
        # Falha de transporte vira URLError (OSError), como no urlopen padrão:
        # é o que permite ao circuito do Cinemeta abrir após uma queda.
        with self.assertRaises(urllib.error.URLError):
            open_request(Request('http://127.0.0.1:1/'), timeout=1)

if __name__ == '__main__':
    unittest.main()
