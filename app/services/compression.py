"""Compressão gzip das respostas de texto quando o cliente aceita.

Nível 5 e limiar de 1 KB (pesquisa: níveis altos não compensam em CPU, e
respostas minúsculas crescem com o cabeçalho). Só texto — imagens e HLS já
comprimidos são ignorados. Clientes Stremio (okhttp/fetch) descompactam
automaticamente quando enviam ``Accept-Encoding: gzip``.
"""
import gzip

from flask import request

COMPRESSIBLE_TYPES = frozenset({
    'application/json',
    'text/html',
    'text/plain',
    'text/css',
    'application/javascript',
    'text/javascript',
})
MIN_SIZE = 1024
LEVEL = 5


def install_compression(app):
    @app.after_request
    def compress_response(response):
        if (request.method != 'GET'
                or response.direct_passthrough
                or not 200 <= response.status_code < 300
                or response.headers.get('Content-Encoding')
                or 'gzip' not in request.headers.get('Accept-Encoding', '').lower()):
            return response
        content_type = response.headers.get('Content-Type', '').lower().split(';')[0].strip()
        if content_type not in COMPRESSIBLE_TYPES:
            return response
        data = response.get_data()
        if len(data) < MIN_SIZE:
            return response
        response.set_data(gzip.compress(data, LEVEL))
        response.headers['Content-Encoding'] = 'gzip'
        response.headers['Vary'] = 'Accept-Encoding'
        return response
