"""Filtro de origens de navegador, não uma autenticação de aplicativos."""
from urllib.parse import urlsplit

from flask import current_app, request

DEFAULT_ORIGINS = frozenset({
    'https://web.stremio.com', 'https://app.strem.io',
    'https://web.strem.io', 'https://web.nuvioapp.space',
    'http://localhost', 'https://localhost',
})


def origin_allowed(origin):
    # Aplicativos nativos e alguns webviews não enviam Origin ou usam "null".
    # Nenhum deles prova que a chamada veio de um aplicativo confiável.
    if not origin or origin == 'null':
        return True
    try:
        parts = urlsplit(origin)
        if (parts.scheme not in ('http', 'https') or not parts.hostname
                or parts.username or parts.password or parts.path or parts.query or parts.fragment):
            return False
        # Valida também a porta para rejeitar origens malformadas.
        _ = parts.port
    except ValueError:
        return False
    normalized = origin.lower()
    extra = current_app.config.get('ALLOWED_ADDON_ORIGINS', ())
    return (normalized in DEFAULT_ORIGINS or normalized in extra
            or parts.netloc.lower() == request.host.lower())
