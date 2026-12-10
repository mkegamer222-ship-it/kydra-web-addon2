"""Resolução por título para streams públicos da fonte Carnaval."""
import ipaddress
import re
from urllib.parse import urlsplit

from .client import Client, HOSTS
from ..zapptv.reference.zapptv_tmdb import norm_title, split_season


def valid_id(value):
    return bool(re.fullmatch(r'\d{1,24}', str(value or '')))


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


def _blocked(item):
    # Não oferecer prévias ou opções indicadas como pagas/bloqueadas pela origem.
    return any(item.get(key) not in (None, False, 0, '0', '') for key in
               ('permissionDenied', 'isPreview', 'premiumProPermission', 'vip', 'vipFlag'))


class Carnaval:
    prefix = 'kydra3'
    display_name = '🎭 Carnaval 🎭'

    def __init__(self, client=None):
        self.client = client or Client()

    def search(self, kind, query):
        if kind not in ('movie', 'series') or not query.strip():
            return []
        results, seen = [], set()
        for row in self.client.search(query)[:20]:
            if not isinstance(row, dict) or not valid_id(row.get('id')):
                continue
            identifier = str(row['id'])
            if identifier in seen:
                continue
            seen.add(identifier)
            try:
                detail = self.client.detail(identifier)
                item = self._meta(kind, detail)
                if item:
                    results.append(item)
            except Exception:
                continue
        return results

    def _meta(self, kind, detail):
        if (not isinstance(detail, dict) or _blocked(detail) or not valid_id(detail.get('id'))
                or str(detail.get('movieType')) != ('2' if kind == 'movie' else '1')
                or not isinstance(detail.get('title'), str) or not detail['title'].strip()):
            return None
        item = {'id': f"{self.prefix}:{detail['id']}", 'type': kind, 'name': detail['title'].strip()}
        for keys, target in ((('coverVerticalImage', 'coverVerticalUrl', 'coverUrl', 'imageUrl', 'poster'), 'poster'),
                             (('coverHorizontalImage', 'coverHorizontalUrl', 'background'), 'background')):
            image = next((detail.get(key) for key in keys if public_url(detail.get(key))), None)
            if image:
                item[target] = image
        description = detail.get('introduction') or detail.get('description')
        if isinstance(description, str) and description.strip():
            item['description'] = description.strip()[:4000]
        return item

    def meta(self, kind, identifier):
        if kind not in ('movie', 'series') or not valid_id(identifier):
            return None
        detail = self.client.detail(identifier)
        item = self._meta(kind, detail)
        if not item or str(detail['id']) != str(identifier):
            return None
        if kind == 'series':
            seasons = detail.get('seasons') if isinstance(detail.get('seasons'), list) else []
            if not seasons:
                seasons = [{'number': 1, 'movieId': identifier}]
            videos, seen = [], set()
            for season in seasons[:50]:
                if not isinstance(season, dict) or not valid_id(season.get('number')) or not valid_id(season.get('movieId')):
                    continue
                number, season_id = int(season['number']), str(season['movieId'])
                if number < 1 or number > 999:
                    continue
                try:
                    season_detail = detail if season_id == str(identifier) else self.client.detail(season_id)
                except Exception:
                    continue
                if not isinstance(season_detail, dict) or _blocked(season_detail):
                    continue
                episodes = season_detail.get('episodes')
                if not isinstance(episodes, list):
                    continue
                for ep in episodes[:500]:
                    if not isinstance(ep, dict) or _blocked(ep) or not valid_id(ep.get('id')) or not valid_id(ep.get('number')):
                        continue
                    ep_number = int(ep['number'])
                    if ep_number < 1 or ep_number > 9999 or (number, ep_number) in seen:
                        continue
                    seen.add((number, ep_number))
                    title = ep.get('title')
                    videos.append({'id': f'{self.prefix}:{identifier}:{number}:{ep_number}',
                                   'title': title.strip()[:200] if isinstance(title, str) and title.strip() else f'Episódio {ep_number}',
                                   'season': number, 'episode': ep_number})
            item['videos'] = videos
        return item

    def streams(self, kind, identifier, season=None, episode=None):
        if kind not in ('movie', 'series') or not valid_id(identifier):
            return []
        if kind == 'series' and (not valid_id(season) or not valid_id(episode)):
            return []
        detail = self.client.detail(identifier)
        if not self._meta(kind, detail) or str(detail['id']) != str(identifier):
            return []
        return self._streams_from_detail(kind, detail, season, episode)

    def streams_for_imdb(self, kind, metadata, season=None, episode=None):
        if kind not in ('movie', 'series') or not isinstance(metadata, dict):
            return []
        if kind == 'series' and (not str(season).isdigit() or not str(episode).isdigit()):
            return []
        titles = [metadata.get('name')] + list(metadata.get('alternative_titles') or [])
        titles = list(dict.fromkeys(t.strip() for t in titles if isinstance(t, str) and t.strip()))[:5]
        wanted = {norm_title(t) for t in titles} - {''}
        if not wanted:
            return []
        candidates = {}
        for title in titles:
            for row in self.client.search(title)[:20]:
                if not isinstance(row, dict) or not valid_id(row.get('id')):
                    continue
                base, row_season = split_season(str(row.get('title') or ''))
                if norm_title(base) in wanted and (kind != 'series' or row_season in (None, 1)):
                    candidates[str(row['id'])] = row
        # Empates sem evidência externa não devem escolher um remake ao acaso.
        matches = []
        for identifier in list(candidates)[:10]:
            detail = self.client.detail(identifier)
            if not isinstance(detail, dict) or _blocked(detail):
                continue
            source_type = detail.get('movieType')
            if str(source_type) != ('2' if kind == 'movie' else '1'):
                continue
            base, _ = split_season(str(detail.get('title') or ''))
            if norm_title(base) in wanted:
                matches.append(detail)
        if len(matches) != 1:
            return []
        return self._streams_from_detail(kind, matches[0], season, episode)

    def _streams_from_detail(self, kind, detail, season=None, episode=None):
        movie_id = str(detail.get('id') or '')
        if not valid_id(movie_id):
            return []
        if kind == 'series':
            seasons = detail.get('seasons') if isinstance(detail.get('seasons'), list) else []
            if seasons:
                selected = next((s for s in seasons if isinstance(s, dict) and str(s.get('number')) == str(season)), None)
                if not selected or not valid_id(selected.get('movieId')):
                    return []
                season_id = str(selected['movieId'])
                if season_id != movie_id:
                    detail = self.client.detail(season_id)
                    if not isinstance(detail, dict) or _blocked(detail):
                        return []
                    movie_id = season_id
            elif str(season) != '1':
                return []
        episodes = detail.get('episodes') if isinstance(detail.get('episodes'), list) else []
        if kind == 'series':
            ep = next((e for e in episodes if isinstance(e, dict) and str(e.get('number')) == str(episode)), None)
        else:
            ep = episodes[0] if len(episodes) == 1 and isinstance(episodes[0], dict) else None
        if not ep or _blocked(ep) or not valid_id(ep.get('id')):
            return []
        tracks = ep.get('tracks') if isinstance(ep.get('tracks'), list) else []
        tracks = [t for t in tracks if isinstance(t, dict) and valid_id(t.get('languageId')) and not _blocked(t)]
        lang = next((t for t in tracks if 'portugu' in str(t.get('languageName', '')).lower()),
                    next((t for t in tracks if t.get('isDefault')), tracks[0] if tracks else None))
        language = str(lang['languageId']) if lang else '1024'
        videos = ep.get('videos') if isinstance(ep.get('videos'), list) else []
        videos = [v for v in videos if isinstance(v, dict) and valid_id(v.get('resolution')) and not _blocked(v)]
        resolutions = list(dict.fromkeys(str(v['resolution']) for v in videos))[:3] or (['2'] if not ep.get('videos') else [])
        output, seen = [], set()
        for resolution in resolutions:
            play = self.client.play(movie_id, str(ep['id']), resolution, language)
            if not isinstance(play, dict) or _blocked(play):
                continue
            url = play.get('videoUrl')
            if not public_url(url) or url in seen:
                continue
            origin = self.client.origin
            if origin not in HOSTS:
                continue
            seen.add(url)
            quality = next((str(v.get('resolutionDescription') or '') for v in videos if str(v['resolution']) == resolution), '')
            quality = quality[:50] or 'Qualidade não informada'
            headers = {'User-Agent': 'Mozilla/5.0', 'Referer': origin + '/', 'Origin': origin}
            output.append({'url': url, 'title': quality, 'behaviorHints': {
                'notWebReady': True, 'proxyHeaders': {'request': headers}}})
        return output
