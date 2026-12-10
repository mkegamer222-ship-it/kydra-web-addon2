import os
import threading

from flask import Flask, g, jsonify
from werkzeug.middleware.proxy_fix import ProxyFix
from .services.cache import BoundedCache
from .services.compression import install_compression
from .services.diskcache import DiskCache, disk_cache_enabled
from .services.executor import BoundedExecutor
from .security.http import install_security
from .routes import bp
from .providers.registry import get_sources
from .warmup import start_warmup


def create_app(sources=None):
    app = Flask(__name__)
    # Apenas habilitar se houver proxy confiável que acrescente X-Forwarded-For.
    proxy_hops = int(os.environ.get('TRUST_PROXY_HOPS', '0'))
    if proxy_hops < 0 or proxy_hops > 5:
        raise ValueError('TRUST_PROXY_HOPS deve estar entre 0 e 5')
    if proxy_hops:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=proxy_hops)
    app.config.update(STREAM_RATE_LIMIT=30, METADATA_RATE_LIMIT=90, MEDIA_RATE_LIMIT=600, GLOBAL_RATE_LIMIT=240, TRUST_PROXY_HOPS=proxy_hops, SEND_FILE_MAX_AGE_DEFAULT=3600, ENABLE_CATALOGS=False)
    # Chaves em ordem de inserção: dispensa ordenação a cada jsonify.
    app.json.sort_keys = False

    install_security(app)
    install_compression(app)
    # Render Free tem RAM/CPU limitadas: manter carga de I/O concorrente limitada
    # e reservar threads WSGI para health, estáticos e relay (8 threads no total).
    app.extensions['heavy_gate'] = threading.BoundedSemaphore(5)
    # Cache em disco (KYDRA_DISK_CACHE=1): busca/metadados sobrevivem a
    # reinícios do processo. Um DiskCache compartilhado, uma conexão SQLite.
    # URLs de stream e playlists ficam de fora — os tokens expiram em minutos.
    disk = DiskCache() if disk_cache_enabled() else None
    app.extensions['disk_cache'] = disk
    app.extensions['catalog_cache'] = BoundedCache(
        ttl=60, capacity=64, disk=disk, disk_ttl=6 * 3600, disk_ns='catalog')
    app.extensions['metadata_cache'] = BoundedCache(
        ttl=30, capacity=128, wait=5, disk=disk, disk_ttl=24 * 3600, disk_ns='metadata')
    app.extensions['source_meta_cache'] = BoundedCache(
        ttl=600, capacity=256, wait=5, disk=disk, disk_ttl=24 * 3600, disk_ns='srcmeta')
    # Playlists do relay são pequenas e voláteis: TTL de 2 s, corpos grandes
    # (≤ 256 KB) nunca retidos por mais do que o TTL exige.
    app.extensions['relay_playlist_cache'] = BoundedCache(
        ttl=2, capacity=32, wait=8, max_value_bytes=262_144)
    # Capacidade maior que as fontes simultâneas evita descartar trabalho em
    # rajadas; o nº de workers cobre as 3 fontes prioritárias em paralelo.
    app.extensions['source_executor'] = BoundedExecutor(workers=5, capacity=8)
    app.extensions['secondary_executor'] = BoundedExecutor(workers=1, capacity=1)
    app.extensions['metadata_executor'] = BoundedExecutor(workers=1, capacity=4)
    app.config['SOURCE_WAIT_SECONDS'] = 25
    app.config['CATALOG_WAIT_SECONDS'] = 15
    app.config['SECONDARY_WAIT_SECONDS'] = 13
    app.config['METADATA_WAIT_SECONDS'] = 10

    @app.before_request
    def limit_expensive_requests():
        from flask import request
        expensive_paths = ('/meta/', '/stream/')
        if app.config.get('ENABLE_CATALOGS', False):
            expensive_paths += ('/catalog/',)
        if request.method == 'GET' and request.path.startswith(expensive_paths):
            if not app.extensions['heavy_gate'].acquire(blocking=False):
                response = jsonify(error='Serviço ocupado; tente novamente')
                response.status_code = 503
                response.headers['Retry-After'] = '2'
                return response
            g.heavy_gate_acquired = True

    @app.teardown_request
    def release_expensive_request(error):
        if g.pop('heavy_gate_acquired', False):
            app.extensions['heavy_gate'].release()

    app.config['SOURCES'] = get_sources() if sources is None else sources
    # Slot estável por fonte para as chaves de cache em disco: prefixo quando
    # existe, senão Classe#n (único entre instâncias iguais, determinístico
    # entre reinícios — a ordem da lista não muda).
    _slots = {}
    for _source in app.config['SOURCES']:
        _cls = type(_source).__name__
        _order = _slots.get(_cls, 0)
        _slots[_cls] = _order + 1
        _source._cache_slot = getattr(_source, 'prefix', None) or f'{_cls}#{_order}'
    app.register_blueprint(bp)

    @app.errorhandler(Exception)
    def handle_error(error):
        from werkzeug.exceptions import HTTPException
        if isinstance(error, HTTPException):
            return jsonify(error=error.name), error.code
        app.logger.error('Erro interno ao processar requisição (%s)', type(error).__name__)
        return jsonify(error='Serviço temporariamente indisponível'), 503

    # Opt-in (KYDRA_WARMUP=1): aquece fontes externas antes do 1º usuário.
    start_warmup(app)

    return app
