import os
import threading

from flask import Flask, g, jsonify
from werkzeug.middleware.proxy_fix import ProxyFix
from .services.admission import Admission, Gate, SerialGate
from .services.breaker import BreakerSet
from .services.bandwidth import install_bandwidth_meter
from .services.cache import BoundedCache
from .services.compression import install_compression
from .services.diskcache import DiskCache, disk_cache_enabled
from .services.remote_cache import RemoteCache, LayeredCache
from .services.executor import BoundedExecutor
from .services.static_cache import install_static_cache
from .security.http import install_security
from .routes import bp, _source_health
from .providers.registry import get_sources
from .warmup import start_warmup


def _env_number(name, default, minimum, maximum, cast=float):
    """Ajuste opcional por ambiente, sempre preso a limites seguros."""
    raw = os.environ.get(name, '').strip()
    if not raw:
        return default
    try:
        value = cast(raw)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, value))


def _env_flag(name, default=False):
    raw = os.environ.get(name, '').strip().lower()
    if not raw:
        return default
    return raw in ('1', 'true', 'yes', 'on')


def create_app(sources=None):
    app = Flask(__name__)
    # JSON HTTP é UTF-8: não expanda acentos e emoji em sequências \\uXXXX.
    app.json.ensure_ascii = False
    app.json.compact = True
    # Apenas habilitar se houver proxy confiável que acrescente X-Forwarded-For.
    proxy_hops = int(os.environ.get('TRUST_PROXY_HOPS', '0'))
    if proxy_hops < 0 or proxy_hops > 5:
        raise ValueError('TRUST_PROXY_HOPS deve estar entre 0 e 5')
    # Na Vercel o TLS termina na borda; preserve HTTPS nos links gerados.
    # A confiança no IP encaminhado continua opt-in e independente do esquema.
    vercel = bool(os.environ.get('VERCEL'))
    if proxy_hops or vercel:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=proxy_hops, x_proto=1 if vercel else 0)

    # -- Dimensionamento (Render Free: 1 worker, 8 threads, 0,1 CPU, 512 MB) --
    # O portão das requisições caras deixa capacidade para responder /health,
    # / e /status mesmo sob pressão total.
    # O porteiro de carga existe para conter abuso, não para recusar uso
    # normal. Com 5 vagas / 0,25 s / fila 2 ele devolvia 503 para metade dos
    # pedidos de uma rajada (medido: 5 de 10) — e 503 no Stremio aparece como
    # "nenhuma fonte". O limite efetivo de trabalho continua sendo o pool de
    # fontes; aqui a fila é quem absorve o pico.
    heavy_permits = int(_env_number('KYDRA_HEAVY_PERMITS', 16, 1, 32, int))
    gate_wait = _env_number('KYDRA_GATE_WAIT', 5.0, 0.0, 10.0)
    gate_waiters = int(_env_number('KYDRA_GATE_WAITERS', 16, 0, 32, int))
    slow_seconds = _env_number('KYDRA_SLOW_SECONDS', 4.0, 0.5, 30.0)
    global_idle = int(_env_number('GLOBAL_RATE_LIMIT_IDLE', 480, 0, 6000, int))

    app.config.update(
        STREAM_RATE_LIMIT=int(_env_number('KYDRA_STREAM_RATE_LIMIT', 12, 1, 600, int)),
        METADATA_RATE_LIMIT=int(_env_number('KYDRA_METADATA_RATE_LIMIT', 45, 1, 1200, int)),
        GLOBAL_RATE_LIMIT=int(_env_number('KYDRA_GLOBAL_RATE_LIMIT', 240, 1, 6000, int)),
        GLOBAL_RATE_LIMIT_IDLE=global_idle,
        STATUS_RATE_LIMIT=30,
        PUBLIC_RATE_LIMIT=int(_env_number('KYDRA_PUBLIC_RATE_LIMIT', 90, 1, 10000, int)),
        PUBLIC_GLOBAL_RATE_LIMIT=int(_env_number('KYDRA_PUBLIC_GLOBAL_RATE_LIMIT', 300, 1, 10000, int)),
        ALLOWED_ADDON_ORIGINS=frozenset(value.strip().lower() for value in
                                        os.environ.get('KYDRA_ALLOWED_ADDON_ORIGINS', '').split(',')
                                        if value.strip()),
        TRUST_PROXY_HOPS=proxy_hops,
        SEND_FILE_MAX_AGE_DEFAULT=86400,
        ENABLE_CATALOGS=_env_flag('KYDRA_CATALOGS', True),
        # Anunciar o catálogo no manifest é separado de servi-lo: o manifest é
        # o contrato visível para o Stremio, e anunciar `kydra-search` expõe a
        # busca nas instalações. Pode ser desligado por env.
        ANNOUNCE_CATALOGS=_env_flag('KYDRA_ANNOUNCE_CATALOGS', True),
        KYDRA_STATUS=_env_flag('KYDRA_STATUS', True),
        HEAVY_PERMITS=heavy_permits,
    )

    # -- Admissão de carga ---------------------------------------------------
    # Portões limitados com espera curta: rajadas são absorvidas, e o excesso é
    # recusado na hora (503 + Retry-After) em vez de formar fila invisível.
    heavy_semaphore = threading.BoundedSemaphore(heavy_permits)
    admission = Admission(slow_seconds=slow_seconds)
    admission.register(Gate(heavy_semaphore, 'heavy', heavy_permits, wait=gate_wait,
                            max_waiters=gate_waiters))
    # Mantido como semáforo bruto em ``extensions`` (contrato dos testes de
    # capacidade); a ``Admission`` é quem o mede e o usa.
    app.extensions['heavy_gate'] = heavy_semaphore
    app.extensions['admission'] = admission

    # -- Resiliência das dependências ---------------------------------------
    # Disjuntor por fonte/serviço: durante uma queda, as chamadas falham em
    # microssegundos e a capacidade fica com as fontes saudáveis.
    app.extensions['breakers'] = BreakerSet(
        failures=int(_env_number('KYDRA_BREAKER_FAILURES', 3, 1, 20, int)),
        cooldown=_env_number('KYDRA_BREAKER_COOLDOWN', 20.0, 1.0, 300.0),
        max_cooldown=_env_number('KYDRA_BREAKER_MAX_COOLDOWN', 180.0, 5.0, 900.0),
        # Acima do prazo normal das fontes (18–20 s): só marca como "lenta" uma
        # chamada que estourou o esperado, não uma busca legítima do ZappTV.
        slow_seconds=_env_number('KYDRA_BREAKER_SLOW_SECONDS', 25.0, 0.0, 120.0),
    )
    # Fontes que se serializam internamente (lock próprio durante I/O) ganham
    # um portão de uma vaga: ninguém ocupa worker só para esperar o lock delas.
    serial_wait = _env_number('KYDRA_SERIAL_WAIT', 0.2, 0.0, 3.0)
    app.extensions['serial_gates'] = {}
    app.extensions['serial_gate_wait'] = serial_wait

    # Registrado primeiro: after_request roda em ordem inversa e mede bytes
    # depois da compressão. Diagnóstico opt-in, sem URLs, IDs ou IPs.
    if _env_flag('KYDRA_BANDWIDTH_METRICS', False):
        install_bandwidth_meter(app)
    install_security(app)
    install_compression(app)
    install_static_cache(app)

    # Cache em disco (KYDRA_DISK_CACHE=1): busca/metadados sobrevivem a
    # reinícios do processo. Um DiskCache compartilhado, uma conexão SQLite.
    # URLs de stream ficam de fora — os tokens expiram em minutos.
    disk = DiskCache() if disk_cache_enabled() else None
    app.extensions['disk_cache'] = disk
    # Opcional: Upstash REST. Memória e disco continuam funcionando sem ele.
    remote = None
    remote_url = os.environ.get('UPSTASH_REDIS_REST_URL', '').strip()
    remote_token = os.environ.get('UPSTASH_REDIS_REST_TOKEN', '').strip()
    if remote_url and remote_token:
        try:
            remote = RemoteCache(remote_url, remote_token)
        except ValueError:
            app.logger.warning('Configuração do cache externo inválida; usando cache local')
    app.extensions['remote_cache'] = remote
    persisted_cache = LayeredCache(disk, remote) if remote else disk
    # ``stale_ttl``: com a origem fora do ar, serve a última versão conhecida em
    # vez de devolver lista vazia — a queda do upstream não vira queda do addon.
    catalog_stale = _env_number('KYDRA_CATALOG_STALE', 900.0, 0.0, 86400.0)
    meta_stale = _env_number('KYDRA_METADATA_STALE', 86400.0, 0.0, 7 * 86400.0)
    app.extensions['catalog_cache'] = BoundedCache(
        ttl=_env_number('KYDRA_CATALOG_TTL', 180, 30, 3600),
        capacity=64, disk=persisted_cache, disk_ttl=6 * 3600, disk_ns='catalog',
        stale_ttl=catalog_stale)
    # Título/ano/sinopse de um ``tt`` não muda a cada 30 s. Com TTL curto, o
    # Stremio refazia Cinemeta+TMDB a cada pedido (2 s em produção) e a
    # resposta ficava lenta sempre, não só na primeira vez. No disco o cache
    # já durava 24 h; em memória, agora também.
    app.extensions['metadata_cache'] = BoundedCache(
        ttl=_env_number('KYDRA_METADATA_TTL', 1800, 30, 86400),
        capacity=256, wait=5, disk=persisted_cache, disk_ttl=24 * 3600,
        disk_ns='metadata', stale_ttl=meta_stale)
    app.extensions['source_meta_cache'] = BoundedCache(
        ttl=600, capacity=256, wait=5, disk=persisted_cache, disk_ttl=24 * 3600, disk_ns='srcmeta',
        stale_ttl=meta_stale)
    # Respostas já serializadas e comprimidas (CPU é o recurso mais escasso):
    # manifest/página inicial quase nunca mudam; páginas de catálogo, em 30 s.
    app.extensions['static_response_cache'] = BoundedCache(
        ttl=3600, capacity=16, max_value_bytes=4_000_000)
    app.extensions['catalog_response_cache'] = BoundedCache(
        ttl=30, capacity=48, max_value_bytes=4_000_000, stale_ttl=catalog_stale)

    # Pools limitados para fontes configuradas: adaptadores de prioridade alta
    # usam o pool secundário sem consumir vagas das prioridades mais altas.
    # ``wait`` curto absorve rajadas; o pool secundário não acumula fila.
    # Cada pedido de streams enfileira uma tarefa por fonte. Com 5 workers
    # e 8 vagas, um punhado de pedidos simultâneos esgotava o pool: as fontes
    # eram **recusadas** (``rejected``) e o pedido respondia com uma ou nenhuma
    # — o "não puxa as fontes". Medido: 4 pedidos simultâneos davam
    # ``rejected=5`` e uma resposta com uma fonte só.
    #
    # 16 workers cobrem 4 pedidos completos ao mesmo tempo; a espera curta
    # (1 s) absorve a rajada sem prender a thread HTTP por muito tempo.
    source_workers = int(_env_number('KYDRA_POOL_WORKERS', 16, 4, 64, int))
    app.extensions['source_executor'] = BoundedExecutor(
        workers=source_workers, capacity=max(32, source_workers * 2),
        wait=_env_number('KYDRA_POOL_WAIT', 1.0, 0.0, 5.0), name='source')
    app.extensions['secondary_executor'] = BoundedExecutor(workers=1, capacity=5, name='secondary')
    # 1 worker / 4 vagas fazia pedidos simultâneos ficarem **sem título**
    # ("Metadados IMDb indisponíveis" no log) — e sem título as fontes IMDb não
    # rodam. O trabalho é I/O de rede (Cinemeta/TMDB), então mais workers não
    # custam CPU.
    app.extensions['metadata_executor'] = BoundedExecutor(
        workers=int(_env_number('KYDRA_METADATA_WORKERS', 6, 1, 32, int)),
        capacity=24, wait=_env_number('KYDRA_METADATA_POOL_WAIT', 3.0, 0.0, 10.0),
        name='metadata')
    # Os provedores resolvem cada título com várias chamadas externas; os
    # adaptadores ativos têm orçamentos de até 20 s antes de montar o playback.
    # O teto inclui a janela de resposta (20 s + 2 s de carência) e um head-start
    # curto de metadados; devolver JSON vazio antes disso perde streams válidos.
    app.config['SOURCE_WAIT_SECONDS'] = _env_number('KYDRA_SOURCE_WAIT', 24.0, 2.0, 35.0)
    app.config['CATALOG_WAIT_SECONDS'] = 15
    app.config['SECONDARY_WAIT_SECONDS'] = _env_number('KYDRA_SECONDARY_WAIT', 24.0, 2.0, 35.0)
    app.config['METADATA_WAIT_SECONDS'] = 10

    def busy_response(message):
        response = jsonify(error=message)
        response.status_code = 503
        response.headers['Retry-After'] = '2'
        return response

    @app.before_request
    def limit_expensive_requests():
        from flask import request
        if request.method != 'GET':
            return None
        g.request_started = admission.now()
        # Só classifica: a permissão é pedida pela rota, e somente quando o
        # cache não resolveu. Resposta pronta nunca ocupa vaga de concorrência,
        # o que deixa toda a capacidade para o trabalho que vai à rede.
        expensive_paths = ('/meta/', '/stream/')
        if app.config.get('ENABLE_CATALOGS', False):
            expensive_paths += ('/catalog/',)
        if request.path.startswith(expensive_paths):
            g.gate_name = 'heavy'
        return None

    @app.teardown_request
    def release_expensive_request(error):
        started = g.pop('request_started', None)
        gated = g.pop('heavy_gate_acquired', False)
        if gated:
            admission.release('heavy')
        if gated and started is not None:
            # Alimenta a leitura de saturação: é ela que decide cortar espera e
            # apertar o limite global antes que a latência vire "extrema".
            admission.observe(admission.now() - started)

    app.config['SOURCES'] = get_sources() if sources is None else sources
    # Mesma leitura do /status.json, usada pelo warm-up do boot (fora de uma
    # requisição, sem ``current_app``).
    app.extensions['source_health'] = lambda: _source_health(app)
    # Slot estável por fonte para as chaves de cache em disco: prefixo quando
    # existe, senão Classe#n (único entre instâncias iguais, determinístico
    # entre reinícios — a ordem da lista não muda).
    _slots = {}
    for _source in app.config['SOURCES']:
        _cls = type(_source).__name__
        _order = _slots.get(_cls, 0)
        _slots[_cls] = _order + 1
        _source._cache_slot = getattr(_source, 'prefix', None) or f'{_cls}#{_order}'
        if getattr(_source, 'serialized', False):
            app.extensions['serial_gates'][_source._cache_slot] = SerialGate(
                _source._cache_slot, wait=serial_wait)
    app.register_blueprint(bp)

    @app.errorhandler(Exception)
    def handle_error(error):
        from werkzeug.exceptions import HTTPException
        if isinstance(error, HTTPException):
            return jsonify(error=error.name), error.code
        # Sem o traceback, um erro interno vira só o nome da exceção e o
        # diagnóstico depende de adivinhação (foi assim que um AttributeError
        # ficou invisível). O log não é público — só o motivo genérico é.
        app.logger.error('Erro interno ao processar requisição (%s)',
                         type(error).__name__, exc_info=True)
        return busy_response('Serviço temporariamente indisponível')

    # Opt-in (KYDRA_WARMUP=1): aquece dependências externas configuradas.
    start_warmup(app)

    return app
