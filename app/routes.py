import os
import re
import threading
import time
from collections import OrderedDict
from concurrent.futures import FIRST_COMPLETED, Future, wait
from urllib.parse import parse_qs, urlsplit, urlunsplit
from flask import Blueprint, current_app, g, jsonify, render_template, request
from werkzeug.http import generate_etag
from .services import cinemeta, metadata, responses
from .services.admission import SourceBusy
from .services.breaker import OPEN, CircuitOpen, guarded
from .services.stream_format import format_streams, prioritize, with_support

bp = Blueprint('addon', __name__)
ID = re.compile(r'^([a-z0-9]+):(\d+)(?::(\d+):(\d+))?$')
IMDB_ID = re.compile(r'^(tt\d{1,12})(?::(\d{1,3}):(\d{1,4}))?$')
LEGACY_KINDS = ('movie', 'series')
# Corte de carga esperado (disjuntor aberto / fonte ocupada) não é falha da
# fonte: não vale logar como aviso nem contar como erro.
SHEDDING = (CircuitOpen, SourceBusy)
# Janela curta de metadados: só precisamos de um título para resolver IMDb;
# se o serviço externo estiver lento, não devemos prender a resposta do addon.
_METADATA_HEAD_START = 1.0
# A rota devolve a primeira fonte útil e dá uma pequena carência às demais.
# O trabalho pendente continua em background/cache de uso único, sem deixar o
# cliente esperando os timeouts completos de cada API.
# Os adaptadores ativos precisam de várias chamadas sequenciais (busca, detalhe
# e playback); os seus prazos documentados/implementados chegam a 14–20 s.
# Encerrar em 4,25 s fazia todos voltarem vazios antes de terminar a resolução.
_FIRST_SOURCE_WAIT = 20.0
_SOURCE_GRACE = 2.0


def sources():
    return current_app.config['SOURCES']


def find_source(prefix):
    return next((source for source in sources() if source.prefix == prefix
                 or prefix in getattr(source, 'legacy_prefixes', ())), None)


def types():
    """Tipos anunciados pelo addon: filmes e séries."""
    return list(LEGACY_KINDS)


def source_slot(source):
    """Chave estável e única da fonte para caches.

    ``id()`` muda a cada boot e anularia o cache em disco; o slot é atribuído
    uma vez no ``create_app`` (prefixo, ou ``Classe#n`` entre instâncias da
    mesma classe) e portanto sobrevive a reinícios sem colidir.
    """
    return getattr(source, '_cache_slot', None) or getattr(source, 'prefix', None) \
        or type(source).__name__


_LATE_MAX_ENTRIES = 256
_LATE_MAX_AGE = 20.0
_LATE_LOCK = threading.Lock()
# Streams que **acabaram de chegar** de uma fonte que a rota não esperou.
# O trabalho foi feito; descartar o resultado faria o próximo pedido pagar
# novamente a resolução externa. Guardar sem data de validade quebraria
# o contrato de URLs atuais, então a entrada é de **uso único** e morre em
# ``_LATE_MAX_AGE``: serve à sequência de aberturas do mesmo título, que é
# onde o Stremio reabre a lista em segundos.
_late_streams = OrderedDict()


def _remember_late(key, rows):
    if not rows:
        return
    now = time.monotonic()
    with _LATE_LOCK:
        _late_streams[key] = (now, list(rows))
        while len(_late_streams) > _LATE_MAX_ENTRIES:
            _late_streams.popitem(last=False)
        for stale in [k for k, v in _late_streams.items() if now - v[0] > _LATE_MAX_AGE]:
            _late_streams.pop(stale, None)


def _take_late(key):
    """Consome a stream de segundo plano (uma vez só)."""
    with _LATE_LOCK:
        entry = _late_streams.pop(key, None)
    if not entry:
        return None
    age, rows = entry
    if time.monotonic() - age > _LATE_MAX_AGE:
        return None
    return rows


def _late_key(source, kind, metadata, season, episode):
    return (source_slot(source), kind, season, episode,
            (metadata or {}).get('name'), (metadata or {}).get('tmdb_id'))


def _done_future(rows):
    """``Future`` de verdade já resolvida.

    Não dá para inventar um objeto parecido: ``wait`` usa a condição interna
    do ``Future`` (``_condition``) e estoura ``AttributeError`` com um
    substituto. Construir o real é mais barato que reimplementar a interface.
    """
    future = Future()
    future.set_result(rows)
    return future


def _schedule_late(source, future, key):
    """Observa a fonte pendente e guarda o que ela produzir (consumo único)."""
    thread = threading.Thread(target=_late_finish, args=(source, future, key),
                              name=f'late-{source_slot(source)}', daemon=True)
    thread.start()


def _late_finish(source, future, key, timeout=30.0):
    """Thread curta: espera a fonte que a rota não esperou e guarda o achado."""
    try:
        rows = future.result(timeout=timeout)
    except Exception:  # noqa: BLE001 - segundo plano nunca derruba nada
        return
    if rows:
        _remember_late(key, rows)


def busy_response(message='Serviço ocupado; tente novamente'):
    response = jsonify(error=message)
    response.status_code = 503
    response.headers['Retry-After'] = '2'
    return response


def take_gate():
    """Pede a permissão de concorrência **só** quando haverá trabalho externo.

    Chamado depois da consulta ao cache: resposta pronta não gasta vaga, então
    sob rajada a capacidade inteira fica com quem realmente vai à rede. Devolve
    ``None`` quando conseguiu (a liberação é feita no ``teardown_request``) ou a
    resposta 503 + ``Retry-After`` quando não há vaga nem fila disponível.
    """
    name = g.get('gate_name')
    if not name:
        return None
    acquired = f'{name}_gate_acquired'
    if g.get(acquired):
        return None
    if current_app.extensions['admission'].enter(name):
        # ``g`` não suporta ``g[chave] = …``: o teardown lê estes atributos.
        setattr(g, acquired, True)
        return None
    return busy_response('Serviço ocupado; tente novamente')


def _source_reason(source):
    """Motivo curto da última resolução vazia (host/caminho, nunca token)."""
    diagnostics = getattr(source, 'diagnostics', None)
    if not callable(diagnostics):
        return ''
    try:
        found = diagnostics() or {}
    except Exception:
        return ''
    reason = str(found.get('reason') or '')
    detail = str(found.get('detail') or '')
    if not reason:
        return ''
    return f' ({reason}{": " + detail if detail else ""})'


# Saúde das fontes: último resultado por instância, medido no máximo a cada
# 20 s. O cache vive em ``app.extensions`` (não em global): duas instâncias do
# mesmo adaptador nunca compartilham o resultado, e nenhuma fonte fora do ar
# pode fazer a rota de status esperar além do prazo da sonda.
_HEALTH_TTL = 20.0
_HEALTH_DEADLINE = 6.0
# Uma fonte que acabou de recusar por limite (429) espera muito mais que 20 s:
# insistir de 20 em 20 s só renova a punição no upstream.
_HEALTH_BLOCKED_TTL = 300.0


def key_configuration():
    """Quais chaves do painel chegaram ao processo (nomes, nunca valores)."""
    from .services import tmdb
    from .services.env_keys import key_status
    return {
        'tmdb': {'configured': tmdb.configured(), 'variable': key_status(('TMDB',))},
        'carnavalflicks': {'configured': bool(key_status(
            ('CARNAVAL', 'ATENA', 'FLICKS'))),
            'variable': key_status(('CARNAVAL', 'ATENA', 'FLICKS'))},
        # O FilmoQuiz usa as chaves públicas do app (kit 1.0.0); a variável
        # opcional só troca o domínio ou fixa o device-id. Mostrar o **nome**
        # permite confirmar que o painel chegou ao processo.
        'filmoquiz': {'configured': bool(key_status(
            ('FILMOQUIZ', 'POSEIDON'), ('FILMOQUIZ_HOST', 'POSEIDON_HOST',
                                        'FILMOQUIZ_DEVICE_ID', 'POSEIDON_DEVICE_ID'),
            hints=('host', 'device', 'dominio'))),
            'variable': key_status(
                ('FILMOQUIZ', 'POSEIDON'),
                ('FILMOQUIZ_HOST', 'POSEIDON_HOST',
                 'FILMOQUIZ_DEVICE_ID', 'POSEIDON_DEVICE_ID'),
                hints=('host', 'device', 'dominio'))},
    }


def source_probe(source, timeout, verbose=False):
    """Checagem barata de disponibilidade; devolve ``(ok, detalhe, passos)``."""
    probe = getattr(source, 'probe', None)
    if not callable(probe):
        return None, 'fonte sem checagem barata', []
    box = {}
    def run():
        try:
            box['result'] = probe()
        except Exception as error:
            box['result'] = {'ok': False, 'detail': type(error).__name__}
    worker = threading.Thread(target=run, daemon=True,
                              name=f'probe-{getattr(source, "prefix", "source") or "source"}')
    worker.start()
    worker.join(timeout)
    if 'result' not in box:
        return False, 'sem resposta no prazo', []
    result = box['result'] if isinstance(box['result'], dict) else {}
    steps = result.get('steps')
    steps = [{'step': str(row.get('step'))[:32], 'ok': bool(row.get('ok')),
              'detail': str(row.get('detail') or '')[:160]}
             for row in steps if isinstance(row, dict)] if isinstance(steps, list) else []
    return bool(result.get('ok')), str(result.get('detail') or '')[:120], steps


def _source_health(app=None, force=False):
    """Disponibilidade de cada fonte, com cache curto (``force`` ignora)."""
    app = app or current_app._get_current_object()
    cache = app.extensions.setdefault('source_health_cache', {})
    lock = app.extensions.setdefault('source_health_lock', threading.Lock())
    now = time.monotonic()
    sources_to_probe = []
    for source in app.config['SOURCES']:
        key = id(source)
        with lock:
            entry = cache.get(key)
        if force or entry is None or entry[0] <= now:
            sources_to_probe.append(source)

    # As sondas são I/O de rede; executá-las em série fazia a resposta de status
    # demorar N × timeout quando vários provedores estavam fora do ar. Dispare
    # todas de uma vez e use um único orçamento total para o conjunto.
    results = {}
    results_lock = threading.Lock()
    stale_keys = {id(source) for source in sources_to_probe}
    threads = {}
    for source in sources_to_probe:
        started = time.monotonic()
        def run_probe(source=source, started=started):
            result = source_probe(source, timeout=_HEALTH_DEADLINE)
            with results_lock:
                results[id(source)] = (started, result, time.monotonic() - started)
        worker = threading.Thread(target=run_probe, daemon=True,
                                  name=f'health-{getattr(source, "prefix", "source") or "source"}')
        threads[id(source)] = worker
        worker.start()
    for source in sources_to_probe:
        threads[id(source)].join(_HEALTH_DEADLINE)

    rows = []
    for source in app.config['SOURCES']:
        key = id(source)
        with lock:
            entry = cache.get(key)
        with results_lock:
            probe_result = results.get(key)
        if probe_result is not None:
            started, (ok, detail, steps), elapsed = probe_result
            ttl = _HEALTH_TTL
            if not ok and '429' in detail:
                ttl = _HEALTH_BLOCKED_TTL
            entry = (started + ttl, ok, detail, elapsed, steps)
            with lock:
                cache[key] = entry
        elif key in stale_keys:
            entry = (now + _HEALTH_TTL, False, 'sem resposta no prazo',
                     _HEALTH_DEADLINE, [])
            with lock:
                cache[key] = entry
        row = {
            'name': getattr(source, 'display_name', type(source).__name__),
            'prefix': getattr(source, 'prefix', None),
            'available': None if entry[1] is None else bool(entry[1]),
            'detail': entry[2],
            'checked_ms': int(entry[3] * 1000),
            'checked_ago_seconds': int(max(0.0, now - (entry[0] - (_HEALTH_BLOCKED_TTL
                                                                     if entry[1] is False
                                                                     and '429' in (entry[2] or '')
                                                                     else _HEALTH_TTL)))),
        }
        if entry[4]:
            row['steps'] = entry[4]
        rows.append(row)
    return rows


@bp.get('/status/sources.json')
def sources_status():
    """Disponibilidade ao vivo de cada fonte (sem tokens, resposta ``no-store``)."""
    if not current_app.config.get('KYDRA_STATUS', True):
        return jsonify(error='Não encontrado'), 404
    force = request.args.get('force', '').strip() in ('1', 'true', 'yes')
    rows = _source_health(force=force)
    response = jsonify(sources=rows, keys=key_configuration(), configured=len(rows),
                       available=sum(1 for row in rows if row['available']))
    response.headers['Cache-Control'] = 'no-store'
    return response


def log_source_failure(message, error):
    if not isinstance(error, SHEDDING):
        # Omit exception text: upstream URLs can include provider credentials.
        current_app.logger.warning('%s (%s)', message, type(error).__name__)


def source_guards(source):
    """``(disjuntor, porta)`` da fonte, ou ``None`` quando ela deve ficar de fora.

    Resolvido na thread da requisição: as threads do pool não têm contexto de
    aplicativo, então tudo o que a tarefa precisa vai por argumento.
    """
    slot = source_slot(source)
    breaker = current_app.extensions['breakers'].get(slot)
    if breaker.state == OPEN:
        # Fonte em cooldown: nem entra na fila — a capacidade fica com as
        # fontes saudáveis, que é o que mantém a resposta rápida durante a queda.
        breaker.note_shed()
        return None
    return breaker, current_app.extensions['serial_gates'].get(slot)


def guarded_call(breaker, gate, fn, *args):
    """Executa uma fonte no pool: porta serializada + disjuntor + medição."""
    if gate is not None and not gate.enter():
        raise SourceBusy(getattr(breaker, 'name', ''))
    try:
        return guarded(breaker, fn, *args)
    finally:
        if gate is not None:
            gate.leave()


def source_meta(source, kind, identifier):
    """Cache metadata estável por ID e agrupa pedidos simultâneos iguais."""
    cache = current_app.extensions['source_meta_cache']
    key = (source_slot(source), kind, identifier)
    guards = source_guards(source)
    if guards is None:
        raise CircuitOpen(source_slot(source))
    breaker, gate = guards
    return cache.get(key, lambda: guarded_call(breaker, gate, source.meta, kind, identifier))


def public_base():
    """Origem pública do addon (HTTPS do Render quando existir, senão a atual)."""
    external = os.environ.get('RENDER_EXTERNAL_URL', '').strip()
    parts = urlsplit(external)
    if parts.scheme == 'https' and parts.netloc and not parts.username and not parts.password:
        return f'{parts.scheme}://{parts.netloc}'
    return request.url_root.rstrip('/')


def logo_url():
    # O Render fornece uma origem HTTPS; em desenvolvimento usa-se a origem atual.
    return public_base() + '/static/img/kydra-logo.png'


STREMIO_ADDONS_CONFIG = {
    'issuer': 'https://stremio-addons.net',
    'signature': 'eyJhbGciOiJkaXIiLCJlbmMiOiJBMTI4Q0JDLUhTMjU2In0..J0AtuqY0bWE_3EcMLXYX6g.yMJYIe5V-zJoBbbaKXeCFvSwVunfr7JwHsCH7-4u9kKOYT2iPCP0BSfq3drhN6cRF859Oc2pBghx-qUE-_0lYlvuJ6ic5VeVpbcFVzoOeM-9Nea4RoGn4hSXBBqhSijh.6LKBG8nt2nDGXV73A4d84A',
}


def manifest():
    return {
        'id': 'community.kydra.addon',
        'version': '2.2.8',
        'name': 'Kydra Web',
        'logo': logo_url(),
        'stremioAddonsConfig': STREMIO_ADDONS_CONFIG,
        'description': '🇧🇷 ADDON PT-BR\n🎬 FILMES E SÉRIES\n🍿 Kydra Web addon, addon grátis de conteúdos em até 4K!',
        'resources': ['meta', 'stream'],
        'types': types(),
        'idPrefixes': ['tt'] + [source.prefix + ':' for source in sources() if source.prefix],
        'catalogs': catalogs(),
    }


def catalogs():
    """Catálogos anunciados no manifest.

    Sem catálogo, a fonte só aparece quando o Stremio manda um `tt` e a
    correspondência por título funciona. A busca do addon usa o `search` de
    cada fonte e devolve IDs já prefixados (`poseidon:<vod_id>`), que é o único
    jeito de o usuário abrir um título sem depender de metadados externos.
    """
    if not (current_app.config.get('ENABLE_CATALOGS', False)
            and current_app.config.get('ANNOUNCE_CATALOGS', False)):
        return []
    return [{'type': kind, 'id': 'kydra-search', 'name': 'Kydra — Busca',
             'extra': [{'name': 'search', 'isRequired': True}]}
            for kind in types()]


@bp.after_app_request
def cors(response):
    if request.path == '/manifest.json' or request.path.startswith(('/stream/', '/catalog/', '/meta/')):
        from .security.origins import origin_allowed
        origin = request.headers.get('Origin')
        response.vary.add('Origin')
        if origin_allowed(origin):
            response.headers['Access-Control-Allow-Origin'] = origin if origin else '*'
            if request.method == 'OPTIONS' and request.headers.get('Access-Control-Request-Method'):
                response.headers['Access-Control-Allow-Methods'] = 'GET, OPTIONS'
                response.headers['Access-Control-Allow-Headers'] = 'Accept, Content-Type, Range'
                if origin and 200 <= response.status_code < 300:
                    # Cache próprio de preflight do navegador; GET continua
                    # verificando a origem em toda requisição ao servidor.
                    response.headers['Access-Control-Max-Age'] = '600'
                response.vary.add('Access-Control-Request-Method')
                response.vary.add('Access-Control-Request-Headers')
    return response


def cached_entry(cache, key, builder):
    """Resposta pronta (bytes já serializados e comprimidos) do cache.

    Um acerto não paga JSON nem gzip de novo — em 0,1 CPU, isso é a diferença
    entre responder em ~1 ms e em dezenas de ms sob rajada.
    """
    entry = cache.peek(key)
    return entry if entry is not None else cache.get(key, builder)


@bp.get('/')
def home():
    source_names = [name for source in sources()
                    if isinstance(name := getattr(source, 'display_name', None), str) and name]
    # O template é estático por origem: renderiza, serializa e comprime uma vez.
    # ``url_root`` entra na chave porque o campo do manifest usa a origem atual.
    cache = current_app.extensions['static_response_cache']
    key = ('home', request.url_root, len(sources()), tuple(source_names), tuple(types()))
    entry = cached_entry(cache, key, lambda: responses.prepare_text(render_template(
        'index.html', source_count=len(sources()), source_names=source_names)))
    response = responses.build(entry, cache_control='public, max-age=300')
    response.add_etag()
    return response.make_conditional(request)


@bp.get('/health')
def health():
    return jsonify(status='online')


def _rss_mb():
    try:
        with open('/proc/self/statm', 'rb') as handle:
            resident = int(handle.read().split()[1])
        return round(resident * os.sysconf('SC_PAGE_SIZE') / 1_048_576, 1)
    except Exception:
        return None


def _process_stats():
    stats = {'threads': threading.active_count()}
    try:
        stats['loadavg'] = [round(value, 2) for value in os.getloadavg()]
    except (AttributeError, OSError):
        pass
    resident = _rss_mb()
    if resident is not None:
        stats['rss_mb'] = resident
    return stats


@bp.get('/status.json')
def status():
    """Diagnóstico barato (memória/ocupação) para entender pressão e quedas.

    Não passa pelos portões de propósito: precisa responder justamente quando o
    resto está saturado. Não faz I/O externo e não expõe URLs nem chaves.
    """
    if not current_app.config.get('KYDRA_STATUS', True):
        return jsonify(error='Não encontrado'), 404
    extensions = current_app.extensions
    admission = extensions['admission']
    disk = extensions.get('disk_cache')
    snapshot = admission.snapshot()
    payload = {
        'status': 'online',
        'providers_configured': len(sources()),
        'saturated': snapshot['saturated'],
        'occupancy': snapshot['occupancy'],
        'latency': {
            'ewma_seconds': snapshot['latency_ewma_seconds'],
            'peak_seconds': snapshot['latency_peak_seconds'],
            'expensive_requests': snapshot['expensive_requests'],
        },
        'uptime_seconds': snapshot['uptime_seconds'],
        'gates': snapshot['gates'],
        'pools': {name: extensions[name].stats() for name in (
            'source_executor', 'secondary_executor', 'metadata_executor')},
        'caches': {name: extensions[name].stats() for name in (
            'catalog_cache', 'metadata_cache', 'source_meta_cache',
            'static_response_cache', 'catalog_response_cache')},
        'disk_cache': disk.stats() if disk is not None else {'enabled': False},
        'remote_cache': (extensions['remote_cache'].stats()
                         if extensions.get('remote_cache') is not None else {'enabled': False}),
        'serial_gates': {name: gate.snapshot()
                         for name, gate in extensions['serial_gates'].items()},
        'breakers': extensions['breakers'].snapshot(),
        'process': _process_stats(),
        'source_health': _source_health(),
        'keys': key_configuration(),
        # Resultado da última resolução de cada fonte que publica diagnóstico.
        'sources': [
            {'name': getattr(source, 'display_name', type(source).__name__),
             'prefix': getattr(source, 'prefix', None),
             'last': source.diagnostics()}
            for source in sources()
            if callable(getattr(source, 'diagnostics', None))
            and (source.diagnostics() or {}).get('reason')
        ],
    }
    return jsonify(payload)


@bp.get('/manifest.json')
def get_manifest():
    cache = current_app.extensions['static_response_cache']
    entry = cached_entry(cache, ('manifest', request.url_root),
                         lambda: responses.prepare(current_app, manifest()))
    # O manifest é estático: cacheável pelo cliente, o que corta requisições
    # repetidas de quem já tem o addon instalado.
    response = responses.build(entry, cache_control='public, max-age=300')
    response.add_etag()
    return response.make_conditional(request)


def catalog_params(extra, kind, catalog):
    # WSGI já decodifica PATH_INFO: um %26 dentro da pesquisa viraria um
    # separador. Quando disponível, preserve o caminho original até parse_qs.
    raw_uri = request.environ.get('RAW_URI') or request.environ.get('REQUEST_URI')
    raw_prefix = f'/catalog/{kind}/{catalog}/'
    if extra and raw_uri:
        raw_path = raw_uri.split('?', 1)[0]
        if raw_path.startswith(raw_prefix) and raw_path.endswith('.json'):
            extra = raw_path[len(raw_prefix):-len('.json')]
    params = parse_qs(extra, keep_blank_values=True)
    for key, values in request.args.lists():
        params[key] = values
    return params


def first_param(params, name, default=''):
    values = params.get(name)
    return values[0] if values else default


def catalog_response(entry, complete):
    """Revalida apenas buscas completas e não vazias, sem cache compartilhado."""
    response = responses.build(entry)
    if complete:
        response.headers['Cache-Control'] = 'private, max-age=30'
        # Validador do JSON lógico: válido para identidade, gzip e Brotli.
        response.set_etag(generate_etag(entry[0]), weak=True)
        response.vary.add('Accept-Encoding')
        return response.make_conditional(request)
    response.headers['Cache-Control'] = 'no-store'
    return response


@bp.get('/catalog/<kind>/<catalog>.json')
@bp.get('/catalog/<kind>/<catalog>/<path:extra>.json')
def catalog(kind, catalog, extra=''):
    params = catalog_params(extra, kind, catalog)
    extras = {name: first_param(params, name) for name in ('genre', 'search', 'skip')}
    # Catálogos de busca próprios continuam desativados por padrão para evitar
    # consultas enquanto o usuário digita.
    if not current_app.config.get('ENABLE_CATALOGS', False):
        return jsonify(metas=[], cacheMaxAge=300)
    if kind not in LEGACY_KINDS or catalog not in ('kydra-search', 'kydra-imdb-search'):
        return jsonify(metas=[])
    query = first_param(params, 'search').strip()[:100]
    if not query:
        return jsonify(metas=[])
    if catalog == 'kydra-imdb-search':
        try:
            metas = current_app.extensions['catalog_cache'].get(
                ('cinemeta', kind, query.casefold()), lambda: cinemeta.search(kind, query))
            entry = responses.prepare(current_app, {'metas': metas, 'cacheMaxAge': 60})
            return catalog_response(entry, bool(metas))
        except Exception:
            current_app.logger.warning('Catálogo IMDb indisponível')
            return jsonify(metas=[])
    response_cache = current_app.extensions['catalog_response_cache']
    response_key = ('search', kind, query.casefold())
    entry = response_cache.peek(response_key)
    if entry is not None:
        return catalog_response(*entry)
    blocked = take_gate()
    if blocked is not None:
        return blocked
    # Buscas independentes não devem esperar sequencialmente por uma origem lenta.
    cache = current_app.extensions['catalog_cache']
    pool = current_app.extensions['source_executor']
    jobs = []
    complete = True
    for source in sources():
        search = getattr(source, 'search', None)
        if not search:
            continue
        guards = source_guards(source)
        if guards is None:
            complete = False
            continue
        key = (source_slot(source), kind, query.casefold())
        future = pool.submit_shared(('catalog', *key), cache.get, key,
                                    lambda search=search, guards=guards: guarded_call(
                                        guards[0], guards[1], search, kind, query))
        if future is not None:
            jobs.append(future)
        else:
            complete = False
    done, pending = wait(jobs, timeout=current_app.config['CATALOG_WAIT_SECONDS'])
    if pending:
        complete = False
    for future in pending:
        future.cancel()
    metas = []
    for future in jobs:
        if future in done:
            try:
                metas.extend(future.result())
            except Exception as error:
                complete = False
                log_source_failure('Uma fonte falhou na busca', error)
    payload = {'metas': metas, 'cacheMaxAge': 60}
    entry = cached_entry(response_cache, response_key,
                         lambda: (responses.prepare(current_app, payload), complete and bool(metas)))
    return catalog_response(*entry)


def cacheable_meta(item):
    """Metadados bem-sucedidos podem ser reutilizados por caches HTTP."""
    response = jsonify(meta=item, cacheMaxAge=300 if item else 60)
    if item:
        response.headers['Cache-Control'] = 'public, max-age=300'
        # Mesmo conteúdo lógico com/sem gzip: ETag fraco evita transferir
        # novamente metadados grandes quando o cliente envia If-None-Match.
        response.vary.add('Accept-Encoding')
        response.add_etag(weak=True)
        return response.make_conditional(request)
    return response


def meta_with_prefix(item, canonical, requested):
    """Preserva os IDs antigos na resposta sem alterar o objeto do cache."""
    if not item or canonical == requested:
        return item
    old = canonical + ':'

    def rekey(row):
        identifier = row.get('id') if isinstance(row, dict) else None
        if isinstance(identifier, str) and identifier.startswith(old):
            return {**row, 'id': requested + ':' + identifier[len(old):]}
        return row

    result = dict(rekey(item))
    if isinstance(videos := result.get('videos'), list):
        result['videos'] = [rekey(video) for video in videos]
    return result


@bp.get('/meta/<kind>/<path:identifier>.json')
def meta(kind, identifier):
    if kind not in LEGACY_KINDS:
        return jsonify(meta=None)
    imdb = IMDB_ID.fullmatch(identifier)
    if imdb and not imdb[2] and kind in LEGACY_KINDS:
        cache = current_app.extensions['metadata_cache']
        key = ('cinemeta-direct', kind, imdb[1])
        cached = cache.peek(key)
        if cached is None:
            blocked = take_gate()
            if blocked is not None:
                return blocked
            try:
                cached = cache.get(key, lambda: cinemeta.lookup(kind, imdb[1]))
            except Exception:
                current_app.logger.warning('Metadados IMDb indisponíveis')
                return jsonify(meta=None)
        if cached.get('id') != imdb[1] or cached.get('type') != kind:
            return jsonify(meta=None)
        return cacheable_meta(cached)

    match = ID.fullmatch(identifier)
    source = find_source(match[1]) if match else None
    if not source or kind not in LEGACY_KINDS or match[3]:
        return jsonify(meta=None)
    cache = current_app.extensions['source_meta_cache']
    key = (source_slot(source), kind, match[2])
    cached = cache.peek(key)
    if cached is not None:
        return cacheable_meta(meta_with_prefix(cached, source.prefix, match[1]))
    blocked = take_gate()
    if blocked is not None:
        return blocked
    try:
        item = source_meta(source, kind, match[2])
        return cacheable_meta(meta_with_prefix(item, source.prefix, match[1]))
    except Exception as error:
        log_source_failure('Uma fonte falhou nos metadados', error)
        return jsonify(meta=None)


@bp.get('/stream/<kind>/<path:identifier>.json')
def stream(kind, identifier):
    if kind not in LEGACY_KINDS:
        return jsonify(streams=[])
    imdb = IMDB_ID.fullmatch(identifier)
    if imdb and (kind == 'series') == bool(imdb[2]):
        blocked = take_gate()
        if blocked is not None:
            return blocked
        # Todas as fontes trabalham em paralelo, mas o resultado respeita a ordem
        # de prioridade do registro, independentemente de quem responder primeiro.
        ordered = sources()
        priority_pool = current_app.extensions['source_executor']
        secondary_pool = current_app.extensions['secondary_executor']
        def executor_for(source):
            return secondary_pool if getattr(source, 'priority', 10) >= 30 else priority_pool
        jobs = []
        started = time.monotonic()
        deadline = started + current_app.config['SOURCE_WAIT_SECONDS']
        secondary_deadline = started + current_app.config['SECONDARY_WAIT_SECONDS']
        for position, source in enumerate(ordered):
            direct = getattr(source, 'streams_for_id', None)
            if not direct:
                continue
            guards = source_guards(source)
            if guards is None:
                continue
            future = executor_for(source).submit_shared(
                ('direct', id(source), kind, identifier), guarded_call,
                guards[0], guards[1], direct, kind, identifier)
            if future is not None:
                jobs.append((position, source, future))
        metadata_sources = [(position, source) for position, source in enumerate(ordered)
                            if getattr(source, 'streams_for_imdb', None)
                            and getattr(source, 'requires_imdb_metadata', True)]
        # A janela das fontes começa quando ELAS começam, não quando o pedido
        # chegou; a espera curta por metadados não consome o orçamento delas.
        sources_started = time.monotonic() if not metadata_sources else None
        if metadata_sources:
            def load_metadata():
                item = metadata.lookup(kind, imdb[1])
                if not isinstance(item, dict) or not (item.get('name') or item.get('tmdb_id')):
                    raise ValueError('Metadados indisponíveis')
                return item
            # Não prender a thread HTTP indefinidamente caso o serviço de metadados
            # fique lento. O trabalho em execução continua sujeito à capacidade limitada.
            future = current_app.extensions['metadata_executor'].submit_shared(
                ('metadata', kind, imdb[1]), current_app.extensions['metadata_cache'].get,
                (kind, imdb[1]), load_metadata)
            try:
                if future is None:
                    raise RuntimeError('Executor de metadados ocupado')
                # Espera **curta** pelos metadados. Antes eram 10 s de bloqueio
                # antes de a primeira fonte sequer ser enfileirada: um pedido
                # lento virava 35 s de resposta (medido em produção) e o player
                # desistia. Metadados são um atalho, não um pré-requisito.
                remaining = max(0, min(deadline - time.monotonic(),
                                       _METADATA_HEAD_START))
                metadata_info = future.result(timeout=remaining)
            except Exception:
                if future is not None:
                    future.cancel()
                metadata_info = {}
            if metadata_info:
                for position, source in metadata_sources:
                    if (getattr(source, 'requires_metadata_name', True)
                            and not metadata_info.get('name')):
                        current_app.logger.info('Fonte %s: sem título nos metadados',
                                                getattr(source, 'display_name', type(source).__name__))
                        continue
                    # Orçamento já estourado: não ocupar worker com trabalho
                    # que ninguém vai esperar (é assim que a fila vira latência).
                    if time.monotonic() >= deadline:
                        break
                    guards = source_guards(source)
                    if guards is None:
                        continue
                    key = _late_key(source, kind, metadata_info, imdb[2], imdb[3])
                    late = _take_late(key)
                    if late:
                        # A fonte terminou logo depois do pedido anterior:
                        # usar o achado evita refazer a parte caríssima.
                        jobs.append((position, source, _done_future(late)))
                        continue
                    future = executor_for(source).submit_shared(
                        ('imdb', id(source), kind, identifier), guarded_call,
                        guards[0], guards[1], source.streams_for_imdb,
                        kind, metadata_info, imdb[2], imdb[3])
                    if future is not None:
                        jobs.append((position, source, future))
                        sources_started = sources_started or time.monotonic()
            else:
                current_app.logger.warning('Metadados IMDb indisponíveis')
        # Espera **curta**: as fontes rápidas terminam em poucos segundos e a
        # resposta não precisa esperar a mais lenta para ser útil. ``wait``
        # com FIRST_COMPLETED devolve assim que uma acaba; em seguida damos
        # uma carência curta para as que estão quase lá.
        #
        # Antes, a rota esperava o prazo inteiro (até 12 s) mesmo com streams
        # prontas — medido em produção: média 8,4 s e pico 18,9 s. O player
        # desiste nesse intervalo. Quem não chegou fica para o próximo pedido
        # (o resultado é cacheado por fonte).
        preferred = [future for _, source, future in jobs if getattr(source, 'priority', 10) < 30]
        secondary = [future for _, source, future in jobs if getattr(source, 'priority', 10) >= 30]
        done = set()
        pending = set(preferred)
        # Janela contada a partir do lançamento das fontes (ver ``sources_started``).
        window_start = sources_started or started
        first_limit = min(deadline, window_start + _FIRST_SOURCE_WAIT)
        # 1) espera a primeira fonte terminar (ou o teto, o que vier antes);
        if pending:
            first_done, pending = wait(
                pending, timeout=max(0, first_limit - time.monotonic()),
                return_when=FIRST_COMPLETED)
            done |= first_done
        # 2) carência para as demais que já estão perto do fim.
        if pending and done:
            more_done, pending = wait(
                pending, timeout=max(0, min(deadline, time.monotonic() + _SOURCE_GRACE) - time.monotonic()))
            done |= more_done
        elif pending:
            # Nenhuma terminou na janela inicial: apenas uma carência curta,
            # em vez de prender a requisição até o timeout completo da API.
            more_done, pending = wait(
                pending, timeout=max(0, min(deadline, time.monotonic() + _SOURCE_GRACE) - time.monotonic()))
            done |= more_done
        other_done, other_pending = wait(
            secondary, timeout=max(0, min(deadline, secondary_deadline) - time.monotonic()))
        done |= other_done
        pending |= other_pending
        # Fontes que não chegaram **não são canceladas**: elas terminam em
        # segundo plano e podem aquecer os caches internos da fonte.
        #
        # Trabalho pendente não é cancelado abruptamente: termina no limite
        # interno da própria fonte, e pode aquecer um resultado curto em cache.
        #
        # Não serve como cache de resultado: ``test_singleflight`` exige que
        # consulta nova busque URLs atuais, e as URLs de mídia são assinadas.
        #
        # Para não desperdiçar esse trabalho, cada pendente ganha um observador
        # que guarda o resultado por **um** consumo (``_take_late``): o próximo
        # pedido do mesmo título reaproveita a resolução sem reter URL assinada.
        for _position, source, future in jobs:
            if future in done or isinstance(future, Future) and future.done():
                continue
            if getattr(source, 'streams_for_imdb', None) is None:
                continue
            _schedule_late(source, future, _late_key(
                source, kind, metadata_info, imdb[2], imdb[3]))
        streams = []
        for _, source, future in sorted(jobs, key=lambda job: job[0]):
            if future not in done:
                current_app.logger.info('Fonte %s: prazo de resolução esgotado',
                                        getattr(source, 'display_name', type(source).__name__))
                # A fonte não terminou dentro da janela: sem registrar isso,
                # ela some do
                # ``/status.json`` como se nunca tivesse rodado — e o motivo
                # "por que não veio stream" fica invisível. É exatamente o
                # diagnóstico como se nunca tivesse sido consultada.
                if hasattr(source, 'last_reason'):
                    try:
                        source.last_reason = 'prazo de resolução esgotado antes da resposta'
                    except Exception:  # noqa: BLE001 - diagnóstico não derruba resposta
                        pass
                continue
            try:
                rows = future.result() or []
                current_app.logger.info('Fonte %s: %d streams retornados%s',
                                        getattr(source, 'display_name', type(source).__name__), len(rows),
                                        _source_reason(source) if not rows else '')
                streams.extend(format_streams(rows, source_name=getattr(source, 'display_name', None)))
            except Exception as error:
                log_source_failure('Uma fonte falhou na resolução IMDb', error)
                if hasattr(source, 'last_reason'):
                    try:
                        source.last_reason = f'{type(error).__name__}: {error}'[:160]
                    except Exception:  # noqa: BLE001 - diagnóstico não derruba resposta
                        pass
        # Maior qualidade primeiro; áudio desempata e nenhuma fonte é privilegiada.
        return jsonify(streams=with_support(prioritize(streams)))

    match = ID.fullmatch(identifier)
    source = find_source(match[1]) if match else None
    if not source or (kind == 'series') != bool(match[3]):
        return jsonify(streams=[])
    blocked = take_gate()
    if blocked is not None:
        return blocked
    try:
        guards = source_guards(source)
        if guards is None:
            return jsonify(streams=[])
        return jsonify(streams=with_support(prioritize(format_streams(
            guarded_call(guards[0], guards[1], source.streams,
                         kind, match[2], match[3], match[4]),
            source_name=getattr(source, 'display_name', None)))))
    except Exception as error:
        log_source_failure('Uma fonte falhou na reprodução', error)
        return jsonify(streams=[])
