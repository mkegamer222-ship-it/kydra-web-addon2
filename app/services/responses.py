"""Respostas JSON serializadas (e comprimidas) uma única vez.

CPU é o recurso mais escasso do plano (0,1 núcleo no Render Free). Uma lista de
metadados grande custa dezenas de KB de JSON e alguns KB de gzip **por
requisição**; sob rajada, esse trabalho repetido é o que empurra a latência para
segundos.

Aqui a serialização e a compressão acontecem uma vez por página e os bytes
ficam prontos nos caches de resposta. A saída é idêntica à de ``jsonify``
(mesmo provedor JSON do app), só que sem recalcular nada a cada acerto.
"""
import gzip
import brotli

from .encoding import choose_encoding

from flask import Response, request

LEVEL = 9
MIN_GZIP = 256


def _prepare_bytes(raw, content_type):
    gzip_data = br_data = None
    if len(raw) >= MIN_GZIP:
        gzip_data = gzip.compress(raw, compresslevel=LEVEL, mtime=0)
        # Nível moderado: catálogos podem ser montados em tempo de requisição.
        br_data = brotli.compress(raw, quality=5)
        if len(gzip_data) >= len(raw):
            gzip_data = None
        if len(br_data) >= len(raw):
            br_data = None
    return raw, gzip_data, content_type, br_data


def prepare(app, payload):
    """Serializa e prepara variantes uma vez por entrada no cache."""
    base = app.json.response(payload)
    return _prepare_bytes(base.get_data(), base.headers.get('Content-Type', 'application/json'))


def prepare_text(text, content_type='text/html; charset=utf-8'):
    return _prepare_bytes(text.encode('utf-8'), content_type)


def build(entry, cache_control=None, status=200):
    """Seleciona a melhor variante aceita sem recompressão por requisição."""
    raw, gzip_data, content_type, br_data = entry
    variants = {'gzip': gzip_data, 'br': br_data}
    sizes = {name: len(data) for name, data in variants.items() if data is not None}
    encoding = choose_encoding(sizes, sizes=sizes)
    response = Response(variants[encoding] if encoding else raw,
                        status=status, content_type=content_type)
    if encoding:
        response.headers['Content-Encoding'] = encoding
    if gzip_data is not None or br_data is not None:
        response.vary.add('Accept-Encoding')
    if cache_control:
        response.headers['Cache-Control'] = cache_control
    return response


def entry_size(entry):
    return sum(len(entry[index]) for index in (0, 1, 3) if entry[index])
