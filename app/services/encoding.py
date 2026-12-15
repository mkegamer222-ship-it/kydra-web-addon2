"""Negociação das codificações que o addon oferece."""
from flask import request


def choose_encoding(available, sizes=None):
    """Prioriza q maior; em empate, menor tamanho ou Brotli por padrão.

    Sem cabeçalho explícito mantemos identidade para clientes antigos.
    ``available`` contém somente formatos já disponíveis ou possíveis.
    """
    if not request.headers.get('Accept-Encoding'):
        return None
    choices = [(request.accept_encodings.quality(name) or 0, name)
               for name in ('br', 'gzip') if name in available]
    # Em empate, prefira a variante já preparada com menos bytes.
    # Sem tamanhos disponíveis, preserva a preferência por Brotli.
    best = max(choices, key=lambda item: (item[0], -(sizes or {}).get(item[1], 0)),
               default=(0, None))
    return best[1] if best[0] > 0 else None
