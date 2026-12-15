"""Consulta metadados e catálogos IMDb do Cinemeta."""
import json
import re
import threading
import time

from urllib.parse import quote
from urllib.error import HTTPError
from urllib.request import Request

from .http import open_request as urlopen

# Circuito simples: após uma falha de rede, novas chamadas falham em <1 ms
# durante a janela de cooldown em vez de prender a thread no timeout completo.
_FAIL_LOCK = threading.Lock()
_FAIL_UNTIL = 0.0
_COOLDOWN = 8.0


def _blocked():
    with _FAIL_LOCK:
        return time.monotonic() < _FAIL_UNTIL


def _trip():
    global _FAIL_UNTIL
    with _FAIL_LOCK:
        _FAIL_UNTIL = time.monotonic() + _COOLDOWN


def _reset():
    global _FAIL_UNTIL
    with _FAIL_LOCK:
        _FAIL_UNTIL = 0.0


def lookup(kind, imdb_id):
    """Metadados do Cinemeta, com cache que **não** guarda falha.

    ``lru_cache`` sobre a função inteira prendia a exceção: uma queda de rede de
    um segundo inutilizava aquele ``tt`` para sempre (o resultado negativo ficava
    cacheado e nunca era refeito). Como todas as fontes dependem do título, a
    addon parava de puxar e continuava parada depois que a rede voltava.

    Aqui só o **sucesso** é guardado, e numa estrutura própria com TTL: falha
    volta a ser tentada na próxima chamada.
    """
    if kind not in ('movie', 'series') or not re.fullmatch(r'tt\d{1,12}', imdb_id):
        raise ValueError('Identificador inválido')
    cached = _cache_get(kind, imdb_id)
    if cached is not None:
        return cached
    meta = _fetch(kind, imdb_id)
    _cache_put(kind, imdb_id, meta)
    return meta


_CACHE = {}
_CACHE_LOCK = threading.Lock()
_CACHE_TTL = 6 * 3600.0


def _cache_get(kind, imdb_id):
    key = (kind, imdb_id)
    with _CACHE_LOCK:
        entry = _CACHE.get(key)
        if not entry:
            return None
        if entry[1] < time.monotonic():
            _CACHE.pop(key, None)
            return None
        return entry[0]


def _cache_put(kind, imdb_id, meta):
    key = (kind, imdb_id)
    with _CACHE_LOCK:
        if len(_CACHE) >= 512:
            # Descarte simples: o cache é só economia de rede, não contrato.
            _CACHE.clear()
        _CACHE[key] = (meta, time.monotonic() + _CACHE_TTL)


def _fetch(kind, imdb_id):
    if _blocked():
        raise RuntimeError('Cinemeta temporariamente indisponível')
    url = f'https://v3-cinemeta.strem.io/meta/{kind}/{imdb_id}.json'
    request = Request(url, headers={'User-Agent': 'Kydra-Stremio-Addon/1.0'})
    try:
        with urlopen(request, timeout=5) as response:
            payload = json.load(response)
    except HTTPError:
        raise  # erro 4xx/5xx do cliente não abre o circuito
    except OSError:
        _trip()
        raise
    _reset()
    meta = payload.get('meta') or {}
    if not isinstance(meta, dict) or not isinstance(meta.get('name'), str) or not meta['name'].strip():
        raise ValueError('Metadados indisponíveis')
    return meta


def search(kind, query):
    """Busca independente de fonte, com IDs IMDb para resolução dos streams."""
    if kind not in ('movie', 'series') or not isinstance(query, str) or not query.strip():
        return []
    query = query.strip()[:100]
    if _blocked():
        raise RuntimeError('Cinemeta temporariamente indisponível')
    url = f'https://v3-cinemeta.strem.io/catalog/{kind}/top/search={quote(query, safe="")}.json'
    request = Request(url, headers={'User-Agent': 'Kydra-Stremio-Addon/1.0'})
    try:
        with urlopen(request, timeout=5) as response:
            body = response.read(1_000_001)
    except HTTPError:
        raise  # erro 4xx/5xx do cliente não abre o circuito
    except OSError:
        _trip()
        raise
    _reset()
    if len(body) > 1_000_000:
        raise ValueError('Catálogo excede o limite')
    payload = json.loads(body)
    rows = payload.get('metas') if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return []
    items, seen = [], set()
    for row in rows[:100]:
        if not isinstance(row, dict):
            continue
        identifier, name = row.get('id'), row.get('name')
        if (not isinstance(identifier, str) or not re.fullmatch(r'tt\d{1,12}', identifier)
                or identifier in seen or row.get('type') != kind or not isinstance(name, str) or not name.strip()):
            continue
        seen.add(identifier)
        item = {'id': identifier, 'type': kind, 'name': name.strip()}
        for key in ('poster', 'background', 'releaseInfo', 'description', 'imdbRating'):
            if isinstance(row.get(key), str) and len(row[key]) <= 4000:
                item[key] = row[key]
        items.append(item)
    return items
