"""Adaptador da primeira fonte. O cliente original permanece em reference/."""
import re
import threading
import time

from ...services.http import open_request
from .reference.zapptv_api import ZappTV
from .reference.zapptv_tmdb import norm_title
from .matching import matches, similarity


class SourceOne:
    prefix = 'kydra1'
    display_name = '⚡ ZapZap ⚡'

    def __init__(self):
        self._client = None
        self._lock = threading.RLock()

    def _get_client(self):
        if self._client is None:
            client = ZappTV()
            client.timeout = 6
            # Conexões reaproveitadas: busca + detalhe + playback de uma mesma
            # resolução evitam repetir handshake TCP/TLS por chamada.
            client._open = open_request
            try:
                client.guest_login(quiet=True)
            except SystemExit as exc:
                raise RuntimeError('Falha ao iniciar sessão da fonte') from exc
            self._client = client
        return self._client

    def search(self, kind, query):
        deadline = time.monotonic() + 12
        with self._lock:
            client = self._get_client()
            items = client.search_items(query, count=20)
            result = []
            for item in items:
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
                meta['videos'] = [{'id': f'{self.prefix}:{resid}:{season}:{e["num"]}',
                                   'title': e['title'] or f'Episódio {e["num"]}',
                                   'season': season, 'episode': e['num']}
                                  for e in client.episodes_items(resid) if e.get('num')]
            return meta

    def streams_for_imdb(self, kind, metadata, season=None, episode=None):
        """Encontra por título e ano; não supõe que IDs da fonte sejam IDs IMDb."""
        titles = [metadata.get('name', '')] + list(metadata.get('alternative_titles') or [])
        titles = list(dict.fromkeys(title.strip() for title in titles if isinstance(title, str) and title.strip()))
        wanted = {norm_title(title) for title in titles}
        if not wanted:
            return []
        year_match = re.search(r'\b(19\d{2}|20\d{2})\b', str(metadata.get('releaseInfo', '')))
        year = int(year_match.group(1)) if year_match else 0
        seen = set()
        found = []
        image_paths = set(metadata.get('image_paths') or [])
        deadline = time.monotonic() + 18
        with self._lock:
            client = self._get_client()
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
                    resid = str(item['resid'])
                    if resid in seen or similarity(item.get('title', ''), wanted) < 0.93:
                        continue
                    seen.add(resid)
                    try:
                        detail = client.detail_info(resid)
                        if time.monotonic() < deadline and matches(detail, kind, wanted, year, season, image_paths):
                            found.extend(self._streams(client, kind, resid, season, episode, detail))
                    except Exception:
                        continue
        # Preserve todas as opções encontradas, sem duplicar URLs idênticas.
        unique = {}
        for stream in found:
            unique.setdefault(stream['url'], stream)
        return list(unique.values())

    def streams(self, kind, resid, season=None, episode=None):
        with self._lock:
            return self._streams(self._get_client(), kind, resid, season, episode)

    def _streams(self, client, kind, resid, season=None, episode=None, detail=None):
        ep = ''
        if kind == 'series':
            detail = detail if detail is not None else client.detail_info(resid)
            if not detail.get('found') or not detail.get('is_series') or int(season) != (detail.get('season') or 1):
                return []
            match = next((e for e in client.episodes_items(resid) if e['num'] == int(episode)), None)
            if not match:
                return []
            ep = str(match['resid'])
        info = client.playback_info(resid, ep)
        if info.get('code') != 200 or info.get('previewduration'):
            return []
        return [{'name': 'Kydra', 'title': s.get('label') or s.get('quality') or 'Reproduzir', 'url': s['url']}
                for s in info.get('streams', []) if s.get('url', '').startswith(('https://', 'http://')) and not s.get('vipflag')]

    def _meta(self, kind, detail):
        meta = {'id': f'{self.prefix}:{detail["resid"]}', 'type': kind, 'name': detail['title']}
        for source, target in [('posterurl', 'poster'), ('bgposterurl', 'background'), ('description', 'description')]:
            if detail.get(source):
                meta[target] = detail[source]
        if detail.get('year'):
            meta['releaseInfo'] = str(detail['year'])
        return meta
