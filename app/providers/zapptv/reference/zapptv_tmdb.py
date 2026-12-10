#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Suporte a TMDB ID para o cliente ZappTV (mapeamento resid <-> tmdb_id).

O servidor da ZappTV nao devolve o id do TMDB em nenhuma rota: o `ResInfo` do
`video/detail` vai ate o campo 26 e nenhum deles carrega o id. O que ele entrega
e o **caminho de imagem do TMDB** dentro das URLs de poster/backdrop:

    http://image.aiphotoalbum1.com/t/p/w600_and_h900_bestv2/zLIzaWuuVOozjLlGJML6YcfBWRc.jpg
    -> poster_path do TMDB = /zLIzaWuuVOozjLlGJML6YcfBWRc.jpg

Como esse caminho e unico por imagem, ele funciona como ancora forte para casar
um resid da ZappTV com um id do TMDB. Este modulo implementa:

  * TmdbClient   - leitura da API v3 do TMDB (api_key v3 ou Bearer v4);
  * TmdbMap      - mapa persistente resid <-> (kind, tmdb_id) em tmdb_map.json;
  * TmdbResolver - casamento nos dois sentidos (titulo, ano, tipo e imagem);
  * utilitarios  - caminho TMDB de uma URL, normalizacao de titulos, temporada.

Sem dependencias alem da biblioteca padrao.
"""
import difflib
import json
import os
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

TMDB_BASE = "https://api.themoviedb.org/3"
TMDB_IMAGE_BASE = "https://image.tmdb.org/t/p"
TMDB_IMAGE_HOSTS = ("aiphotoalbum1.com", "aiphotoalbum.com", "image.tmdb.org")
DEFAULT_THRESHOLD = 0.60
MAP_VERSION = 1

_IMAGE_RE = re.compile(r"/t/p/(?:[^/]+/)?([^/?#]+\.(?:jpe?g|png|webp))", re.IGNORECASE)
_SEASON_PATTERNS = (
    re.compile(r"\b(?:temporada|temporadas|season)\s*(\d{1,3})\b", re.IGNORECASE),
    re.compile(r"\bT(\d{1,2})\b"),
)


class TmdbError(RuntimeError):
    """Falha de configuracao, rede ou resposta invalida do TMDB."""


# ------------------------------------------------------------------ utilitarios
def default_map_path(directory=None):
    base = directory or os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base, "tmdb_map.json")


def normalize_kind(kind):
    """Normaliza `movie`/`tv` (aceita series, serie, show)."""
    value = (kind or "movie").strip().lower()
    if value in ("tv", "series", "serie", "série", "show", "season"):
        return "tv"
    return "movie"


def tmdb_image_path(*urls):
    """Extrai o `poster_path` do TMDB contido em uma URL de imagem da ZappTV.

    >>> tmdb_image_path("http://image.aiphotoalbum1.com/t/p/w600_and_h900_bestv2/abc.jpg")
    "/abc.jpg"
    """
    for url in urls:
        if not url or not isinstance(url, str):
            continue
        host = urllib.parse.urlsplit(url).netloc.lower()
        if host and not any(hint in host for hint in TMDB_IMAGE_HOSTS):
            continue
        match = _IMAGE_RE.search(url)
        if match:
            return "/" + match.group(1)
    return ""


def tmdb_image_url(path, size="w600"):
    return ("%s/%s%s" % (TMDB_IMAGE_BASE, size, path)) if path else ""


def deaccent(text):
    if not text:
        return ""
    normalized = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in normalized if not unicodedata.combining(ch))


def norm_title(text):
    text = deaccent(text or "").lower().replace("&", " e ")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return text.strip()


def split_season(title):
    """Separa o titulo da temporada: ("Percy Jackson", 2) para "Percy Jackson Temporada 2"."""
    title = (title or "").strip()
    for pattern in _SEASON_PATTERNS:
        match = pattern.search(title)
        if match:
            base = re.sub(r"[\s\-:,|]+$", "", title[:match.start()]).strip()
            return (base or title, int(match.group(1)))
    return (title, None)


def year_of(date_text):
    match = re.match(r"(\d{4})", str(date_text or ""))
    return int(match.group(1)) if match else 0


def title_score(meta_titles, title):
    """Similaridade 0..0.55 entre os titulos do TMDB e o titulo da ZappTV."""
    base, _ = split_season(title)
    wanted = norm_title(base)
    if not wanted:
        return 0.0
    best = 0.0
    for candidate in meta_titles or []:
        other = norm_title(candidate)
        if not other:
            continue
        if other == wanted:
            return 0.55
        if wanted.startswith(other + " ") or other.startswith(wanted + " "):
            best = max(best, 0.40)
        else:
            ratio = difflib.SequenceMatcher(None, wanted, other).ratio()
            best = max(best, 0.55 * ratio)
    return round(best, 4)


def _int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _float(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


# ------------------------------------------------------------------ cliente TMDB
class TmdbClient:
    """Cliente minimo da API v3 do TMDB (somente leitura)."""

    def __init__(self, api_key=None, bearer=None, language="pt-BR", timeout=20):
        self.api_key = (api_key or os.environ.get("TMDB_API_KEY") or "").strip()
        self.bearer = (bearer or os.environ.get("TMDB_BEARER") or "").strip()
        if not self.api_key and not self.bearer:
            raise TmdbError(
                "chave do TMDB ausente: use --tmdb-key, a variavel TMDB_API_KEY "
                "ou TMDB_BEARER (token v4)")
        self.language = language or "pt-BR"
        self.timeout = timeout
        self._cache = {}

    # ---------------------------------------------------------- HTTP
    def _request(self, path, params=None):
        params = dict(params or {})
        params.setdefault("language", self.language)
        headers = {"Accept": "application/json", "User-Agent": "zapptv-api/1.1"}
        if self.api_key:
            params["api_key"] = self.api_key
        else:
            headers["Authorization"] = "Bearer " + self.bearer
        url = TMDB_BASE + path + "?" + urllib.parse.urlencode(params)
        request = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            message = body[:200]
            try:
                message = json.loads(body).get("status_message", message)
            except ValueError:
                pass
            raise TmdbError("TMDB HTTP %s: %s" % (exc.code, message))
        except urllib.error.URLError as exc:
            raise TmdbError("TMDB inacessivel: %s" % (exc.reason,))
        except ValueError:
            raise TmdbError("TMDB retornou JSON invalido")

    def _cached(self, path, params=None):
        params = dict(params or {})
        key = path + "?" + urllib.parse.urlencode(sorted(dict(params, language=self.language).items()))
        if key not in self._cache:
            self._cache[key] = self._request(path, params)
        return self._cache[key]

    # ---------------------------------------------------------- consultas
    def get(self, kind, tmdb_id):
        kind = normalize_kind(kind)
        return _item(self._cached("/%s/%d" % (kind, _int(tmdb_id))), kind)

    def search(self, kind, query, year=None, page=1):
        kind = normalize_kind(kind)
        params = {"query": query, "page": page, "include_adult": "false"}
        if year:
            params["year" if kind == "movie" else "first_air_date_year"] = int(year)
        payload = self._cached("/search/%s" % kind, params)
        return [_item(raw, kind) for raw in payload.get("results") or []]

    def multi(self, query, page=1):
        params = {"query": query, "page": page, "include_adult": "false"}
        payload = self._cached("/search/multi", params)
        items = []
        for raw in payload.get("results") or []:
            kind = (raw.get("media_type") or "").lower()
            if kind in ("movie", "tv"):
                items.append(_item(raw, kind))
        return items

    def season(self, tv_id, number):
        payload = self._cached("/tv/%d/season/%d" % (_int(tv_id), _int(number)), {})
        return {
            "season": _int(number),
            "name": payload.get("name") or "",
            "year": year_of(payload.get("air_date")),
            "poster_path": payload.get("poster_path") or "",
            "episodes": len(payload.get("episodes") or []),
        }


def _item(raw, kind):
    """Normaliza um objeto de resposta do TMDB (detalhe ou resultado de busca)."""
    kind = normalize_kind(kind)
    if kind == "tv":
        title = raw.get("name") or raw.get("title") or ""
        original = raw.get("original_name") or raw.get("original_title") or ""
        date = raw.get("first_air_date") or raw.get("release_date") or ""
    else:
        title = raw.get("title") or raw.get("name") or ""
        original = raw.get("original_title") or raw.get("original_name") or ""
        date = raw.get("release_date") or raw.get("first_air_date") or ""
    return {
        "kind": kind,
        "id": _int(raw.get("id")),
        "title": title,
        "original_title": original,
        "year": year_of(date),
        "poster_path": raw.get("poster_path") or "",
        "backdrop_path": raw.get("backdrop_path") or "",
        "overview": raw.get("overview") or "",
        "score": _float(raw.get("vote_average")),
        "seasons": _int(raw.get("number_of_seasons")),
        "episodes": _int(raw.get("number_of_episodes")),
    }


# ------------------------------------------------------------------ mapa local
class TmdbMap:
    """Mapa persistente resid <-> (kind, tmdb_id) gravado em JSON."""

    VERSION = MAP_VERSION

    def __init__(self, path=None):
        self.path = path or default_map_path()
        self.entries = {}
        self.load()

    # ---------------------------------------------------------- persistencia
    def load(self):
        self.entries = {}
        if not self.path or not os.path.exists(self.path):
            return self
        try:
            with open(self.path, encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, ValueError):
            return self
        entries = payload.get("entries") if isinstance(payload, dict) else payload
        if not isinstance(entries, dict):
            return self
        for resid, entry in entries.items():
            normalized = self._normalize_entry(entry)
            if normalized:
                self.entries[str(resid)] = normalized
        return self

    def save(self):
        if not self.path:
            return
        folder = os.path.dirname(os.path.abspath(self.path))
        if folder and not os.path.isdir(folder):
            os.makedirs(folder, exist_ok=True)
        payload = {"version": self.VERSION, "updated": int(time.time()), "entries": self.entries}
        temporary = self.path + ".tmp"
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=1, sort_keys=True)
        os.replace(temporary, self.path)

    @staticmethod
    def _normalize_entry(entry):
        if isinstance(entry, int):
            return {"tmdb_id": entry, "kind": "movie", "title": "", "year": 0,
                    "season": None, "confidence": 0.5, "source": "legacy",
                    "poster_path": "", "updated": 0.0}
        if not isinstance(entry, dict):
            return None
        tmdb_id = _int(entry.get("tmdb_id") or entry.get("tmdb") or entry.get("id"), -1)
        if tmdb_id < 0:
            return None
        season = entry.get("season")
        season = _int(season) if season not in (None, "", 0) else None
        return {
            "tmdb_id": tmdb_id,
            "kind": normalize_kind(entry.get("kind")),
            "title": entry.get("title") or "",
            "year": _int(entry.get("year")),
            "season": season,
            "confidence": round(_float(entry.get("confidence")), 3),
            "source": entry.get("source") or "unknown",
            "poster_path": entry.get("poster_path") or "",
            "updated": _float(entry.get("updated")),
        }

    # ---------------------------------------------------------- acesso
    def get_by_resid(self, resid):
        entry = self.entries.get(str(resid))
        if not entry:
            return None
        item = dict(entry)
        item["resid"] = str(resid)
        return item

    def find_by_tmdb(self, kind, tmdb_id):
        kind = normalize_kind(kind)
        tmdb_id = _int(tmdb_id)
        found = []
        for resid, entry in self.entries.items():
            if entry["tmdb_id"] == tmdb_id and entry["kind"] == kind:
                item = dict(entry)
                item["resid"] = resid
                found.append(item)
        found.sort(key=lambda item: (-item["confidence"], item["season"] or 0))
        return found

    def set(self, resid, tmdb_id, kind="movie", title="", year=0, season=None,
            confidence=0.0, source="manual", poster_path=""):
        entry = {
            "tmdb_id": _int(tmdb_id),
            "kind": normalize_kind(kind),
            "title": title or "",
            "year": _int(year),
            "season": _int(season) if season not in (None, "", 0) else None,
            "confidence": round(_float(confidence), 3),
            "source": source or "manual",
            "poster_path": poster_path or "",
            "updated": round(time.time(), 3),
        }
        self.entries[str(resid)] = entry
        return dict(entry, resid=str(resid))

    def remove(self, resid):
        return self.entries.pop(str(resid), None) is not None

    def merge(self, data, overwrite=False):
        """Importa entradas de um dict (ou de um caminho de arquivo JSON)."""
        if isinstance(data, str):
            with open(data, encoding="utf-8") as handle:
                data = json.load(handle)
        if isinstance(data, dict) and "entries" in data:
            data = data["entries"]
        if not isinstance(data, dict):
            return 0
        added = 0
        for resid, entry in data.items():
            normalized = self._normalize_entry(entry)
            if not normalized:
                continue
            if str(resid) in self.entries and not overwrite:
                continue
            self.entries[str(resid)] = normalized
            added += 1
        return added

    def stats(self):
        entries = list(self.entries.values())
        return {
            "total": len(entries),
            "movies": sum(1 for e in entries if e["kind"] == "movie"),
            "series": sum(1 for e in entries if e["kind"] == "tv"),
            "manual": sum(1 for e in entries if e["source"] == "manual"),
            "automatic": sum(1 for e in entries if str(e["source"]).startswith("auto")),
            "with_season": sum(1 for e in entries if e["season"]),
        }

    def export_to(self, path=None):
        payload = {"version": self.VERSION, "updated": int(time.time()),
                   "stats": self.stats(), "entries": self.entries}
        if path:
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=1, sort_keys=True)
            return path
        return payload


# ------------------------------------------------------------------ resolvedor
class TmdbResolver:
    """Casa resid <-> tmdb_id usando titulo, ano, tipo e o caminho de imagem do TMDB."""

    def __init__(self, client, tmdb=None, mapping=None, threshold=DEFAULT_THRESHOLD,
                 language="pt-BR"):
        self.client = client
        self.tmdb = tmdb
        self.map = mapping if mapping is not None else TmdbMap()
        self.threshold = threshold if threshold is not None else DEFAULT_THRESHOLD
        self.language = language or "pt-BR"
        self._details = {}
        self._searches = {}
        self._metas = {}
        self._seasons = {}

    # ---------------------------------------------------------- cache
    def detail(self, resid, force=False):
        resid = str(resid)
        if force or resid not in self._details:
            self._details[resid] = self.client.detail_info(resid)
        return self._details[resid]

    def search(self, query, category="all"):
        key = (query, category)
        if key not in self._searches:
            self._searches[key] = self.client.search_items(query, category=category, count=20)
        return self._searches[key]

    def meta(self, kind, tmdb_id):
        key = (normalize_kind(kind), _int(tmdb_id))
        if key not in self._metas:
            self._metas[key] = self.tmdb.get(key[0], key[1])
        return self._metas[key]

    def season(self, tv_id, number):
        if self.tmdb is None or not number:
            return None
        key = (_int(tv_id), _int(number))
        if key not in self._seasons:
            try:
                self._seasons[key] = self.tmdb.season(key[0], key[1])
            except TmdbError:
                self._seasons[key] = None
        return self._seasons[key]

    # ---------------------------------------------------------- pontuacao
    def score(self, meta, detail, season=None, season_info=None):
        """Confianca 0..1 do casamento entre um item do TMDB e um item da ZappTV."""
        reasons = {}
        total = 0.0
        kind = normalize_kind(meta.get("kind"))

        similarity = title_score([meta.get("title"), meta.get("original_title")],
                                 detail.get("title"))
        total += similarity
        reasons["titulo"] = round(similarity, 3)

        if (kind == "tv") == bool(detail.get("is_series")):
            total += 0.15
            reasons["tipo"] = 0.15
        else:
            total -= 0.15
            reasons["tipo"] = -0.15

        zapp_year = _int(detail.get("year"))
        media_year = _int((season_info or {}).get("year")) or _int(meta.get("year"))
        if zapp_year and media_year:
            difference = abs(zapp_year - media_year)
            if kind == "tv":
                delta = 0.10 if difference == 0 else (0.05 if difference <= 1 else 0.0)
            else:
                if difference == 0:
                    delta = 0.20
                elif difference <= 1:
                    delta = 0.10
                elif difference > 3:
                    delta = -0.25
                else:
                    delta = -0.05
            total += delta
            reasons["ano"] = delta

        images = {path for path in (tmdb_image_path(detail.get("posterurl")),
                                    tmdb_image_path(detail.get("bgposterurl"))) if path}
        poster = 0.0
        if kind == "tv" and season_info and season_info.get("poster_path"):
            if season_info["poster_path"] in images:
                poster = 0.40
            elif meta.get("poster_path") in images:
                poster = 0.20
        elif (meta.get("poster_path") and meta.get("poster_path") in images) or (
                meta.get("backdrop_path") and meta.get("backdrop_path") in images):
            poster = 0.50
        if poster:
            total += poster
            reasons["imagem"] = poster

        detail_season = detail.get("season")
        if kind == "tv" and season:
            delta = 0.10 if detail_season and _int(detail_season) == _int(season) else -0.15
            total += delta
            reasons["temporada"] = delta

        return max(0.0, min(total, 1.0)), reasons

    # ---------------------------------------------------------- tmdb -> resid
    def resolve_tmdb_id(self, tmdb_id, kind="movie", season=None, force=False,
                        save=True, limit=10):
        """Resolve um id do TMDB para um ou mais resids da ZappTV (series tem varias temporadas)."""
        kind = normalize_kind(kind)
        tmdb_id = _int(tmdb_id)
        mapped = self.map.find_by_tmdb(kind, tmdb_id)
        if mapped and not force:
            matches = [self._entry_match(entry) for entry in mapped]
            if season:
                by_season = [m for m in matches if m.get("season") == _int(season)]
                if by_season:
                    matches = by_season
            return {"source": "map", "tmdb_id": tmdb_id, "kind": kind, "meta": None,
                    "matches": matches, "best": matches[0], "saved": False}
        if self.tmdb is None:
            raise TmdbError(
                "sem mapeamento local para tmdb:%s:%s e sem chave do TMDB para buscar "
                "(use --tmdb-key ou `tmdb link`)" % (kind, tmdb_id))
        meta = self.meta(kind, tmdb_id)
        season_info = self.season(tmdb_id, season) if (kind == "tv" and season) else None
        scored = []
        for detail in self._candidates(meta, kind, limit):
            score, reasons = self.score(meta, detail, season=season, season_info=season_info)
            scored.append((score, detail, reasons))
        scored.sort(key=lambda row: (-row[0], row[1].get("season") or 0))
        accepted = [row for row in scored if row[0] >= self.threshold]
        if season and kind == "tv":
            same_season = [row for row in accepted if _int(row[1].get("season")) == _int(season)]
            if same_season:
                accepted = same_season
        matches = [self._match_dict(meta, detail, score, reasons)
                   for score, detail, reasons in accepted]
        if save and matches:
            for match in matches:
                self._persist(meta, match, self._source_of(match))
            self.map.save()
        return {"source": "tmdb", "tmdb_id": tmdb_id, "kind": kind, "meta": meta,
                "matches": matches, "best": matches[0] if matches else None,
                "saved": bool(save and matches)}

    # ---------------------------------------------------------- resid -> tmdb
    def resolve_resid(self, resid, force=False, save=True):
        """Resolve um resid da ZappTV para o id do TMDB (busca por titulo/ano/imagem)."""
        resid = str(resid)
        entry = self.map.get_by_resid(resid)
        if entry and not force:
            match = self._entry_match(entry)
            return {"source": "map", "resid": resid, "detail": None,
                    "matches": [match], "best": match, "saved": False}
        if self.tmdb is None:
            raise TmdbError(
                "sem mapeamento local para %s e sem chave do TMDB para buscar "
                "(use --tmdb-key ou `tmdb link`)" % resid)
        detail = self.detail(resid)
        if not detail.get("title"):
            raise TmdbError("video/detail nao retornou metadados para %s" % resid)
        base_title, season = split_season(detail.get("title"))
        kind = "tv" if detail.get("is_series") else "movie"
        other = "movie" if kind == "tv" else "tv"
        found = {}
        for search_kind, query, year in ((kind, base_title, detail.get("year") or None),
                                         (kind, base_title, None)):
            for item in self.tmdb.search(search_kind, query, year=year):
                found.setdefault((search_kind, item["id"]), item)
        scored = self._score_tmdb_items(list(found.values()), detail, season)
        accepted = [row for row in scored if row[0] >= self.threshold]
        if not accepted:
            for search_kind, query, year in ((other, base_title, detail.get("year") or None),
                                             (other, base_title, None)):
                for item in self.tmdb.search(search_kind, query, year=year):
                    found.setdefault((search_kind, item["id"]), item)
            scored = self._score_tmdb_items(list(found.values()), detail, season)
            accepted = [row for row in scored if row[0] >= self.threshold]
        matches = []
        for score, meta, reasons in accepted[:5]:
            matches.append({"tmdb_id": meta["id"], "kind": meta["kind"],
                            "title": meta.get("title", ""), "year": meta.get("year", 0),
                            "poster_path": meta.get("poster_path", ""),
                            "confidence": round(float(score), 3), "reasons": reasons})
        best = matches[0] if matches else None
        if save and best:
            match = {"resid": resid, "title": detail.get("title"),
                     "year": detail.get("year"), "season": detail.get("season"),
                     "confidence": best["confidence"],
                     "poster_path": tmdb_image_path(detail.get("posterurl"),
                                                    detail.get("bgposterurl"))}
            self._persist({"id": best["tmdb_id"], "kind": best["kind"]}, match,
                          self._source_of(best))
            self.map.save()
        return {"source": "tmdb", "resid": resid, "detail": detail,
                "matches": matches, "best": best, "saved": bool(save and best)}

    # ---------------------------------------------------------- vinculo manual
    def link(self, resid, tmdb_id, kind="movie", season=None, confidence=1.0, save=True):
        entry = self.map.set(resid, tmdb_id, kind, season=season,
                             confidence=confidence, source="manual")
        if save:
            self.map.save()
        return entry

    # ---------------------------------------------------------- internos
    def _candidates(self, meta, kind, limit):
        category = "series" if kind == "tv" else "movie"
        titles = [title for title in (meta.get("title"), meta.get("original_title")) if title]
        found = {}
        for query in titles[:2]:
            for current in (category, "all"):
                for item in self.search(query, current):
                    found.setdefault(item["resid"], item)
        ranked = sorted(found.values(),
                        key=lambda item: title_score(titles, item.get("title")),
                        reverse=True)
        candidates = []
        for item in ranked[:limit]:
            detail = self.detail(item["resid"])
            if detail.get("title"):
                candidates.append(detail)
        return candidates

    def _score_tmdb_items(self, metas, detail, season):
        preliminary = []
        for meta in metas:
            score, reasons = self.score(meta, detail,
                                        season=season if meta["kind"] == "tv" else None)
            preliminary.append((score, meta, reasons))
        preliminary.sort(key=lambda row: -row[0])
        refined = []
        for score, meta, reasons in preliminary[:6]:
            info = self.season(meta["id"], season) if (meta["kind"] == "tv" and season) else None
            if info:
                score, reasons = self.score(meta, detail, season=season, season_info=info)
            refined.append((score, meta, reasons))
        refined.sort(key=lambda row: -row[0])
        return refined

    @staticmethod
    def _source_of(match):
        return "auto:imagem" if match.get("reasons", {}).get("imagem") else "auto:titulo"

    def _match_dict(self, meta, detail, score, reasons):
        return {"resid": str(detail.get("resid", "")), "title": detail.get("title", ""),
                "year": _int(detail.get("year")), "season": detail.get("season"),
                "confidence": round(float(score), 3), "reasons": reasons,
                "poster_path": tmdb_image_path(detail.get("posterurl"),
                                               detail.get("bgposterurl"))}

    @staticmethod
    def _entry_match(entry):
        return {"resid": entry.get("resid", ""), "title": entry.get("title", ""),
                "year": _int(entry.get("year")), "season": entry.get("season"),
                "confidence": _float(entry.get("confidence")),
                "tmdb_id": _int(entry.get("tmdb_id")), "kind": entry.get("kind", "movie"),
                "source": entry.get("source", ""), "reasons": {}}

    def _persist(self, meta, match, source):
        self.map.set(match.get("resid"), meta.get("id"), meta.get("kind", "movie"),
                     title=match.get("title", ""), year=match.get("year", 0),
                     season=match.get("season"), confidence=match.get("confidence", 0.0),
                     source=source, poster_path=match.get("poster_path", ""))


__all__ = [
    "DEFAULT_THRESHOLD", "TmdbClient", "TmdbError", "TmdbMap", "TmdbResolver",
    "default_map_path", "normalize_kind", "norm_title", "split_season",
    "title_score", "tmdb_image_path", "tmdb_image_url", "year_of",
]
