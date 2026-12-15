"""Enriquecimento opcional de identificadores IMDb com metadados do TMDB."""
import json
import os
import re
import threading
import time

from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request

from .env_keys import find_key
from .http import open_request as urlopen

# Fail-fast após falha de rede: durante uma queda do TMDB, as chamadas
# seguintes retornam em <1 ms em vez de esperar o timeout completo.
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


def _request(path, key, **extra):
    if _blocked():
        raise RuntimeError('TMDB temporariamente indisponível')
    params = urlencode({'api_key': key, 'language': 'pt-BR', **extra})
    request = Request(f'https://api.themoviedb.org/3/{path}?{params}',
                      headers={'Accept': 'application/json', 'User-Agent': 'Kydra-Stremio-Addon/1.0'})
    try:
        with urlopen(request, timeout=4) as response:
            payload = json.load(response)
    except HTTPError:
        raise  # erro 4xx/5xx do cliente não abre o circuito
    except OSError:
        _trip()
        raise
    _reset()
    return payload


def _api_key():
    """Chave do TMDB do ambiente (canônica ou nome próximo no painel)."""
    return find_key(('TMDB',), ('TMDB_API_KEY', 'TMDB_KEY'))[1]


def configured():
    """``True`` quando há chave do TMDB no ambiente."""
    return bool(_api_key())


def _lookup(kind, imdb_id, key):
    data = _request(f'find/{imdb_id}', key, external_source='imdb_id')
    entries = data.get('movie_results' if kind == 'movie' else 'tv_results') or []
    if not entries:
        return None
    entry = entries[0]
    result = {'id': entry.get('id'), 'titles': [], 'images': [], 'year': ''}
    def add_title(value):
        if isinstance(value, str) and value.strip() and value.strip() not in result['titles']:
            result['titles'].append(value.strip())
    for field in ('title', 'original_title', 'name', 'original_name'):
        add_title(entry.get(field))
    for field in ('poster_path', 'backdrop_path'):
        if entry.get(field):
            result['images'].append(entry[field])
    date = entry.get('release_date') or entry.get('first_air_date') or ''
    result['year'] = str(date)[:4]
    # Falhas nesta requisição não invalidam os dados já obtidos por IMDb.
    try:
        media_type = 'movie' if kind == 'movie' else 'tv'
        detail = _request(f'{media_type}/{int(entry["id"])}', key,
                          append_to_response='alternative_titles,translations')
        alternative = detail.get('alternative_titles') or {}
        for row in (alternative.get('titles') or alternative.get('results') or []):
            add_title(row.get('title'))
        for row in (detail.get('translations') or {}).get('translations', []):
            # `pt` cobre também `pt-BR`/`pt-PT`: o catálogo das fontes usa o
            # título brasileiro, que o TMDB guarda como `pt` + região `BR`.
            if str(row.get('iso_639_1') or '').lower().startswith('pt') \
                    or row.get('iso_639_1') == 'en':
                translated = row.get('data') or {}
                add_title(translated.get('title') or translated.get('name'))
    except Exception:
        pass
    return result


def lookup(kind, imdb_id):
    if kind not in ('movie', 'series') or not re.fullmatch(r'tt\d{1,12}', imdb_id):
        raise ValueError('Identificador inválido')
    key = _api_key()
    return _lookup(kind, imdb_id, key) if key else None
