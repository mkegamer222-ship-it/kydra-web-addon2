"""Cobertura do cliente HTTP com pooling (reuso de conexão e redirecionamentos)."""
import http.server
import socketserver
import threading
import unittest
import urllib.error
import urllib.request
from urllib.request import Request

from app.services.http import open_request, reset_pool


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def handle(self):
        self.server.connection_count += 1
        super().handle()

    def do_GET(self):
        if self.path == '/redirect':
            self.send_response(302)
            self.send_header('Location', '/final')
            self.send_header('Content-Length', '0')
            self.end_headers()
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

    def log_message(self, *args):
        pass


class _Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.connection_count = 0


class HttpPoolTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = _Server(('127.0.0.1', 0), _Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f'http://127.0.0.1:{cls.port}'

    @classmethod
    def tearDownClass(cls):
        reset_pool()
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        # O pool é global por processo: zera para contar conexões por teste.
        reset_pool()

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

    def test_validator_rejects_redirect_target(self):
        request = Request(f'{self.base}/redirect')
        with self.assertRaises(ValueError):
            open_request(request, timeout=5, validator=lambda url: False)
        # A validação por salto aceita o alvo quando o predicado permite.
        with open_request(request, timeout=5, validator=lambda url: True) as response:
            self.assertEqual(response.status, 200)


if __name__ == '__main__':
    unittest.main()
