"""Adaptador CarnavalFlicks para metadados e streams do protocolo Stremio."""
from concurrent.futures import ThreadPoolExecutor, as_completed
import re
import threading
import time
from urllib.parse import urlsplit

from .client import (
    CarnavalClient, CarnavalError, DEFAULT_LANGUAGE_ID, PLAYBACK_FALLBACK_RESOLUTION,
    PLAYBACK_RESOLUTION, PLAYBACK_RESOLUTIONS,
)
from .matching import (
    metadata_titles, rank_candidates, source_id, source_kind, source_year,
    title_similarity, year_from_value,
)


_MAX_META_SEASONS = 20
_MAX_MATCH_QUERIES = 4
_MAX_DETAILS_PER_QUERY = 2
_MATCH_CACHE_TTL = 15 * 60
_MATCH_CACHE_SIZE = 128


def _truthy(value):
    if value is True:
        return True
    if isinstance(value, (int, float)):
        return value != 0
    return isinstance(value, str) and value.strip().casefold() in {
        "1", "true", "yes", "sim", "vip", "premium",
    }


def _positive_int(value, default=0):
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return number if number > 0 else default


def _episode_number(episode, index):
    for field in ("number", "episodeNumber", "episode_number"):
        number = _positive_int(episode.get(field))
        if number:
            return number
    title = str(episode.get("title") or "")
    match = re.search(r"(?:episode|epis[oó]dio)\s*(\d+)", title, re.IGNORECASE)
    return int(match.group(1)) if match else index + 1


def _season_number(season, index):
    for field in ("number", "seasonNumber", "season_number"):
        number = _positive_int(season.get(field))
        if number:
            return number
    text = " ".join(str(season.get(field) or "") for field in ("title", "name", "description"))
    match = re.search(r"(?:season|temporada|saison)\s*(\d+)", text, re.IGNORECASE)
    return int(match.group(1)) if match else index + 1


def _resolution_entry(rows, resolution=PLAYBACK_RESOLUTION):
    if not isinstance(rows, list):
        return None
    try:
        wanted_resolution = int(resolution)
    except (TypeError, ValueError):
        return None
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            candidate_resolution = int(row.get("resolution"))
        except (TypeError, ValueError):
            continue
        if candidate_resolution == wanted_resolution:
            return row
    return None


def _premium_video(row):
    if not isinstance(row, dict):
        return True
    return any(_truthy(row.get(field)) for field in (
        "premiumProPermission", "vipFlag", "vipflag", "isVip", "isVIP",
        "isLogin", "islogin", "loginRequired", "requiresLogin",
    ))


def _permission_denied(row):
    if not isinstance(row, dict):
        return False
    return any(_truthy(row.get(field)) for field in (
        "permissionDenied", "isPreview", "inBlacklist", "vipDomain", "versionTooLow",
    ))


def _valid_http_url(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 8192:
        return False
    try:
        parts = urlsplit(value.strip())
    except ValueError:
        return False
    return (parts.scheme.lower() in ("http", "https") and bool(parts.hostname)
            and not parts.username and not parts.password)


def _not_expired(value):
    if value in (None, ""):
        return True
    try:
        expiration = float(value)
    except (TypeError, ValueError, OverflowError):
        return True
    if expiration > 10_000_000_000:
        expiration /= 1000
    return expiration > time.time()


class CarnavalFlicksSource:
    prefix = "atena"
    legacy_prefixes = ("carnavalflicks",)
    display_name = "🦉Atena🦉"

    def __init__(self):
        self._client = None
        self._client_lock = threading.Lock()
        self._match_lock = threading.Lock()
        self._matches = {}

    def _get_client(self):
        if self._client is None:
            with self._client_lock:
                if self._client is None:
                    self._client = CarnavalClient(timeout=5)
        return self._client

    def warmup(self):
        """Prepara somente a chave pública temporária da API, sem login."""
        self._get_client().warmup()

    def probe(self):
        """Checagem barata de disponibilidade: securityKey + busca neutra."""
        client = self._get_client()
        client.warmup()
        rows = client.search_items("naruto", count=1)
        return {'ok': bool(rows), 'detail': f'{len(rows)} resultado(s) na busca neutra'}

    def search(self, kind, query):
        """Busca de catálogo opcional; a publicação do catálogo continua desligada."""
        if kind not in ("movie", "series") or not isinstance(query, str) or not query.strip():
            return []
        client = self._get_client()
        result = []
        seen = set()
        for row in client.search_items(query.strip()[:100], count=12):
            identifier = source_id(row)
            if not identifier or identifier in seen:
                continue
            seen.add(identifier)
            row_kind = source_kind(row)
            if row_kind and row_kind != kind:
                continue
            detail = client.detail_info(identifier)
            if not detail or source_kind(detail) != kind:
                continue
            result.append(self._meta(kind, identifier, detail, client, include_videos=False))
            if len(result) >= 8:
                break
        return result

    def meta(self, kind, resid):
        if kind not in ("movie", "series") or not self._valid_id(resid):
            return None
        client = self._get_client()
        detail = client.detail_info(str(resid))
        if not detail or source_kind(detail) != kind:
            return None
        return self._meta(kind, str(resid), detail, client)

    def streams(self, kind, resid, season=None, episode=None):
        if kind not in ("movie", "series") or not self._valid_id(resid):
            return []
        client = self._get_client()
        detail = client.detail_info(str(resid))
        if not detail or source_kind(detail) != kind:
            return []
        return self._streams_from_detail(client, kind, str(resid), detail, season, episode)

    def streams_for_imdb(self, kind, metadata, season=None, episode=None):
        """Resolve IMDb por títulos conhecidos; publishTime nunca é filtro rígido."""
        if kind not in ("movie", "series"):
            return []
        titles = metadata_titles(metadata)
        if not titles:
            return []
        target_year = year_from_value(
            metadata.get("releaseInfo") or metadata.get("year") or metadata.get("releaseYear"))
        client = self._get_client()
        match_key = self._match_key(kind, titles, target_year)
        match = self._cached_match(match_key)
        if match:
            identifier, detail = match, client.detail_info(match)
            if self._confirmed_detail(detail, kind, titles, target_year):
                return self._streams_from_detail(
                    client, kind, identifier, detail, season, episode)
            self._forget_match(match_key)

        match = self._find_match(client, kind, titles, target_year)
        if not match:
            return []
        identifier, detail = match
        self._remember_match(match_key, identifier)
        return self._streams_from_detail(client, kind, identifier, detail, season, episode)

    def _find_match(self, client, kind, titles, target_year):
        seen = set()
        best = None
        deadline = time.monotonic() + 20
        for query in titles[:_MAX_MATCH_QUERIES]:
            if time.monotonic() >= deadline:
                break
            try:
                rows = client.search_items(query, count=20)
            except Exception:
                continue
            candidates = rank_candidates(rows, titles, target_year, kind)
            for candidate in candidates[:_MAX_DETAILS_PER_QUERY]:
                if time.monotonic() >= deadline:
                    break
                row = candidate["row"]
                identifier = source_id(row)
                if not identifier or identifier in seen:
                    continue
                seen.add(identifier)
                try:
                    detail = client.detail_info(identifier)
                except Exception:
                    continue
                if not self._confirmed_detail(detail, kind, titles, target_year, row):
                    continue
                title = detail.get("title") or row.get("title") or ""
                similarity = title_similarity(title, titles)
                detail_year = source_year(detail)
                year_diff = abs(detail_year - target_year) if detail_year and target_year else None
                year_bonus = (2 if year_diff == 0 else 1.2 if year_diff == 1
                              else 0.5 if year_diff is not None and year_diff <= 3 else 0)
                score = similarity * 4 + year_bonus
                if best is None or score > best[2]:
                    best = (identifier, detail, score, similarity)
                # Um casamento forte confirmado no detalhe dispensa outras buscas.
                if similarity >= 0.88:
                    return identifier, detail
        return (best[0], best[1]) if best else None

    @staticmethod
    def _confirmed_detail(detail, kind, titles, target_year, row=None):
        if not isinstance(detail, dict):
            return False
        actual_kind = source_kind(detail) or source_kind(row or {})
        if actual_kind != kind:
            return False
        title = detail.get("title") or (row or {}).get("title") or ""
        similarity = title_similarity(title, titles)
        if similarity < 0.75:
            return False
        actual_year = source_year(detail) or source_year(row or {})
        if (similarity < 0.8 and actual_year and target_year
                and abs(actual_year - target_year) > 6):
            return False
        return True

    @staticmethod
    def _valid_id(identifier):
        return bool(re.fullmatch(r"\d{1,25}", str(identifier or "")))

    @staticmethod
    def _match_key(kind, titles, year):
        from .matching import norm_title
        normalized = tuple(sorted({norm_title(title) for title in titles if norm_title(title)}))
        return kind, int(year or 0), normalized

    def _cached_match(self, key):
        now = time.monotonic()
        with self._match_lock:
            cached = self._matches.get(key)
            if not cached:
                return None
            if cached[1] <= now:
                self._matches.pop(key, None)
                return None
            return cached[0]

    def _remember_match(self, key, identifier):
        with self._match_lock:
            if len(self._matches) >= _MATCH_CACHE_SIZE:
                self._matches.pop(next(iter(self._matches)))
            self._matches[key] = (identifier, time.monotonic() + _MATCH_CACHE_TTL)

    def _forget_match(self, key):
        with self._match_lock:
            self._matches.pop(key, None)

    def _meta(self, kind, resid, detail, client, include_videos=True):
        meta = {"id": f"{self.prefix}:{resid}", "type": kind,
                "name": str(detail.get("title") or "CarnavalFlicks")}
        for source_field, target_field in (
                ("coverVerticalImage", "poster"), ("coverHorizontalImage", "background"),
                ("briefIntroduction", "description")):
            value = detail.get(source_field)
            if isinstance(value, str) and value:
                meta[target_field] = value
        year = year_from_value(detail.get("year") or detail.get("releaseYear"))
        if year:
            meta["releaseInfo"] = str(year)
        if kind == "series" and include_videos:
            meta["videos"] = self._episode_videos(client, resid, detail)
        return meta

    def _season_entries(self, resid, detail):
        seasons = detail.get("seasons")
        entries = []
        if isinstance(seasons, list) and seasons:
            seen = set()
            for index, season in enumerate(seasons):
                if not isinstance(season, dict):
                    continue
                number = _season_number(season, index)
                identifier = source_id(season) or (resid if number == _positive_int(
                    detail.get("seasonNumber") or detail.get("season_number")) else "")
                if number and identifier and number not in seen:
                    entries.append((number, identifier))
                    seen.add(number)
            return entries[:_MAX_META_SEASONS]
        current = _positive_int(detail.get("seasonNumber") or detail.get("season_number"), 1)
        return [(current, resid)]

    def _episode_videos(self, client, resid, detail):
        entries = self._season_entries(resid, detail)
        if not entries:
            return []
        details = {}
        pending = {}
        with ThreadPoolExecutor(max_workers=min(4, len(entries))) as pool:
            for season_number, season_id in entries:
                if season_id == resid:
                    details[season_number] = detail
                else:
                    pending[pool.submit(client.detail_info, season_id)] = season_number
            for future in as_completed(pending):
                season_number = pending[future]
                try:
                    season_detail = future.result()
                except Exception:
                    continue
                if isinstance(season_detail, dict) and source_kind(season_detail) in (None, "series"):
                    details[season_number] = season_detail

        videos, seen = [], set()
        for season_number, _season_id in entries:
            season_detail = details.get(season_number)
            episodes = season_detail.get("episodes") if isinstance(season_detail, dict) else None
            if not isinstance(episodes, list):
                continue
            for index, item in enumerate(episodes):
                if not isinstance(item, dict) or not source_id(item):
                    continue
                number = _episode_number(item, index)
                if (season_number, number) in seen:
                    continue
                seen.add((season_number, number))
                videos.append({
                    "id": f"{self.prefix}:{resid}:{season_number}:{number}",
                    "title": str(item.get("title") or f"Episódio {number}"),
                    "season": season_number,
                    "episode": number,
                })
        return videos

    def _streams_from_detail(self, client, kind, resid, detail, season, episode):
        if kind == "movie":
            episode_rows = detail.get("episodes")
            if not isinstance(episode_rows, list) or not episode_rows:
                return []
            episode_detail = episode_rows[0]
            playback_detail = detail
            playback_movie_id = resid
        else:
            try:
                requested_season = int(season)
                requested_episode = int(episode)
            except (TypeError, ValueError):
                return []
            selected = self._select_season(client, resid, detail, requested_season)
            if not selected:
                return []
            playback_movie_id, _unused_episode, playback_detail = selected
            episode_detail = self._select_episode(playback_detail, requested_episode)
            if not episode_detail:
                return []

        episode_id = source_id(episode_detail)
        if not episode_id:
            return []
        language_id, language_label = self._language_for_episode(episode_detail)
        episode_videos = episode_detail.get("videos")
        streams = []
        fallback_labels = {
            PLAYBACK_RESOLUTION: "FHD 1080P",
            PLAYBACK_FALLBACK_RESOLUTION: "HD 720P",
        }
        for resolution in PLAYBACK_RESOLUTIONS:
            episode_resolution = _resolution_entry(episode_videos, resolution)
            if episode_resolution is None or _permission_denied(episode_resolution):
                continue
            # A premium flag describes the tier; the playback response decides
            # whether this session actually receives a usable URL for 1080p.
            if (resolution == PLAYBACK_FALLBACK_RESOLUTION
                    and _premium_video(episode_resolution)):
                continue
            try:
                playback = client.playback_info(
                    playback_movie_id, episode_id, language_id=language_id,
                    resolution=resolution)
            except CarnavalError:
                # O 1080p pode ser negado pelo plano; continue tentando o 720p gratuito.
                continue
            if not isinstance(playback, dict):
                continue
            try:
                code = int(playback.get("code"))
            except (TypeError, ValueError):
                continue
            data = playback.get("data")
            if code != 200 or not isinstance(data, dict):
                continue
            if any(_truthy(data.get(field)) for field in (
                    "permissionDenied", "inBlacklist", "isPreview", "vipDomain", "versionTooLow")):
                continue
            if not _not_expired(data.get("expireTime")):
                continue
            playback_resolution = _resolution_entry(data.get("videos"), resolution)
            if playback_resolution is None or _permission_denied(playback_resolution):
                continue
            if (resolution == PLAYBACK_FALLBACK_RESOLUTION
                    and _premium_video(playback_resolution)):
                continue
            url = data.get("videoUrl") or data.get("url")
            if not _valid_http_url(url):
                continue

            quality = str(
                playback_resolution.get("resolutionDescription") or fallback_labels[resolution]
            ).strip()
            audio_label = str(
                episode_detail.get("audioLabel") or playback_detail.get("audioLabel") or ""
            ).strip().casefold()
            if audio_label in ("dub", "dubbed", "dublado", "dublada", "dublagem"):
                stream_language = "Dublado"
            else:
                stream_language = language_label
            title = f"{quality} · {stream_language}" if stream_language else quality
            streams.append({"name": "CarnavalFlicks", "title": title, "url": url.strip()})

        unique = {}
        for stream in streams:
            unique.setdefault((stream["url"], stream["title"]), stream)
        return list(unique.values())

    def _select_season(self, client, resid, detail, requested_season):
        seasons = detail.get("seasons")
        if isinstance(seasons, list) and seasons:
            match = next((
                (index, item) for index, item in enumerate(seasons)
                if isinstance(item, dict) and _season_number(item, index) == requested_season
            ), None)
            if not match:
                return None
            index, season = match
            season_id = source_id(season)
            if not season_id and requested_season == _positive_int(
                    detail.get("seasonNumber") or detail.get("season_number")):
                season_id = resid
            if not season_id:
                return None
            season_detail = detail if season_id == resid else client.detail_info(season_id)
        else:
            current = _positive_int(detail.get("seasonNumber") or detail.get("season_number"), 1)
            if current != requested_season:
                return None
            season_id, season_detail = resid, detail
        if not isinstance(season_detail, dict) or source_kind(season_detail) not in (None, "series"):
            return None
        return season_id, None, season_detail

    @staticmethod
    def _select_episode(detail, requested_episode):
        episodes = detail.get("episodes") if isinstance(detail, dict) else None
        if not isinstance(episodes, list) or not episodes:
            return None
        for index, item in enumerate(episodes):
            if isinstance(item, dict) and _episode_number(item, index) == requested_episode:
                return item
        # Algumas temporadas deslocam a numeração; a posição é o último recurso.
        if 1 <= requested_episode <= len(episodes):
            item = episodes[requested_episode - 1]
            return item if isinstance(item, dict) else None
        return None

    @staticmethod
    def _language_for_episode(episode):
        tracks = episode.get("tracks")
        if not isinstance(tracks, list):
            tracks = []
        portuguese = []
        defaults = []
        for track in tracks:
            if not isinstance(track, dict):
                continue
            language = str(track.get("languageName") or track.get("title") or "").strip()
            abbreviation = str(track.get("abbreviate") or "").strip().casefold().replace("_", "-")
            if (language.casefold() in ("português", "portugues", "portuguese", "brazilian portuguese")
                    or abbreviation in ("pt", "pt-br")):
                portuguese.append(track)
            if _truthy(track.get("isDefault")):
                defaults.append(track)
        selected = (portuguese or defaults or tracks)
        if selected:
            track = selected[0]
            language_id = str(track.get("languageId") or DEFAULT_LANGUAGE_ID)
            language_label = str(track.get("languageName") or track.get("title") or "").strip()
            if re.fullmatch(r"\d{1,8}", language_id):
                return language_id, language_label or "Português"
        return DEFAULT_LANGUAGE_ID, "Português"
