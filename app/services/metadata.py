"""Combina metadados independentes sem impedir a resolução quando um serviço falha."""
from . import cinemeta, tmdb
from .executor import BoundedExecutor

# Isolado do executor de fontes: uma API lenta não bloqueia as fontes prioritárias.
_TMDB_POOL = BoundedExecutor(workers=1, capacity=2)


def lookup(kind, imdb_id):
    future = _TMDB_POOL.submit(tmdb.lookup, kind, imdb_id)
    try:
        meta = dict(cinemeta.lookup(kind, imdb_id))
    except Exception:
        meta = {}
    try:
        found = (future.result(timeout=8) or {}) if future is not None else {}
    except Exception:
        if future is not None:
            future.cancel()
        found = {}
    if found.get('id'):
        meta['tmdb_id'] = found['id']
    titles = found.get('titles') or []
    if not meta.get('name') and titles:
        meta['name'] = titles[0]
    meta['alternative_titles'] = titles
    meta['image_paths'] = found.get('images') or []
    if not meta.get('releaseInfo') and found.get('year'):
        meta['releaseInfo'] = found['year']
    return meta
