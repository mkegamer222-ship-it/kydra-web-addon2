"""Fonte de canais ao vivo com catálogo normalizado e streams HLS diretos."""
import threading
import time
from urllib.request import Request

from ...services.http import open_request
from .catalog import build_channels, hls_url, parse_m3u, search_key, utf16_key, valid_http_url
from .constants import CACHE_TTL, DEFAULT_UA, MAX_PLAYLIST_BYTES, PAGE_SIZE, PLAYLIST_URL
from .relay import RelayPayloadError, relay_path


class LiveChannels:
    """Expõe a playlist como catálogo Stremio do tipo ``tv``."""

    prefix = 'kydratv'
    catalog_id = 'kydra-tv'
    supports_tv = True
    genres = (
        '⚽ BAND SPORTS', '⚽ CAZÉ TV', '⚽ ESPN', '⚽ GOAT', '⚽ OneFootball',
        '⚽ PREMIERE', '⚽ SPORTV', '⚽ SPORTY NET', '⚽ XSPORTS', '✔️ ABERTOS',
        '✔️ BAND', '✔️ COMBATE', '✔️ DOCUMENTÁRIOS', '✔️ FILMES & SÉRIES',
        '✔️ GLOBO SUDESTE', '✔️ HBO', '✔️ INFANTIL', '✔️ JORNALISMO',
        '✔️ RECORD TV', '✔️ SBT', '✔️ SBT+', '✔️ TELECINE', '✔️ VARIEDADES',
        '✔️RELIGIOSOS',
    )

    def __init__(self, opener=open_request, cache_ttl=CACHE_TTL, clock=None):
        self._open = opener
        self._cache_ttl = cache_ttl
        self._clock = clock or time.monotonic
        self._lock = threading.RLock()
        self._channels = []
        self._by_slug = {}
        self._loaded_at = None

    def _fetch_playlist(self):
        request = Request(PLAYLIST_URL, headers={
            'User-Agent': DEFAULT_UA,
            'Accept': 'audio/x-mpegurl, application/x-mpegURL, application/vnd.apple.mpegurl, text/plain, */*',
        })
        with self._open(request, timeout=12) as response:
            status = getattr(response, 'status', 200)
            if status != 200:
                raise ValueError('A playlist de canais não está disponível')
            body = response.read(MAX_PLAYLIST_BYTES + 1)
        if len(body) > MAX_PLAYLIST_BYTES:
            raise ValueError('A playlist de canais excede o limite permitido')
        text = body.decode('utf-8-sig', 'replace')
        if not text.lstrip().startswith('#EXTM3U'):
            raise ValueError('A playlist de canais é inválida')
        return text

    def _refresh(self):
        with self._lock:
            if self._loaded_at is not None and self._clock() - self._loaded_at < self._cache_ttl:
                return
            try:
                channels = build_channels(parse_m3u(self._fetch_playlist()))
                channels = [channel for channel in channels if valid_http_url(channel.get('url'))]
                if not channels:
                    raise ValueError('A playlist de canais está vazia')
                # A lista e os termos normalizados mudam somente no refresh.
                channels.sort(key=lambda channel: utf16_key(channel['display_name']))
                for channel in channels:
                    channel['_search_name'] = search_key(channel.get('display_name'))
                    channel['_search_group'] = search_key(channel.get('group'))
            except Exception:
                # Uma falha temporária não remove um catálogo já carregado.
                if self._loaded_at is None:
                    raise
                self._loaded_at = self._clock()
                return
            self._channels = channels
            self._by_slug = {channel['slug']: channel for channel in channels}
            self._loaded_at = self._clock()

    @staticmethod
    def _meta(channel):
        group = str(channel.get('group') or '').strip()
        meta = {
            'id': f'kydratv:{channel["slug"]}',
            'type': 'tv',
            'name': channel['display_name'],
            'posterShape': 'landscape',
            'description': f'Canal ao vivo — {group}' if group else 'Canal ao vivo',
            'releaseInfo': 'Ao vivo',
            'runtime': 'LIVE',
            'tvType': 'Channel',
            'behaviorHints': {'isLive': True},
        }
        if group:
            meta['genres'] = [group]
        logo = str(channel.get('logo') or '').strip()
        if valid_http_url(logo):
            meta.update(poster=logo, background=logo, logo=logo)
        return meta

    def catalog(self, kind, genre='', search='', skip=0):
        if kind != 'tv':
            return []
        self._refresh()
        channels = self._channels
        if genre:
            channels = [channel for channel in channels if channel.get('group') == genre]
        if search:
            wanted = search_key(search)
            channels = [channel for channel in channels
                        if wanted in channel['_search_name'] or wanted in channel['_search_group']]
        try:
            offset = max(0, int(skip or 0))
        except (TypeError, ValueError):
            offset = 0
        return [self._meta(channel) for channel in channels[offset:offset + PAGE_SIZE]]

    def search(self, kind, query):
        return self.catalog(kind, search=query)

    def meta(self, kind, resid):
        if kind != 'tv':
            return None
        self._refresh()
        channel = self._by_slug.get(resid)
        return self._meta(channel) if channel else None

    def streams(self, kind, resid, season=None, episode=None):
        if kind != 'tv' or season is not None or episode is not None:
            return []
        self._refresh()
        channel = self._by_slug.get(resid)
        if not channel:
            return []
        url = hls_url(channel.get('url', ''))
        if not valid_http_url(url):
            return []
        try:
            compatibility_url = relay_path(url, playlist=True)
        except RelayPayloadError:
            return []
        return [{
            'url': compatibility_url,
            'title': 'Compatibilidade',
            '_relative': True,
            'behaviorHints': {'notWebReady': False},
        }]
