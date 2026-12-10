"""Cliente mínimo do addon da fonte, limitado aos links de reprodução.

O contrato (manifest/catalog/meta/stream) foi observado em 02/12/2026. O stream
aceita IDs IMDb (``tt...`` e ``tt...:S:E``) e devolve URLs ``/p/<token>.mp4``
assinadas, que expiram e são rotativas. Não há HLS, legenda nem chave de API:
o identificador da configuração é uma chave opaca embutida no caminho.
"""
import json
import os
import re
from functools import partial
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, Request

from ...services.http import open_request

FREE_BASE = 'https://addon.fastcine.cc'
VIP_BASE = 'https://vip.fastcine.cc'
DEFAULT_KEY = 'trmk5et7'
MAX_RESPONSE = 1_000_000
TIMEOUT = 6
KEY = re.compile(r'[a-z0-9]{6,16}')
IMDB = re.compile(r'tt\d{1,12}')
EPISODE = re.compile(r'tt\d{1,12}:\d{1,3}:\d{1,4}')


def normalize_key(value):
    """Aceita ``chave``, ``c:chave`` ou ``v:chave``; devolve ``(host, chave)``."""
    raw = str(value or '').strip().strip('/')
    kind = 'vip' if raw.startswith('v:') else 'free'
    if raw[:2] in ('c:', 'v:'):
        raw = raw[2:]
    if not KEY.fullmatch(raw):
        return None
    # A chave VIP repete o mesmo contrato no host de assinantes.
    return (VIP_BASE if kind == 'vip' else FREE_BASE), raw


def _read(response):
    data = response.read(MAX_RESPONSE + 1)
    if len(data) > MAX_RESPONSE:
        raise ValueError('Resposta da fonte muito grande')
    return data


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Client:
    def __init__(self, key=None, opener=None):
        found = normalize_key(key or os.environ.get('LIGEIRINHO_KEY') or DEFAULT_KEY)
        if found is None:
            raise ValueError('Chave da fonte inválida')
        self.base, self.key = found
        # Nunca seguir redirecionamentos para endereços arbitrários; o pool
        # reaproveita a conexão entre consultas do mesmo host.
        self._open = opener or partial(open_request, follow=False)

    @property
    def origin(self):
        return self.base

    def _get(self, path):
        request = Request(f'{self.base}{path}',
                          headers={'User-Agent': 'Mozilla/5.0', 'Accept': 'application/json'})
        with self._open(request, timeout=TIMEOUT) as response:
            if getattr(response, 'status', 200) != 200:
                return None
            data = _read(response)
        if len(data) > MAX_RESPONSE:
            raise ValueError('Resposta da fonte muito grande')
        return json.loads(data)

    def streams(self, kind, identifier):
        """Consulta ``/stream``; o servidor já aceita o ID IMDb e o par S:E."""
        identifier = str(identifier or '')
        if kind not in ('movie', 'series') or not (EPISODE if kind == 'series' else IMDB).fullmatch(identifier):
            return []
        data = self._get(f'/c/{self.key}/stream/{kind}/{quote(identifier, safe=":")}.json')
        rows = data.get('streams') if isinstance(data, dict) else None
        return rows if isinstance(rows, list) else []
