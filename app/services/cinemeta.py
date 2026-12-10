"""Consulta metadados IMDb do catálogo Cinemeta para localizar conteúdo nas fontes."""
import json
import re
import threading
import time
from functools import lru_cache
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


@lru_cache(maxsize=512)
def lookup(kind, imdb_id):
    if kind not in ('movie', 'series') or not re.fullmatch(r'tt\d{1,12}', imdb_id):
        raise ValueError('Identificador inválido')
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
