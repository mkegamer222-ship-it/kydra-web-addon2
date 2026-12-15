"""Compressão HTTP de texto, sem alterar imagens ou respostas parciais.

Respostas prontas usam gzip nível 9 em cache; respostas dinâmicas usam nível
moderado para não esgotar a CPU sob carga. Só comprime quando economiza bytes.
"""
import gzip
import brotli

from .encoding import choose_encoding

from flask import request

COMPRESSIBLE_TYPES = frozenset({
    'application/json', 'text/html', 'text/plain', 'text/css',
    'application/javascript', 'text/javascript',
})
MIN_SIZE = 256
MAX_SIZE = 2_000_000
LEVEL = 6
LEVEL_UNDER_PRESSURE = 1


def install_compression(app):
    @app.after_request
    def compress_response(response):
        content_type = response.headers.get('Content-Type', '').lower().split(';')[0].strip()
        static_text = request.path.startswith('/static/') and content_type in (
            'text/css', 'application/javascript', 'text/javascript')
        # send_file valida o ETag antes deste hook. Um validador fraco representa
        # o mesmo arquivo tanto em gzip quanto em identidade, inclusive no 304.
        if static_text and response.status_code in (200, 304):
            response.vary.add('Accept-Encoding')
            etag, _ = response.get_etag()
            if etag:
                response.set_etag(etag, weak=True)
        if ((request.method != 'GET' and not (request.method == 'HEAD' and static_text))
                or not 200 <= response.status_code < 300
                or response.status_code == 206 or response.headers.get('Content-Range')
                or response.headers.get('Content-Encoding')
                or (response.direct_passthrough and not static_text)
                or content_type not in COMPRESSIBLE_TYPES):
            return response
        if static_text:
            response.direct_passthrough = False
        data = response.get_data()
        if len(data) < MIN_SIZE or len(data) > MAX_SIZE:
            return response
        response.vary.add('Accept-Encoding')
        encoding = choose_encoding(('br', 'gzip'))
        if not encoding:
            return response
        admission = app.extensions.get('admission')
        saturated = admission is not None and admission.saturated

        def compress():
            if encoding == 'br':
                return brotli.compress(data, quality=1 if saturated else 5)
            level = LEVEL_UNDER_PRESSURE if saturated else LEVEL
            return gzip.compress(data, compresslevel=level, mtime=0)

        if static_text and response.get_etag()[0]:
            cache = app.extensions['static_response_cache']
            key = ('static-compressed', encoding, request.path, response.get_etag()[0])
            compressed = cache.get(key, compress)
        else:
            compressed = compress()
        if len(compressed) < len(data):
            response.set_data(compressed)
            response.headers['Content-Encoding'] = encoding
        return response
