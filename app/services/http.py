"""Cliente HTTP compartilhado com pooling de conexões.

O ``urllib.request`` do padrão nunca reaproveita conexões: cada chamada paga
DNS + handshake TCP + handshake TLS (1–4 RTTs, dezenas a centenas de ms).
Este módulo mantém um ``urllib3.PoolManager`` por processo — thread-safe — e
expõe ``open_request`` com a mesma forma de ``urlopen(request, timeout=…)``
usada no restante do código, incluindo o contexto ``with`` e a semântica de
``urllib.error.HTTPError`` para respostas ≥ 400.

Redirecionamentos são seguidos manualmente (máx. 5) para permitir validação
por salto no relay de mídia; quando ``follow=False`` qualquer 3xx/4xx/5xx
vira ``HTTPError``, como no opener ``NoRedirect`` atual.
"""
import io
import threading
import urllib.error
from urllib.parse import urljoin

import urllib3

_MAX_REDIRECTS = 5
_REDIRECT_DROP_BODY = (301, 302, 303)
_REDIRECT_KEEP_BODY = (307, 308)

_lock = threading.Lock()
_pool = None


def _get_pool():
    global _pool
    with _lock:
        if _pool is None:
            # Um pool por processo; maxsize cobre os executores (5 workers de
            # fonte + 2 de metadados) sem descartar conexões sob rajada.
            _pool = urllib3.PoolManager(
                num_pools=16, maxsize=8, block=False,
                timeout=urllib3.Timeout(connect=5.0, read=None),
                retries=False,  # paridade com urlopen: sem retry automático
            )
        return _pool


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


def _perform(method, url, body, headers, timeout, validator, follow):
    request_url = url
    for _ in range(_MAX_REDIRECTS + 1):
        pool = _get_pool()
        try:
            response = pool.request(method, request_url, body=body, headers=headers,
                                    timeout=timeout, redirect=False,
                                    preload_content=False)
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
            # Descarta o corpo do redirecionamento antes de reemitir.
            response.close()
            target = urljoin(request_url, location)
            if validator is not None and not validator(target):
                raise ValueError('Redirecionamento não permitido')
            if status in _REDIRECT_DROP_BODY:
                method, body = 'GET', None
                headers = {key: value for key, value in (headers or {}).items()
                           if key.lower() not in ('content-length', 'content-type')}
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
        if validator is not None and not validator(request_url):
            wrapped.close()
            raise ValueError('URL não permitida')
        return wrapped, status
    raise urllib.error.URLError('Excedido o limite de redirecionamentos')


def open_request(request, timeout=None, follow=True, validator=None):
    """Abre ``request`` (``urllib.request.Request``) reaproveitando conexões."""
    method = request.get_method()
    url = request.full_url
    body = request.data
    headers = dict(request.header_items())
    wrapped, status = _perform(method, url, body, headers, timeout, validator, follow)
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


# Sinaliza ao relay que este opener aceita validação por salto (``validator``).
open_request.accepts_validator = True
