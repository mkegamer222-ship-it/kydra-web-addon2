"""Cliente do addon BXStreams: stream-only, IDs IMDb e limite de 10 buscas/min.

O contrato foi observado em 09–10/12/2026 e está documentado no pacote
 BXStreams enviado pelo usuário (``google_drive/bxstreams-extract/docs/API.md``):

* ``GET /stream/{movie|series}/{tt…}.json`` devolve itens MP4 diretos; os dois
  itens promocionais têm ``externalUrl`` e são descartados pelo adaptador.
* Limite rígido de **10 buscas por minuto por IP**: 429 com ``Retry-After`` e,
  se o cliente insistir, 403 que bloqueia o IP por 600 s. Este cliente evita
  estourar a cota na origem — espaça as consultas em ``MIN_INTERVAL`` segundos,
  entra em cooldown ao receber 429/403 e responde vazio em falha de rede.
* As URLs rotam entre chamadas, mas continuam válidas por minutos; o resultado
  fica em cache curto (``CACHE_TTL``) para reabrir o mesmo título sem gastar
  cota, por tempo curto demais para os tokens expirarem.
"""
import json
import re
import threading
import time
from functools import partial
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request

from ...services.http import open_request

BASE = 'https://bxteam.cloud'
TIMEOUT = 10
MIN_INTERVAL = 6.0        # 10 buscas/min → ≥6 s entre consultas ao mesmo IP
BLOCK_SECONDS = 600.0     # o 403 pós-429 dura 600 s
DEFAULT_RETRY_AFTER = 60.0
CACHE_TTL = 120.0
MAX_CACHE = 64
MAX_RESPONSE = 1_000_000
# Gramática do id da origem: tt com 7+ dígitos; série exige :S:E completo.
IMDB = re.compile(r'tt\d{7,}')
EPISODE = re.compile(r'tt\d{7,}:\d{1,3}:\d{1,4}')


def _retry_after(headers):
    try:
        return max(1.0, float(headers.get('Retry-After')))
    except (AttributeError, TypeError, ValueError):
        return DEFAULT_RETRY_AFTER


class Client:
    """``streams(kind, identifier)`` com espaçamento, cooldown e cache curto."""

    def __init__(self, opener=None, clock=time.monotonic, sleep=time.sleep):
        # follow=False: 3xx/4xx/5xx chegam como HTTPError com status legível.
        self._open = opener or partial(open_request, follow=False)
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()       # serializa cota + consulta
        self._cache_lock = threading.Lock()
        self._last = 0.0
        self._blocked_until = 0.0
        self._cache = {}

    def streams(self, kind, identifier):
        if kind not in ('movie', 'series'):
            return []
        identifier = str(identifier or '')
        if not (EPISODE if kind == 'series' else IMDB).fullmatch(identifier):
            return []
        key = (kind, identifier)
        with self._cache_lock:
            entry = self._cache.get(key)
            if entry and entry[0] > self._clock():
                return list(entry[1])
        with self._lock:
            if self._clock() < self._blocked_until:
                return []
            # Quem dormiu na fila pode ter sido atendido por outro chamador.
            with self._cache_lock:
                entry = self._cache.get(key)
                if entry and entry[0] > self._clock():
                    return list(entry[1])
            wait = self._last + MIN_INTERVAL - self._clock()
            if wait > 0:
                self._sleep(wait)
            rows = self._fetch(kind, identifier)
            if rows is None:
                return []
            with self._cache_lock:
                if len(self._cache) >= MAX_CACHE:
                    self._cache.clear()
                self._cache[key] = (self._clock() + CACHE_TTL, rows)
            return list(rows)

    def _fetch(self, kind, identifier):
        """Executa a consulta já espaçada; itens com URL ou ``None`` em falha."""
        # Conta como tentativa mesmo em falha de transporte: o servidor conta
        # a requisição, não o resultado.
        self._last = self._clock()
        url = f'{BASE}/stream/{kind}/{quote(identifier, safe=":")}.json'
        request = Request(url, headers={'Accept': 'application/json',
                                        'User-Agent': 'Mozilla/5.0'})
        try:
            with self._open(request, timeout=TIMEOUT) as response:
                data = response.read(MAX_RESPONSE + 1)
        except HTTPError as exc:
            # 429: respeita o descanso do servidor; 403: bloqueio de 600 s.
            # Outros status (5xx, 302) só falham a chamada atual.
            if exc.code == 429:
                self._blocked_until = self._clock() + _retry_after(exc.headers) + 1.0
            elif exc.code == 403:
                self._blocked_until = self._clock() + BLOCK_SECONDS
            return None
        except Exception:
            return None
        if len(data) > MAX_RESPONSE:
            return None
        try:
            payload = json.loads(data)
        except (TypeError, ValueError):
            return None
        items = payload.get('streams') if isinstance(payload, dict) else None
        if not isinstance(items, list):
            return None
        # Itens sem URL são os cartões promocionais (externalUrl) da origem.
        return [item for item in items if isinstance(item, dict) and item.get('url')]
