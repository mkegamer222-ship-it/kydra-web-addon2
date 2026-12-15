import json
import unittest
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

from app.providers.poseidon.adapter import PoseidonSource
from app.providers.poseidon.client import (
    DEFAULT_DEVICE_ID, PACKAGE_NAME, SIGN_SECRET, VERSION, FilmoQuizAPIError,
    FilmoQuizAuthError, FilmoQuizClient, decode_payload, sign,
)
from app.providers.poseidon.overlay import EpisodeOverlay
from app.services.http import open_request
from tests.providers.poseidon.support import (
    encrypted_json, plain_response, plain_response_bytes, plain_response_encrypted,
)


class FakeAPI:
    """Fachada de transporte: registra o pedido e devolve o envelope do kit."""

    def __init__(self, responses):
        self.responses = responses
        self.requests = []
        self.errors = []

    def answer(self, request, timeout=None, follow=True):
        """``opener`` na interface de ``app.services.http.open_request``."""
        path = urlsplit(request.full_url).path
        headers = dict(request.header_items())
        self.requests.append({
            'path': path,
            'headers': headers,
            'body': (request.data or b'').decode('utf-8'),
        })
        # ``Content-Type`` é gerado pelo próprio urllib (não entra na
        # assinatura); os demais precisam chegar exatamente em minúsculas.
        upper = sorted(key for key in headers
                       if key != key.lower() and key != 'Content-Type')
        if upper:
            self.errors.append(f'cabeçalho fora de minúsculas: {upper}')
        payload = self.responses.get(path, {'code': 10001, 'message': 'rota'})
        raw = (encrypted_json(payload) if payload.get('code') in (10000, 20000)
               else json.dumps(payload).encode())

        class Response:
            status = 200

            def read(self, size=-1):
                return raw if size < 0 else raw[:size]

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False
        return Response()


class LocalClient(FilmoQuizClient):
    """Domínio fictício: o transporte é sempre o ``FakeAPI`` injetado."""

    def __init__(self, api):
        super().__init__(host='127.0.0.1:9', opener=api.answer)

    def _host_order(self):
        primary = self.host
        rest = [host for host in super()._host_order() if host != primary]
        return [primary] + rest


class SignatureTest(unittest.TestCase):
    def test_header_vector_matches_the_observed_contract(self):
        headers = {
            'app-id': '10', 'app-language': 'pt', 'channel-code': '95',
            'device-id': 'a1b2c3d4e5f60718', 'en-al': '0', 'gaid': '',
            'is-display': '1', 'is-language': 'pt', 'is-vvv': '0',
            'mob-mfr': 'samsung', 'mobmodel': 'SM-G991B',
            'package-name': 'com.ffqu.filmoquiz', 'sys-platform': '4',
            'sysrelease': '11', 'token': '', 'version': '30109',
            'cur-time': '1797129600',
        }
        self.assertEqual(
            sign(headers),
            '4B90FD99BBEC2840BE96856CA985C389EA289D5A48E77300952EDF5DE0D0C152')

    def test_body_vector_matches_the_observed_contract(self):
        self.assertEqual(
            sign({'vod_id': '150944', 'cur-time': '1797129600'}),
            '62B63FBA99116E4149DABE74507DB9E53CB60E5E9206EBAEF630113173884E34')

    def test_canonical_string_and_plain_payloads(self):
        from app.providers.poseidon.client import canonical_string
        value = canonical_string({'b': '2', 'a': '1'})
        self.assertTrue(value.startswith('a=1&b=2&key='))
        self.assertTrue(value.endswith(SIGN_SECRET))
        self.assertEqual(decode_payload(json.dumps({'code': 10001}))['code'], 10001)
        self.assertEqual(decode_payload(encrypted_json(
            {'code': 10000, 'result': {'ok': True}}).decode())['result'], {'ok': True})


class ClientBehaviourTest(unittest.TestCase):
    def test_init_saves_token_and_detail_is_signed(self):
        api = FakeAPI({'/comm/init': {'code': 10000, 'result': {
            'user_info': {'token': 'JWT-ABC', 'user_id': 7}}},
            '/Detail': {'code': 10000, 'result': {'vod_name': 'Filme', 'id': 9}}})
        client = LocalClient(api)
        self.assertEqual(client.init(), 'JWT-ABC')
        self.assertEqual(client.detail(9), {'vod_name': 'Filme', 'id': 9})
        self.assertEqual(api.errors, [])
        self.assertEqual([row['path'] for row in api.requests], ['/comm/init', '/Detail'])
        headers = {key.lower(): value for key, value in api.requests[1]['headers'].items()}
        self.assertEqual(headers['token'], 'JWT-ABC')
        self.assertRegex(headers['device-id'], r'^[a-z0-9]{8,64}$')
        self.assertNotEqual(headers['device-id'], DEFAULT_DEVICE_ID)
        self.assertEqual(headers['version'], VERSION)
        self.assertEqual(headers['package-name'], PACKAGE_NAME)
        self.assertTrue(headers['sign'].isupper())
        self.assertEqual(headers['content-type'], 'application/x-www-form-urlencoded')
        body = parse_qs(api.requests[1]['body'])
        self.assertEqual(body['vod_id'], ['9'])
        self.assertIn('sign', body)
        self.assertIn('cur-time', body)

    def test_expired_token_is_renewed_once(self):
        api = FakeAPI({'/comm/init': {'code': 10000, 'result': {'user_info': {'token': 'NOVO'}}},
                       '/Detail': {'code': 10000, 'result': {'id': 9}}})
        calls = {'detail': 0}

        def opener(request, timeout=None, follow=True):
            if request.full_url.endswith('/Detail'):
                calls['detail'] += 1
                if calls['detail'] == 1:
                    return plain_response({'code': 10003, 'message': 'expirado'})
            api.requests.append({'path': request.full_url, 'headers': {},
                                 'body': request.data or b''})
            return api.answer(request)

        client = LocalClient(api)
        client._open = opener
        client._token = 'VELHO'
        self.assertEqual(client.detail(9), {'id': 9})
        self.assertEqual(calls['detail'], 2)
        self.assertEqual(client.token, 'NOVO')

    def test_auth_error_with_cached_token_is_reported(self):
        def opener(request, timeout=None, follow=True):
            return plain_response({'code': 10002, 'message': 'Token不能为空'})

        client = FilmoQuizClient(opener=opener)
        client.host = 'https://127.0.0.1:1'
        client._token = 'TOKEN'
        with self.assertRaises(FilmoQuizAuthError):
            client.request('/Detail', {'vod_id': '1'})

    def test_application_error_is_not_retried_on_another_host(self):
        opener = Mock(side_effect=lambda request, timeout=None, follow=True:
                      plain_response({'code': 10001}))
        client = FilmoQuizClient(opener=opener)
        with self.assertRaises(FilmoQuizAPIError):
            client.detail(9)
        self.assertEqual(opener.call_count, 1)

    def test_transport_failure_moves_on_to_the_next_host(self):
        def opener(request, timeout=None, follow=True):
            if 'api.good-videos.link' in request.full_url:
                raise OSError('offline')
            return plain_response_encrypted({'code': 10000, 'result': {'id': 9}})

        client = FilmoQuizClient(opener=opener)
        client._token = 'TOKEN'
        self.assertEqual(client.detail(9), {'id': 9})
        self.assertEqual(client.host, 'api.good-videos.click')

    def test_rejects_paths_outside_the_contract(self):
        client = FilmoQuizClient(opener=Mock())
        for path in ('Detail', '/Detail?x=1', '/..\\evil', 'https://evil.example/x'):
            with self.subTest(path=path), self.assertRaises(ValueError):
                client.request(path)
        self.assertEqual(client.detail('abc'), None)
        self.assertEqual(client.detail('12\t34'), None)

    def test_diagnostics_never_expose_the_token(self):
        client = FilmoQuizClient()
        client._token = 'SEGREDO'
        self.assertTrue(client.diagnostics()['token_present'])
        self.assertNotIn('SEGREDO', str(client.diagnostics()))


class WireFormatTest(unittest.TestCase):
    """O que chega no fio, não o dicionário do ``Request``.

    O urllib normaliza/ordena cabeçalhos na borda; o servidor valida os nomes
    em minúsculas e espera ``content-type`` na requisição POST (doc 03.9).
    """

    def test_headers_on_the_wire_are_lowercase_and_content_type_comes_last(self):
        import socket
        import threading

        captured = {}

        def serve(sock):
            conn, _ = sock.accept()
            data = b''
            while b'\r\n\r\n' not in data:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                data += chunk
            captured['head'] = data.decode('latin-1').split('\r\n\r\n')[0]
            body = b'{"code":10000,"result":{"user_info":{"token":"T"}}}'
            conn.sendall(b'HTTP/1.1 200 OK\r\nContent-Length: '
                         + str(len(body)).encode() + b'\r\n\r\n' + body)
            conn.close()

        server = socket.socket()
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(('127.0.0.1', 0))
        server.listen(1)
        port = server.getsockname()[1]
        threading.Thread(target=serve, args=(server,), daemon=True).start()

        def opener(request, timeout=None, follow=False):
            from urllib.request import Request
            rewritten = Request(f'http://127.0.0.1:{port}' + urlsplit(request.full_url).path,
                                data=request.data, method=request.get_method())
            rewritten.headers = dict(request.headers)
            rewritten.unredirected_hdrs = {}
            return open_request(rewritten, timeout=timeout, follow=follow)

        FilmoQuizClient(host='127.0.0.1:9', opener=opener).init()
        server.close()
        lines = captured['head'].split('\r\n')[1:]
        names = [line.split(':', 1)[0] for line in lines]
        signed = [name for name in names
                  if name.lower() not in ('host', 'accept-encoding', 'content-length',
                                          'user-agent', 'content-type')]
        self.assertEqual(signed, [name.lower() for name in signed],
                         f'cabeçalho assinado fora de minúsculas: {signed}')
        self.assertIn('content-type', [name.lower() for name in names])
        self.assertEqual(names[-1].lower(), 'content-type')
        self.assertEqual(names[-2], 'sign')


class TokenRequiredAPITest(unittest.TestCase):
    """A API real recusa `/SearchV2` e `/Detail` sem token (code 10002).

    Este é o cenário do primeiro pedido do processo: ainda não existe sessão,
    então a primeira chamada autenticada sai com `token` vazio e precisa
    abrir a sessão em vez de virar erro.
    """

    def api(self):
        calls = []

        def opener(request, timeout=None, follow=True):
            path = urlsplit(request.full_url).path
            token = {key.lower(): value
                     for key, value in request.header_items()}.get('token', '')
            calls.append((path, token))
            if path == '/comm/init':
                payload = {'code': 10000, 'result': {'user_info': {'token': 'JWT-NOVO'}}}
            elif path in ('/Home', '/HomeTopType', '/HotSearch'):
                payload = {'code': 10000, 'result': []}
            elif not token:
                payload = {'code': 10002, 'message': 'Token不能为空'}
            elif path == '/SearchV2':
                payload = {'code': 10000, 'result': {'movie_results': [
                    {'id': 123, 'vod_name': 'Filme Exemplo', 'vod_year': 2020}]}}
            else:
                payload = {'code': 10000, 'result': {
                    'id': 123, 'vod_name': 'Filme Exemplo', 'vod_year': 2020,
                    'vod_total': 1,
                    'vod_collection': [{'id': 9, 'collection': 1, 'title': '1',
                                        'vod_resolution': ['720'],
                                        'down_url': 'https://res.good-videos.net/a/'}]}}
            raw = (encrypted_json(payload) if payload['code'] in (10000, 20000)
                   else json.dumps(payload).encode())
            return plain_response_bytes(raw)
        return calls, opener

    def test_first_authenticated_call_opens_the_session(self):
        calls, opener = self.api()
        client = FilmoQuizClient(host='127.0.0.1:9', opener=opener)
        client._host_order = lambda: [client.host]
        self.assertEqual(client.token, '')
        self.assertEqual(client.detail(123)['vod_name'], 'Filme Exemplo')
        self.assertEqual(calls, [('/Detail', ''), ('/comm/init', ''),
                                 ('/Detail', 'JWT-NOVO')])
        self.assertEqual(client.token, 'JWT-NOVO')

    def test_token_is_reused_after_the_first_session(self):
        calls, opener = self.api()
        client = FilmoQuizClient(host='127.0.0.1:9', opener=opener)
        client._host_order = lambda: [client.host]
        client.detail(123)
        client.detail(123)
        # Segunda chamada não repete /comm/init.
        self.assertEqual([path for path, _ in calls],
                         ['/Detail', '/comm/init', '/Detail', '/Detail'])

    def test_public_route_never_spends_a_session(self):
        calls, opener = self.api()
        client = FilmoQuizClient(host='127.0.0.1:9', opener=opener)
        client._host_order = lambda: [client.host]
        client.init()
        self.assertEqual(client.token, 'JWT-NOVO')
        calls.clear()
        client.request('/Home', {})
        # /Home é público: sai sem token e sem renovar a sessão.
        self.assertEqual(calls, [('/Home', '')])

    def test_a_refused_init_does_not_loop(self):
        calls = []

        def opener(request, timeout=None, follow=True):
            calls.append(urlsplit(request.full_url).path)
            raw = json.dumps({'code': 10002, 'message': 'Token不能为空'}).encode()
            return plain_response_bytes(raw)
        client = FilmoQuizClient(host='127.0.0.1:9', opener=opener)
        client._host_order = lambda: [client.host]
        with self.assertRaises(FilmoQuizAuthError):
            client.detail(123)
        self.assertEqual(calls, ['/Detail', '/comm/init'])

    def test_adapter_opens_the_session_on_the_first_stream_request(self):
        calls, opener = self.api()
        client = FilmoQuizClient(host='127.0.0.1:9', opener=opener)
        client._host_order = lambda: [client.host]
        source = PoseidonSource()
        source._client = client
        source._overlay = EpisodeOverlay(persistent=False)
        self.assertEqual([row['url'] for row in source.streams('movie', '123')],
                         ['https://res.good-videos.net/a/720/hls/index.m3u8'])
        self.assertIn(('/comm/init', ''), calls)


if __name__ == '__main__':
    unittest.main()
