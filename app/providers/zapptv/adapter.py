"""Adaptador da fonte ZappTV para o protocolo Stremio do Kydra."""
import re
import threading
import time
from urllib.parse import urlsplit

from ...services.http import open_request
from .client import ZappTV
from .matching import matches, norm_title, similarity


DEFAULT_AUDIO_LANGUAGE = 'pt_BR'


class ZappTVSource:
    prefix = 'zeus'
    legacy_prefixes = ('zapptv',)
    display_name = '⚡Zeus⚡'
    # A sessão do upstream e suas chamadas são serializadas pelo lock abaixo.
    serialized = True

    def __init__(self):
        self._client = None
        self._lock = threading.RLock()

    def _get_client(self):
        if self._client is None:
            client = ZappTV()
            client.timeout = 6
            client._open = open_request
            try:
                client.guest_login()
            except SystemExit as exc:
                raise RuntimeError('Falha ao iniciar sessão ZappTV') from exc
            self._client = client
        return self._client

    def warmup(self):
        """Inicializa a sessão sob o mesmo lock usado pelas requisições."""
        with self._lock:
            self._get_client()

    def probe(self):
        """Checagem barata: sessão de convidado + busca neutra no catálogo."""
        with self._lock:
            client = self._get_client()
            rows = client.search_items("naruto", count=1)
        return {'ok': bool(rows), 'detail': f'{len(rows)} resultado(s) na busca neutra'}

    def search(self, kind, query):
        with self._lock:
            client = self._get_client()
            deadline = time.monotonic() + 12
            result = []
            for item in client.search_items(query, count=20):
                if time.monotonic() >= deadline:
                    break
                try:
                    detail = client.detail_info(item['resid'])
                except Exception:
                    continue
                if detail.get('found') and bool(detail.get('is_series')) == (kind == 'series'):
                    result.append(self._meta(kind, detail))
            return result

    def meta(self, kind, resid):
        with self._lock:
            client = self._get_client()
            detail = client.detail_info(resid)
            if not detail.get('found') or bool(detail.get('is_series')) != (kind == 'series'):
                return None
            meta = self._meta(kind, detail)
            if kind == 'series':
                season = detail.get('season') or 1
                meta['videos'] = [
                    {'id': f'{self.prefix}:{resid}:{season}:{episode["num"]}',
                     'title': episode['title'] or f'Episódio {episode["num"]}',
                     'season': season, 'episode': episode['num']}
                    for episode in client.episodes_items(resid)
                    if episode.get('num') and not episode.get('vipflag')
                ]
            return meta

    def streams_for_imdb(self, kind, metadata, season=None, episode=None):
        """Relaciona pelo título, ano, tipo, temporada e imagem; nunca pelo ID bruto."""
        titles = [metadata.get('name', '')] + list(metadata.get('alternative_titles') or [])
        titles = list(dict.fromkeys(
            title.strip() for title in titles if isinstance(title, str) and title.strip()))
        wanted = set()
        for title in titles:
            normalized = norm_title(title)
            if normalized:
                wanted.add(normalized)
        if not wanted:
            return []
        year_match = re.search(r'\b(19\d{2}|20\d{2})\b', str(metadata.get('releaseInfo', '')))
        year = int(year_match.group(1)) if year_match else 0
        image_paths = set(metadata.get('image_paths') or [])
        seen = set()
        found = []
        with self._lock:
            client = self._get_client()
            # O prazo mede a busca, não o login: em cold start o guest_login()
            # pode gastar a janela inteira e a busca terminaria antes de achar.
            deadline = time.monotonic() + 18
            for title in titles[:5]:
                if time.monotonic() >= deadline:
                    break
                try:
                    items = client.search_items(title, count=20)
                except Exception:
                    continue
                for item in items:
                    if time.monotonic() >= deadline:
                        break
                    resid = str(item.get('resid', ''))
                    if not resid or resid in seen or similarity(item.get('title', ''), wanted) < 0.93:
                        continue
                    seen.add(resid)
                    try:
                        detail = client.detail_info(resid)
                        if (time.monotonic() < deadline and not detail.get('vipflag')
                                and matches(detail, kind, wanted, year, season, image_paths)):
                            found.extend(self._streams(client, kind, resid, season, episode, detail))
                    except Exception:
                        continue
        return self._unique_streams(found)

    def streams(self, kind, resid, season=None, episode=None):
        with self._lock:
            return self._streams(self._get_client(), kind, resid, season, episode)

    def _streams(self, client, kind, resid, season=None, episode=None, detail=None):
        episode_resid = ''
        if kind == 'series':
            detail = detail if detail is not None else client.detail_info(resid)
            if not detail.get('found') or not detail.get('is_series') or detail.get('vipflag'):
                return []
            try:
                requested_season = int(season)
                requested_episode = int(episode)
            except (TypeError, ValueError):
                return []
            if requested_season != (detail.get('season') or 1):
                return []
            match = next((item for item in client.episodes_items(resid)
                          if item.get('num') == requested_episode and not item.get('vipflag')), None)
            if not match:
                return []
            episode_resid = str(match['resid'])
        elif kind != 'movie':
            return []

        info = client.playback_info(resid, episode_resid, audio=DEFAULT_AUDIO_LANGUAGE)
        if info.get('code') != 200 or info.get('previewduration'):
            return []
        tracks = [stream for stream in (info.get('streams') or [])
                  if isinstance(stream, dict)]
        requested_language = DEFAULT_AUDIO_LANGUAGE.casefold().replace('-', '_')
        localized_tracks = [
            track for track in tracks
            if not track.get('language')
            or str(track['language']).strip().casefold().replace('-', '_') == requested_language
        ]
        if localized_tracks:
            tracks = localized_tracks

        streams = []
        for stream in tracks:
            url = stream.get('url')
            # A real URL in playback is the upstream's availability decision;
            # VIP/login flags may remain set for an entitled guest/trial stream.
            if (not isinstance(url, str) or urlsplit(url).scheme.lower() not in ('http', 'https')):
                continue
            quality = str(stream.get('quality') or '').strip()
            label = str(stream.get('label') or '').strip()
            if quality and quality.casefold() not in label.casefold():
                title = f'{quality} · {label}' if label else quality
            else:
                title = label or quality or 'Reproduzir'
            streams.append({'name': 'ZappTV', 'title': title, 'url': url})
        return self._unique_streams(streams)

    @staticmethod
    def _unique_streams(streams):
        """Remove retransmissões idênticas, mas preserva qualidades no mesmo master URL."""
        unique = {}
        for stream in streams:
            unique.setdefault((stream['url'], stream['title']), stream)
        return list(unique.values())

    def _meta(self, kind, detail):
        meta = {'id': f'{self.prefix}:{detail["resid"]}', 'type': kind, 'name': detail['title']}
        for source, target in (
                ('posterurl', 'poster'), ('bgposterurl', 'background'),
                ('description', 'description')):
            if detail.get(source):
                meta[target] = detail[source]
        if detail.get('year'):
            meta['releaseInfo'] = str(detail['year'])
        return meta
