"""Cabeçalhos e controles de abuso compatíveis com o protocolo Stremio."""
from flask import jsonify, request
from .limits import RateLimiter, client_address


def install_security(app):
    limiter = RateLimiter()
    app.extensions['kydra_rate_limiter'] = limiter

    @app.before_request
    def protect_resource():
        path = request.path
        if not path.startswith(('/stream/', '/catalog/', '/meta/', '/hls/')):
            return None
        # Flask executaria a mesma função de GET para HEAD, inclusive trabalho externo.
        if request.method == 'HEAD':
            response = jsonify(error='Método não permitido')
            response.status_code = 405
            response.headers['Allow'] = 'GET, OPTIONS'
            return response
        if request.method != 'GET':
            return None
        if path.startswith('/hls/'):
            # Segmentos HLS são requisições frequentes e não podem consumir o limite de streams JSON.
            scope = 'media'
            limit = app.config['MEDIA_RATE_LIMIT']
            global_limit = 0
        else:
            scope = 'stream' if path.startswith('/stream/') else 'metadata'
            limit = app.config['STREAM_RATE_LIMIT'] if scope == 'stream' else app.config['METADATA_RATE_LIMIT']
            global_limit = app.config['GLOBAL_RATE_LIMIT']
        if not limiter.allow(client_address(request), scope, limit, global_limit):
            response = jsonify(error='Muitas requisições. Tente novamente em instantes.')
            response.status_code = 429
            response.headers['Retry-After'] = '60'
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
        return response
