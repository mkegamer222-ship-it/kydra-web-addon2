"""Fonte somente de streams: usa IDs IMDb recebidos da busca do Cinemeta."""
import ipaddress
import re
from urllib.parse import urlsplit

from .client import Client

# ``Áudio · Qualidade`` na primeira linha e ``Fonte N`` na segunda.
LABEL = re.compile(r'^\s*(Dublado|Legendado)\s*·\s*([^\n]{1,40})\s*\n?\s*(Fonte\s*\d{1,2})?\s*$')


def public_url(value):
    if not isinstance(value, str) or len(value) > 4096 or any(c.isspace() for c in value):
        return False
    try:
        parts = urlsplit(value)
        host = (parts.hostname or '').lower().rstrip('.')
        if (parts.scheme not in ('https', 'http') or not host or parts.username or parts.password
                or parts.port not in (None, 80, 443) or host == 'localhost'
                or host.endswith(('.local', '.localhost', '.internal'))):
            return False
        try:
            return ipaddress.ip_address(host).is_global
        except ValueError:
            return '.' in host
    except ValueError:
        return False


def format_label(title):
    """``Dublado · 4K HDR\nFonte 2`` -> ``Dublado · 4K HDR · Fonte 2``."""
    match = LABEL.fullmatch(str(title or ''))
    if not match:
        return ''
    audio, quality = match[1], ' '.join(match[2].split())
    parts = [audio, quality] + ([match[3]] if match[3] else [])
    return ' · '.join(parts)


class Ligeirinho:
    prefix = None
    display_name = '🏃 Ligeirinho 🏃'
    # Fonte secundária: entra depois das prioritárias e não trava a resposta.
    priority = 30

    def __init__(self, client=None):
        self.client = client or Client()

    def streams_for_imdb(self, kind, metadata, season=None, episode=None):
        if kind not in ('movie', 'series') or not isinstance(metadata, dict):
            return []
        imdb_id = metadata.get('imdb_id') or metadata.get('id')
        if not isinstance(imdb_id, str) or not re.fullmatch(r'tt\d{1,12}', imdb_id):
            return []
        identifier = imdb_id
        if kind == 'series':
            if not str(season).isdigit() or not str(episode).isdigit():
                return []
            identifier = f'{imdb_id}:{int(season)}:{int(episode)}'
        try:
            rows = self.client.streams(kind, identifier)
        except Exception:
            return []
        output, seen = [], set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            url = row.get('url')
            if not public_url(url) or url in seen:
                continue
            seen.add(url)
            output.append({
                'url': url,
                'title': format_label(row.get('title')) or 'Qualidade não informada',
                'behaviorHints': {'notWebReady': True},
            })
        return output
