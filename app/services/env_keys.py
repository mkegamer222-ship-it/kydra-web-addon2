"""Leitura de chaves configuradas no ambiente (painel do Render).

O valor de uma chave nunca aparece em resposta, log ou repositório: só o
**nome** da variável encontrada. Isso permite diagnosticar "a variável não
chegou no processo" sem expor segredo.

A busca aceita nomes próximos: além dos nomes canônicos, qualquer variável que
comece pelo prefixo da fonte e contenha ``KEY``/``CHAVE``/``TOKEN``/``SECURITY``
é aceita. Assim, quem digitou ``TMDB_KEY`` no painel não precisa renomear.
"""
import os

_HINTS = ('key', 'chave', 'token', 'security', 'segredo', 'secret')


def _usable(name, value):
    text = str(value or '').strip()
    if not text or len(text) > 4096:
        return False
    # Não confundir com URL/JSON colados por engano no painel.
    return not text.lower().startswith(('http://', 'https://', '{', '['))


def find_key(prefixes, canonical=(), hints=None):
    """``(nome, valor)`` da primeira variável aceita, ou ``('', '')``.

    ``hints`` substitui a lista padrão de sufixos de credencial: variáveis de
    configuração (``FILMOQUIZ_HOST``) não têm ``KEY``/``TOKEN`` no nome e
    seriam ignoradas. Os nomes canônicos são sempre aceitos.
    """
    for name in canonical:
        value = os.environ.get(name, '')
        if _usable(name, value):
            return name, value.strip()
    accept = _HINTS if hints is None else tuple(hints)
    found = []
    for name, value in os.environ.items():
        upper = name.upper()
        if not any(prefix in upper for prefix in prefixes):
            continue
        if not any(hint in name.lower() for hint in accept):
            continue
        if _usable(name, value):
            # Nomes mais curtos são mais gerais (TMDB_KEY antes de TMDB_KEY_X1).
            found.append((len(name), name, value.strip()))
    if not found:
        return '', ''
    found.sort()
    return found[0][1], found[0][2]


def key_status(prefixes, canonical=(), hints=None):
    """Nome da variável em uso (nunca o valor) para diagnóstico."""
    return find_key(prefixes, canonical, hints)[0]
