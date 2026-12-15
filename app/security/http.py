"""Cabeçalhos e controles de abuso compatíveis com o protocolo Stremio."""
from flask import jsonify, request
from .limits import RateLimiter, client_address
from .origins import origin_allowed


def install_security(app):
    limiter = RateLimiter()
    app.extensions['kydra_rate_limiter'] = limiter
    public_limiter = RateLimiter()

    @app.before_request
    def protect_resource():
        path = request.path
        addon = path == '/manifest.json' or path.startswith(('/stream/', '/catalog/', '/meta/'))
        # Sites de terceiros não devem ler o addon pelo navegador. O filtro não
        # distingue aplicativos nativos nem impede um cliente de forjar Origin.
        if addon and not origin_allowed(request.headers.get('Origin')):
            response = jsonify(error='Origem não permitida')
            response.status_code = 403
            response.headers['Cache-Control'] = 'no-store'
            return response
        # Arquivos estáticos e manifest também podem ser alvo de coleta em massa.
        if (path == '/' or path == '/manifest.json' or path.startswith('/static/')) and request.method in ('GET', 'HEAD'):
            allowed, retry = public_limiter.allow_with_retry(
                client_address(request), 'public', app.config['PUBLIC_RATE_LIMIT'],
                app.config['PUBLIC_GLOBAL_RATE_LIMIT'])
            if not allowed:
                response = jsonify(error='Muitas requisições. Tente novamente em instantes.')
                response.status_code = 429
                response.headers['Retry-After'] = str(retry)
                response.headers['Cache-Control'] = 'no-store'
                return response
        if not path.startswith(('/stream/', '/catalog/', '/meta/', '/status')):
            return None
        # Flask executaria a mesma função de GET para HEAD, inclusive trabalho externo.
        if request.method == 'HEAD':
            response = jsonify(error='Método não permitido')
            response.status_code = 405
            response.headers['Allow'] = 'GET, OPTIONS'
            return response
        if request.method != 'GET':
            return None
        if path.startswith('/status'):
            # Diagnóstico: precisa funcionar justamente quando o resto está
            # saturado, mas não pode virar alvo de coleta contínua.
            scope = 'status'
            limit = app.config['STATUS_RATE_LIMIT']
            global_limit = 0
        else:
            scope = 'stream' if path.startswith('/stream/') else 'metadata'
            limit = app.config['STREAM_RATE_LIMIT'] if scope == 'stream' else app.config['METADATA_RATE_LIMIT']
            # Teto global adaptativo: frouxo enquanto o processo dá conta (não
            # pune público legítimo), apertado assim que a ocupação/latência
            # indica saturação — cortar carga cedo é o que evita o colapso.
            admission = app.extensions.get('admission')
            global_limit = (app.config['GLOBAL_RATE_LIMIT'] if admission is None
                            else admission.global_limit(app.config.get('GLOBAL_RATE_LIMIT_IDLE', 0),
                                                        app.config['GLOBAL_RATE_LIMIT']))
        allowed, retry = limiter.allow_with_retry(client_address(request), scope, limit, global_limit)
        if not allowed:
            response = jsonify(error='Muitas requisições. Tente novamente em instantes.')
            response.status_code = 429
            response.headers['Retry-After'] = str(retry)
            response.headers['Cache-Control'] = 'no-store'
            return response
        return None

    @app.after_request
    def security_headers(response):
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['Permissions-Policy'] = 'camera=(), microphone=(), geolocation=()'
        response.headers['Content-Security-Policy'] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
            "connect-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'"
        )
        if request.path.startswith('/stream/'):
            response.headers['Cache-Control'] = 'no-store'
        elif request.path.startswith('/catalog/') and (response.status_code not in (200, 304)
                                                      or 'Cache-Control' not in response.headers):
            # Não guardar buscas inválidas, falhas, resultados parciais ou limites.
            response.headers['Cache-Control'] = 'no-store'
        elif request.path.startswith('/meta/') and (response.status_code not in (200, 304)
                                                   or 'Cache-Control' not in response.headers):
            # CDN não deve guardar erros, resultados vazios ou respostas de limite.
            response.headers['Cache-Control'] = 'no-store'
        return response
