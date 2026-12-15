"""Cliente HTTP compartilhado com pooling de conexões.

O ``urllib.request`` do padrão nunca reaproveita conexões: cada chamada paga
DNS + handshake TCP + handshake TLS (1–4 RTTs, dezenas a centenas de ms).
Este módulo mantém um ``urllib3.PoolManager`` por processo — thread-safe — e
expõe ``open_request`` com a mesma forma de ``urlopen(request, timeout=…)``
usada no restante do código, incluindo o contexto ``with`` e a semântica de
``urllib.error.HTTPError`` para respostas ≥ 400.

Redirecionamentos são seguidos manualmente (máx. 5) para permitir validação
por salto em redirecionamentos. Em saltos entre origens, credenciais são removidas
e requisições com corpo não são reenviadas. Quando ``follow=False``, respostas
3xx/4xx/5xx viram ``HTTPError``, como no opener ``NoRedirect`` atual.
"""
import io
import threading
import time
import urllib.error
from urllib.parse import urljoin, urlsplit

import urllib3

_MAX_REDIRECTS = 5
_REDIRECT_DROP_BODY = (301, 302, 303)
_REDIRECT_KEEP_BODY = (307, 308)
_REDIRECT_SAFE_HEADERS = frozenset({
    'accept', 'accept-encoding', 'user-agent', 'range', 'if-range',
})
_SAFE_REDIRECT_METHODS = frozenset({'GET', 'HEAD', 'OPTIONS'})
# Orçamento total da chamada (todos os saltos somados). Sem ele, 5
# redirecionamentos lentos de 12 s = 72 s dentro de um worker cujo timeout do
# gunicorn é 60 s: o worker é morto no meio do trabalho e **todas** as
# requisições em andamento caem junto. O teto fica bem abaixo disso.
DEFAULT_TOTAL_TIMEOUT = 30.0
TOTAL_TIMEOUT_FACTOR = 2.5
DEFAULT_CONNECT_TIMEOUT = 5.0
DEFAULT_READ_TIMEOUT = 10.0

_lock = threading.Lock()
_pool = None


def _get_pool():
    global _pool
    with _lock:
        if _pool is None:
            # maxsize limita conexões ociosas retidas por host; a simultaneidade
            # é limitada nos executores e nas rotas, não por block=False.
            _pool = urllib3.PoolManager(
                num_pools=16, maxsize=8, block=False,
                # Uma chamada sem timeout explícito ainda precisa falhar de forma finita.
                timeout=urllib3.Timeout(connect=DEFAULT_CONNECT_TIMEOUT,
                                        read=DEFAULT_READ_TIMEOUT),
                retries=False,  # paridade com urlopen: sem retry automático
            )
        return _pool


def _total_budget(timeout, total_timeout):
    """Segundos disponíveis para a chamada inteira, saltos incluídos."""
    if total_timeout:
        return float(total_timeout)
    if isinstance(timeout, (int, float)) and timeout > 0:
        return min(float(timeout) * TOTAL_TIMEOUT_FACTOR + 5.0, DEFAULT_TOTAL_TIMEOUT)
    return DEFAULT_TOTAL_TIMEOUT


def _hop_timeout(timeout, remaining):
    """Timeout do salto atual, sempre limitado pelo orçamento que resta."""
    if isinstance(timeout, urllib3.Timeout):
        return timeout
    if isinstance(timeout, (int, float)) and timeout > 0:
        return min(float(timeout), remaining)
    return urllib3.Timeout(connect=min(DEFAULT_CONNECT_TIMEOUT, remaining),
                           read=min(DEFAULT_READ_TIMEOUT, remaining))


class _Response:
    """Envolve ``urllib3.HTTPResponse`` na interface de ``urlopen``."""

    def __init__(self, response, url):
        self._response = response
        self._url = url
        self._drained = False

    @property
    def status(self):
        return self._response.status

    @property
    def reason(self):
        return self._response.reason

    @property
    def headers(self):
        return self._response.headers

    @property
    def url(self):
        return self._url

    def geturl(self):
        return self._url

    def read(self, amount=-1):
        data = self._response.read(amount)
        # ``read(n)`` devolve menos que ``n`` somente no fim do corpo; nesse
        # caso a conexão pode voltar ao pool em ``__exit__``.
        if amount == -1 or len(data) < amount:
            self._drained = True
        return data

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def close(self):
        response = self._response
        self._response = None
        if response is None:
            return
        try:
            if self._drained:
                response.release_conn()
            else:
                # Corpo parcial: descarta a conexão para não reutilizá-la suja.
                response.close()
        except Exception:
            pass


def _http_error(url, status, reason, headers, body):
    return urllib.error.HTTPError(url, status, reason or '', headers,
                                  io.BytesIO(body or b''))


def _origin(url):
    """Tupla de origem HTTP; portas implícitas e explícitas padrão são iguais."""
    try:
        parts = urlsplit(url)
        scheme = parts.scheme.lower()
        host = (parts.hostname or '').lower().rstrip('.')
        if not host:
            return None
        port = parts.port
        if port is None:
            port = 443 if scheme == 'https' else 80 if scheme == 'http' else None
        return scheme, host, port
    except ValueError:
        return None


def _same_origin(left, right):
    origin = _origin(left)
    return origin is not None and origin == _origin(right)


def _perform(method, url, body, headers, timeout, follow, total_timeout=None):
    request_url = url
    deadline = time.monotonic() + _total_budget(timeout, total_timeout)
    for _ in range(_MAX_REDIRECTS + 1):
        pool = _get_pool()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            # Cadeia de saltos lenta demais: interrompe antes de estourar o
            # timeout do worker (que derrubaria todas as requisições do processo).
            raise urllib.error.URLError('Tempo total da requisição esgotado')
        try:
            response = pool.request(method, request_url, body=body, headers=headers,
                                    timeout=_hop_timeout(timeout, remaining),
                                    redirect=False, preload_content=False)
        except urllib3.exceptions.HTTPError as exc:
            # Paridade com urlopen: falhas de transporte viram URLError (que é
            # OSError), mantendo os tratamentos de erro dos chamadores.
            raise urllib.error.URLError(str(exc)) from exc
        status = response.status
        if status in _REDIRECT_DROP_BODY + _REDIRECT_KEEP_BODY:
            location = response.headers.get('Location')
            if not follow or not location:
                # Sem seguir (ou 3xx sem Location): resposta final; o chamador
                # aplica sua política de erro, como o urlopen faz com HTTPError.
                return _Response(response, request_url), status

            target = urljoin(request_url, location)
            next_method, next_body = method, body
            next_headers = dict(headers or {})
            if status in _REDIRECT_DROP_BODY:
                next_method, next_body = 'GET', None
                next_headers = {key: value for key, value in next_headers.items()
                                if key.lower() not in ('content-length', 'content-type')}

            same_origin = _same_origin(request_url, target)
            reason, response_headers = response.reason, response.headers
            response.close()
            if not same_origin:
                # Nunca reenviar credenciais ou payloads de escrita para outra
                # origem. GET/HEAD/OPTIONS podem seguir só com headers neutros.
                if next_method not in _SAFE_REDIRECT_METHODS or next_body is not None:
                    raise _http_error(request_url, status, reason, response_headers, b'')
                next_headers = {key: value for key, value in next_headers.items()
                                if key.lower() in _REDIRECT_SAFE_HEADERS}

            method, body, headers = next_method, next_body, next_headers
            request_url = target
            continue
        wrapped = _Response(response, request_url)
        if status >= 400:
            try:
                error_body = response.read(65536)
            except Exception:
                error_body = b''
            wrapped.close()
            raise _http_error(request_url, status, response.reason,
                              response.headers, error_body)
        return wrapped, status
    raise urllib.error.URLError('Excedido o limite de redirecionamentos')


def open_request(request, timeout=None, follow=True, total_timeout=None):
    """Abre ``request`` (``urllib.request.Request``) reaproveitando conexões.

    ``timeout`` vale por salto; ``total_timeout`` (padrão derivado de
    ``timeout``) vale para a chamada inteira, redirecionamentos incluídos.
    """
    method = request.get_method()
    url = request.full_url
    body = request.data
    headers = dict(request.header_items())
    # Preserve solicitações explícitas e downloads parciais; urllib3 decodifica
    # gzip e Brotli automaticamente na leitura das respostas dos provedores.
    if not any(key.lower() in ('accept-encoding', 'range') for key in headers):
        headers = {'Accept-Encoding': 'br, gzip', **headers}
    wrapped, status = _perform(method, url, body, headers, timeout,
                               follow, total_timeout)
    if not follow and status >= 300:
        # Sem seguir: 3xx/4xx/5xx viram HTTPError, como no opener NoRedirect.
        reason, hdrs = wrapped.reason, wrapped.headers
        try:
            error_body = wrapped.read(65536)
        finally:
            wrapped.close()
        raise _http_error(url, status, reason, hdrs, error_body)
    return wrapped


def reset_pool():
    """Descarta as conexões ociosas do pool (uso em testes/shutdown)."""
    global _pool
    with _lock:
        if _pool is not None:
            _pool.clear()
            _pool = None
