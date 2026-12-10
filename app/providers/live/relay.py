"""Relay HLS local para oferecer uma conexão de compatibilidade aos canais."""
import base64
import binascii
import ipaddress
import json
import re
from urllib.parse import urljoin, urlsplit
from urllib.request import Request

from ...services.http import open_request
from .constants import DEFAULT_UA, MAX_RELAY_BYTES, RELAY_ALLOWED_HOSTS, RELAY_TIMEOUT

PAYLOAD_RE = re.compile(r'^[A-Za-z0-9_-]+$')
URI_ATTR_RE = re.compile(r'(\bURI\s*=\s*")([^"]*)(")')
MAX_PAYLOAD_CHARS = 8192
MAX_PAYLOAD_BYTES = 4096


class RelayPayloadError(ValueError):
    """Payload inválido ou URL fora da lista permitida."""


class RelayUpstreamError(RuntimeError):
    """Falha ao buscar ou reescrever um recurso da origem."""


def allowed_media_url(url):
    value = str(url or '').strip()
    if not value or any(char.isspace() for char in value):
        return False
    try:
        parts = urlsplit(value)
        host = (parts.hostname or '').lower().rstrip('.')
        port = parts.port
    except ValueError:
        return False
    if parts.scheme not in ('http', 'https') or not host:
        return False
    if parts.username is not None or parts.password is not None:
        return False
    if port not in (None, 80, 443):
        return False
    if host in RELAY_ALLOWED_HOSTS:
        return True
    try:
        # A origem redireciona para um IP público; os segmentos precisam
        # continuar nesse host depois da reescrita da playlist.
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return False


def allowed_redirect_url(url):
    return allowed_media_url(url)


def encode_payload(url):
    if not allowed_media_url(url):
        raise RelayPayloadError('URL de mídia não permitida')
    raw = json.dumps({'u': url}, separators=(',', ':')).encode('utf-8')
    return base64.urlsafe_b64encode(raw).decode('ascii').rstrip('=')


def decode_payload(payload):
    if not isinstance(payload, str) or not PAYLOAD_RE.fullmatch(payload) or len(payload) > MAX_PAYLOAD_CHARS:
        raise RelayPayloadError('Payload inválido')
    try:
        padded = payload + '=' * (-len(payload) % 4)
        raw = base64.b64decode(padded.encode('ascii'), altchars=b'-_', validate=True)
    except (binascii.Error, UnicodeEncodeError, ValueError) as exc:
        raise RelayPayloadError('Payload inválido') from exc
    if len(raw) > MAX_PAYLOAD_BYTES:
        raise RelayPayloadError('Payload muito grande')
    try:
        data = json.loads(raw.decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RelayPayloadError('Payload inválido') from exc
    url = data.get('u') if isinstance(data, dict) else None
    if not isinstance(url, str) or not allowed_media_url(url):
        raise RelayPayloadError('URL de mídia não permitida')
    return url


def relay_path(url, playlist=False):
    payload = encode_payload(url)
    return f'/hls/{payload}.m3u8' if playlist else f'/hls/seg/{payload}'


def rewrite_playlist(text, base_url):
    """Reescreve variantes, segmentos e atributos URI para passar pelo relay local."""
    def wrap(uri):
        absolute = urljoin(base_url, uri)
        if urlsplit(absolute).scheme not in ('http', 'https'):
            return uri
        try:
            return relay_path(absolute)
        except RelayPayloadError as exc:
            raise RelayUpstreamError('A playlist aponta para uma URL não permitida') from exc

    output = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            output.append(line)
        elif stripped.startswith('#'):
            if 'URI="' in stripped:
                line = URI_ATTR_RE.sub(lambda match: match.group(1) + wrap(match.group(2)) + match.group(3), line)
            output.append(line)
        else:
            output.append(wrap(stripped))
    return '\n'.join(output) + '\n'


def _fetch(url, opener):
    if not allowed_media_url(url):
        raise RelayPayloadError('URL de mídia não permitida')
    request = Request(url, headers={
        'User-Agent': DEFAULT_UA,
        'Accept': 'application/vnd.apple.mpegurl, audio/x-mpegurl, application/x-mpegURL, video/mp2t, */*',
    })
    try:
        # ``validator`` confere cada salto de redirecionamento (o urlopen
        # anterior só validava a URL final) e o pool reaproveita a conexão
        # TLS com o host de mídia entre segmentos.
        if getattr(opener, 'accepts_validator', False):
            response_cm = opener(request, timeout=RELAY_TIMEOUT,
                                 validator=allowed_redirect_url)
        else:
            response_cm = opener(request, timeout=RELAY_TIMEOUT)
        with response_cm as response:
            status = getattr(response, 'status', 200)
            if status != 200:
                raise RelayUpstreamError('A origem recusou a requisição')
            headers = getattr(response, 'headers', {}) or {}
            body = response.read(MAX_RELAY_BYTES + 1)
            final_url = response.geturl() if hasattr(response, 'geturl') else url
    except RelayUpstreamError:
        raise
    except Exception as exc:
        raise RelayUpstreamError('Falha ao acessar a origem') from exc
    if len(body) > MAX_RELAY_BYTES:
        raise RelayUpstreamError('Recurso da origem muito grande')
    if not allowed_redirect_url(final_url):
        raise RelayUpstreamError('Redirecionamento da origem não permitido')
    return headers, body, final_url


def relay_content(payload, opener=open_request):
    """Devolve corpo, content-type e política de cache de um recurso relayed."""
    url = decode_payload(payload)
    headers, body, final_url = _fetch(url, opener)
    content_type = str(headers.get('Content-Type') or headers.get('content-type') or '')
    if 'mpegurl' in content_type.lower() or body.lstrip().startswith(b'#EXTM3U'):
        try:
            # A origem redireciona a playlist para um IP público e as URIs
            # relativas precisam ser resolvidas contra esse endereço final.
            rewritten = rewrite_playlist(body.decode('utf-8-sig', 'replace'), final_url)
        except RelayUpstreamError:
            raise
        except Exception as exc:
            raise RelayUpstreamError('Playlist inválida') from exc
        return rewritten.encode('utf-8'), 'application/vnd.apple.mpegurl', 'no-store'
    return body, content_type or 'application/octet-stream', 'public, max-age=14400'
