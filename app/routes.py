import os
import re
import time
from concurrent.futures import wait
from urllib.parse import parse_qs, urlsplit
from flask import Blueprint, Response, current_app, jsonify, render_template, request
from .providers.live.adapter import LiveChannels
from .providers.live.relay import RelayPayloadError, relay_content
from .services import cinemeta, metadata
from .services.stream_format import format_streams, prioritize, with_support

bp = Blueprint('addon', __name__)
ID = re.compile(r'^([a-z0-9]+):(\d+)(?::(\d+):(\d+))?$')
TV_ID = re.compile(r'^([a-z0-9]+):([a-z0-9-]+)$')
IMDB_ID = re.compile(r'^(tt\d{1,12})(?::(\d{1,3}):(\d{1,4}))?$')


def sources():
    return current_app.config['SOURCES']


def find_source(prefix):
    return next((source for source in sources() if source.prefix == prefix), None)


def source_slot(source):
    """Chave estável e única da fonte para caches.

    ``id()`` muda a cada boot e anularia o cache em disco; o slot é atribuído
    uma vez no ``create_app`` (prefixo, ou ``Classe#n`` entre instâncias da
    mesma classe) e portanto sobrevive a reinícios sem colidir.
    """
    return getattr(source, '_cache_slot', None) or getattr(source, 'prefix', None) \
        or type(source).__name__


def source_meta(source, kind, identifier):
    """Cache metadata estável por ID e agrupa pedidos simultâneos iguais."""
    cache = current_app.extensions['source_meta_cache']
    return cache.get((source_slot(source), kind, identifier), lambda: source.meta(kind, identifier))


def public_base_url():
    """Origem pública usada nos links absolutos do manifest e dos canais ao vivo.

    ``PUBLIC_BASE_URL`` permite manter a URL do Cloudflare Pages/Worker quando
    o Flask está atrás de um gateway. ``RENDER_EXTERNAL_URL`` continua como
    fallback para preservar o deploy atual no Render.
    """
    for configured in (os.environ.get('PUBLIC_BASE_URL', ''),
                       os.environ.get('RENDER_EXTERNAL_URL', '')):
        try:
            parts = urlsplit(configured.strip())
        except ValueError:
            continue
        if (parts.scheme in ('https', 'http') and parts.netloc
                and not parts.username and not parts.password
                and parts.path in ('', '/') and not parts.query and not parts.fragment):
            return f'{parts.scheme}://{parts.netloc}'
    return request.url_root.rstrip('/')


def logo_url():
    return public_base_url() + '/static/img/kydra-logo.png'


STREMIO_ADDONS_CONFIG = {
    'issuer': 'https://stremio-addons.net',
    'signature': 'eyJhbGciOiJkaXIiLCJlbmMiOiJBMTI4Q0JDLUhTMjU2In0..J0AtuqY0bWE_3EcMLXYX6g.yMJYIe5V-zJoBbbaKXeCFvSwVunfr7JwHsCH7-4u9kKOYT2iPCP0BSfq3drhN6cRF859Oc2pBghx-qUE-_0lYlvuJ6ic5VeVpbcFVzoOeM-9Nea4RoGn4hSXBBqhSijh.6LKBG8nt2nDGXV73A4d84A',
}


def has_live_source():
    return any(getattr(source, 'supports_tv', False) for source in sources())


def manifest():
    # Sem catálogos: o Stremio não cria prateleiras nem envia buscas a cada tecla.
    types = ['movie', 'series']
    if has_live_source():
        types.append('tv')
    return {
        'id': 'community.kydra.addon',
        'version': '1.7.1',
        'name': 'Kydra Web',
        'logo': logo_url(),
        'stremioAddonsConfig': STREMIO_ADDONS_CONFIG,
        'description': '🇧🇷 ADDON PT-BR\n🎬 FILMES E SÉRIES\n📺 CANAIS AO VIVO\n🍿 Kydra Web addon, addon grátis de conteúdos em até 4K!',
        'resources': ['meta', 'stream'],
        'types': types,
        'idPrefixes': ['tt'] + [source.prefix + ':' for source in sources() if source.prefix],
        'catalogs': [],
    }


@bp.after_app_request
def cors(response):
    if request.path == '/manifest.json' or request.path.startswith(('/stream/', '/catalog/', '/meta/', '/hls/')):
        response.headers['Access-Control-Allow-Origin'] = '*'
    return response


_HOME_CACHE = {}


@bp.get('/')
def home():
    source_names = [name for source in sources()
                    if isinstance(name := getattr(source, 'display_name', None), str) and name]
    # O template é estático por origem: renderiza uma vez e reutiliza.
    # ``url_root`` entra na chave porque o campo do manifest usa a origem atual.
    key = (len(sources()), tuple(source_names), request.url_root)
    page = _HOME_CACHE.get(key)
    if page is None:
        page = render_template('index.html', source_count=len(sources()), source_names=source_names)
        if len(_HOME_CACHE) > 8:
            _HOME_CACHE.clear()
        _HOME_CACHE[key] = page
    return Response(page, content_type='text/html; charset=utf-8')


@bp.get('/health')
def health():
    return jsonify(status='online')


@bp.get('/manifest.json')
def get_manifest():
    return jsonify(manifest())


def relay_response(payload, cacheable=False):
    def load():
        opener = current_app.config.get('LIVE_RELAY_OPENER')
        return relay_content(payload, opener) if opener else relay_content(payload)
    try:
        if cacheable:
            # Playlist muda a cada poucos segundos: 2 s de TTL no servidor
            # colapsa os refreshes dos players do mesmo canal (coalescência
            # incluída), sem alterar o header no-store entregue ao cliente.
            body, content_type, cache_control = current_app.extensions[
                'relay_playlist_cache'].get(('relay', payload), load)
        else:
            body, content_type, cache_control = load()
    except RelayPayloadError:
        return jsonify(error='Requisição de mídia inválida'), 400
    except Exception:
        current_app.logger.warning('Falha no relay de canais')
        return jsonify(error='Falha ao carregar mídia'), 502
    return Response(body, content_type=content_type, headers={
        'Cache-Control': cache_control,
        'Access-Control-Allow-Origin': '*',
    })


@bp.get('/hls/<payload>.m3u8')
def hls_playlist(payload):
    return relay_response(payload, cacheable=True)


@bp.get('/hls/seg/<payload>')
def hls_segment(payload):
    return relay_response(payload)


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


@bp.get('/catalog/<kind>/<catalog>.json')
@bp.get('/catalog/<kind>/<catalog>/<path:extra>.json')
def catalog(kind, catalog, extra=''):
    # Manifestos não anunciam catálogos na produção. Também responder vazio para
    # clientes com manifest antigo, sem disparar novas chamadas às fontes.
    if not current_app.config.get('ENABLE_CATALOGS', False):
        return jsonify(metas=[], cacheMaxAge=300)
    params = catalog_params(extra, kind, catalog)
    if kind == 'tv':
        source = next((item for item in sources()
                       if getattr(item, 'supports_tv', False)
                       and getattr(item, 'catalog_id', None) == catalog), None)
        if not source or not callable(getattr(source, 'catalog', None)):
            return jsonify(metas=[])
        try:
            metas = source.catalog(
                kind,
                genre=first_param(params, 'genre')[:100],
                search=first_param(params, 'search').strip()[:100],
                skip=first_param(params, 'skip'),
            )
        except Exception:
            current_app.logger.warning('Uma fonte falhou no catálogo de canais')
            return jsonify(metas=[])
        return jsonify(metas=metas, cacheMaxAge=300)

    if kind not in ('movie', 'series') or catalog not in ('kydra-search', 'kydra-imdb-search'):
        return jsonify(metas=[])
    query = first_param(params, 'search').strip()[:100]
    if not query:
        return jsonify(metas=[])
    if catalog == 'kydra-imdb-search':
        try:
            return jsonify(
                metas=current_app.extensions['catalog_cache'].get(
                    ('cinemeta', kind, query.casefold()), lambda: cinemeta.search(kind, query)),
                cacheMaxAge=60,
            )
        except Exception:
            current_app.logger.warning('Catálogo IMDb indisponível')
            return jsonify(metas=[])
    # Buscas independentes não devem esperar sequencialmente por uma origem lenta.
    cache = current_app.extensions['catalog_cache']
    pool = current_app.extensions['source_executor']
    jobs = []
    for source in sources():
        search = getattr(source, 'search', None)
        if not search:
            continue
        key = (source_slot(source), kind, query.casefold())
        future = pool.submit_shared(('catalog', *key), cache.get, key,
                                    lambda search=search: search(kind, query))
        if future is not None:
            jobs.append(future)
    done, pending = wait(jobs, timeout=current_app.config['CATALOG_WAIT_SECONDS'])
    for future in pending:
        future.cancel()
    metas = []
    for future in jobs:
        if future in done:
            try:
                metas.extend(future.result())
            except Exception:
                current_app.logger.warning('Uma fonte falhou na busca')
    return jsonify(metas=metas, cacheMaxAge=60)


@bp.get('/meta/<kind>/<path:identifier>.json')
def meta(kind, identifier):
    if kind == 'tv':
        match = TV_ID.fullmatch(identifier)
        source = find_source(match[1]) if match else None
        if not source or not getattr(source, 'supports_tv', False):
            return jsonify(meta=None)
        try:
            item = source_meta(source, kind, match[2])
            return jsonify(meta=item, cacheMaxAge=300 if item else 60)
        except Exception:
            current_app.logger.warning('Uma fonte falhou nos metadados do canal')
            return jsonify(meta=None)

    imdb = IMDB_ID.fullmatch(identifier)
    if imdb and not imdb[2] and kind in ('movie', 'series'):
        try:
            item = current_app.extensions['metadata_cache'].get(
                ('cinemeta-direct', kind, imdb[1]),
                lambda: cinemeta.lookup(kind, imdb[1]))
            if item.get('id') != imdb[1] or item.get('type') != kind:
                return jsonify(meta=None)
            return jsonify(meta=item, cacheMaxAge=300)
        except Exception:
            current_app.logger.warning('Metadados IMDb indisponíveis')
            return jsonify(meta=None)

    match = ID.fullmatch(identifier)
    source = find_source(match[1]) if match else None
    if not source or kind not in ('movie', 'series') or match[3]:
        return jsonify(meta=None)
    try:
        item = source_meta(source, kind, match[2])
        return jsonify(meta=item, cacheMaxAge=300 if item else 60)
    except Exception:
        current_app.logger.warning('Uma fonte falhou nos metadados')
        return jsonify(meta=None)


@bp.get('/stream/<kind>/<path:identifier>.json')
def stream(kind, identifier):
    if kind == 'tv':
        match = TV_ID.fullmatch(identifier)
        source = find_source(match[1]) if match else None
        if not source or not getattr(source, 'supports_tv', False):
            return jsonify(streams=[])
        try:
            streams = source.streams(kind, match[2])
            for item in streams:
                if isinstance(item, dict) and item.pop('_relative', False):
                    item['url'] = public_base_url() + item['url']
            return jsonify(streams=with_support(format_streams(streams, live=True)))
        except Exception:
            current_app.logger.warning('Uma fonte falhou na reprodução do canal')
            return jsonify(streams=[])

    if kind not in ('movie', 'series'):
        return jsonify(streams=[])
    imdb = IMDB_ID.fullmatch(identifier)
    if imdb and (kind == 'series') == bool(imdb[2]):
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
            if direct:
                future = executor_for(source).submit_shared(
                    ('direct', id(source), kind, identifier), direct, kind, identifier)
                if future is not None:
                    jobs.append((position, source, future))
        metadata_sources = [(position, source) for position, source in enumerate(ordered)
                            if getattr(source, 'streams_for_imdb', None)]
        if metadata_sources:
            def load_metadata():
                item = metadata.lookup(kind, imdb[1])
                if not isinstance(item, dict) or not item.get('name'):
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
                remaining = max(0, min(deadline - time.monotonic(),
                                       current_app.config['METADATA_WAIT_SECONDS']))
                metadata_info = future.result(timeout=remaining)
            except Exception:
                if future is not None:
                    future.cancel()
                metadata_info = {}
            if metadata_info.get('name'):
                for position, source in metadata_sources:
                    future = executor_for(source).submit_shared(
                        ('imdb', id(source), kind, identifier), source.streams_for_imdb,
                        kind, metadata_info, imdb[2], imdb[3])
                    if future is not None:
                        jobs.append((position, source, future))
            else:
                current_app.logger.warning('Metadados IMDb indisponíveis')
        preferred = [future for _, source, future in jobs if getattr(source, 'priority', 10) < 30]
        secondary = [future for _, source, future in jobs if getattr(source, 'priority', 10) >= 30]
        done, pending = wait(preferred, timeout=max(0, deadline - time.monotonic()))
        other_done, other_pending = wait(secondary, timeout=max(0, min(deadline, secondary_deadline) - time.monotonic()))
        done |= other_done
        for future in pending | other_pending:
            future.cancel()
        streams = []
        for _, source, future in sorted(jobs, key=lambda job: job[0]):
            if future not in done:
                continue
            try:
                streams.extend(format_streams(future.result(), source_name=getattr(source, 'display_name', None)))
            except Exception:
                current_app.logger.warning('Uma fonte falhou na resolução IMDb')
        # Dublados e maior qualidade primeiro; a ordem entre fontes empatadas
        # é a de chegada — nenhuma fonte é privilegiada.
        return jsonify(streams=with_support(prioritize(streams)))

    match = ID.fullmatch(identifier)
    source = find_source(match[1]) if match else None
    if not source or (kind == 'series') != bool(match[3]):
        return jsonify(streams=[])
    try:
        return jsonify(streams=with_support(prioritize(format_streams(
            source.streams(kind, match[2], match[3], match[4]),
            source_name=getattr(source, 'display_name', None)))))
    except Exception:
        current_app.logger.warning('Uma fonte falhou na reprodução')
        return jsonify(streams=[])
