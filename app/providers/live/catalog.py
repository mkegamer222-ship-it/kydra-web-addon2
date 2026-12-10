"""Normalização da playlist e do catálogo de canais ao vivo."""
import re
import unicodedata
from urllib.parse import urlsplit, urlunsplit

QUALITY_TOKENS = ('FHD', 'HD', 'SD', '4K', 'UHD', 'H265', 'HEVC')
SUPERSCRIPT = '²³¹'
QUALITY_RE = re.compile(
    r'\s+(?:' + '|'.join(QUALITY_TOKENS) + r')([' + SUPERSCRIPT + r']?)\s*$',
    re.IGNORECASE,
)
ATTR_RE = re.compile(r'([a-zA-Z-]+)="([^"]*)"')
STREAM_ID_RE = re.compile(r'/(\d+)\.(?:ts|m3u8)(?:\?|$)')


def clean_name(name):
    """Remove o token final de qualidade sem perder variações sobrescritas."""
    match = QUALITY_RE.search(name)
    if match:
        text = name[:match.start()] + ' ' + (match.group(1) or '') + name[match.end():]
    else:
        text = name
    return re.sub(r'\s+', ' ', text).strip()


def slugify(text):
    """Gera um identificador estável, sem acentos e com colisões resolvidas depois."""
    text = re.sub('[' + SUPERSCRIPT + ']', '', text)
    text = unicodedata.normalize('NFKD', text)
    text = ''.join(char for char in text if not unicodedata.combining(char))
    text = text.lower().replace('&', '').replace('+', '')
    return re.sub(r'[^a-z0-9]+', '-', text).strip('-')


def parse_m3u(text):
    """Converte entradas EXTINF da playlist em dicionários simples."""
    entries = []
    pending = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith('#EXTINF'):
            attrs = dict(ATTR_RE.findall(line))
            display = line.split(',', 1)[1].strip() if ',' in line else ''
            pending = {
                'name': display,
                'tvg_id': attrs.get('tvg-id', ''),
                'tvg_name': attrs.get('tvg-name', ''),
                'logo': attrs.get('tvg-logo', ''),
                'group': attrs.get('group-title', ''),
                'url': '',
            }
        elif line.startswith('#'):
            continue
        elif pending is not None:
            pending['url'] = line
            match = STREAM_ID_RE.search(line)
            pending['stream_id'] = match.group(1) if match else None
            entries.append(pending)
            pending = None
    return entries


def build_channels(entries):
    """Deduplica por origem/nome e resolve slugs repetidos em ordem de aparição."""
    seen = set()
    ordered = []
    for entry in entries:
        key = (entry.get('tvg_id', ''), clean_name(entry['name']))
        if key in seen:
            continue
        seen.add(key)
        ordered.append(entry)

    used = set()
    channels = []
    for entry in ordered:
        display = clean_name(entry['name'])
        base = slugify(display) or 'canal'
        slug = base
        counter = 2
        while slug in used:
            slug = f'{base}-{counter}'
            counter += 1
        used.add(slug)
        channel = dict(entry)
        channel['slug'] = slug
        channel['display_name'] = display
        channels.append(channel)
    return channels


def hls_url(url):
    """Usa a variante HLS do canal, preservando parâmetros existentes."""
    parts = urlsplit(url)
    if parts.scheme not in ('http', 'https') or not parts.netloc:
        return ''
    path = re.sub(r'\.(?:ts|m3u8)$', '.m3u8', parts.path, flags=re.IGNORECASE)
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, parts.fragment))


def valid_http_url(url):
    value = str(url or '').strip()
    if not value or any(char.isspace() for char in value):
        return False
    try:
        parts = urlsplit(value)
    except ValueError:
        return False
    return parts.scheme in ('http', 'https') and bool(parts.netloc)


def search_key(value):
    value = unicodedata.normalize('NFKD', str(value or '').casefold())
    return ''.join(char for char in value if not unicodedata.combining(char))


def utf16_key(value):
    """Reproduz a ordenação por unidades UTF-16 usada no catálogo."""
    return str(value).encode('utf-16-be')
