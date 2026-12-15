"""Adaptador FilmoQuiz (Poseidon) para metadados e streams do protocolo Stremio.

Fluxo de uma reprodução de filme:

1. ``/SearchV2`` pelo título (Cinemeta/TMDB), com cache de correspondência;
2. ``/Detail`` do ``vod_id`` correspondente;
3. ``down_url`` + resolução + ``/hls/index.m3u8`` — a URL só é publicada quando
   o detalhe realmente a entregou à sessão.

Séries têm um detalhe extra: o catálogo nomeia **cada temporada** como um
título próprio (``Série - Temporada 2``), então a temporada pedida escolhe o
``vod_id`` certo e o episódio é localizado pela posição em ``vod_collection``
(0-based; o campo ``collection`` pode não ser contíguo).

O adaptador nunca:
* trata ``vod_id`` interno como IMDb;
* fabrica ou assina URL de mídia;
* envia telemetria de reprodução;
* contorna prévia, anúncio ou assinatura.
"""
import logging
import re
import threading
import time
from urllib.parse import urlsplit

from .client import (
    FilmoQuizAuthError, FilmoQuizClient, FilmoQuizError, FilmoQuizRetryableError,
)
from .matching import (
    base_title, metadata_titles, norm_title, rank_candidates, search_queries,
    source_id, source_kind, source_year, split_season, title_similarity,
    year_from_value,
)
from .overlay import EpisodeOverlay


_MAX_MATCH_QUERIES = 4
_MAX_DETAILS_PER_QUERY = 2
# Orçamento único da fonte dentro da rota (a rota espera até 35 s no total e
# as três fontes correm em paralelo; ~14 s deixa margem para o pior caso).
_MATCH_BUDGET = 14.0
# Resultados devolvidos pela busca do catálogo (o Stremio pagina com `skip`).
_CATALOG_RESULTS = 12
# Quantos cartões de busca ficam guardados para abrir a ficha sem `/Detail`.
_CARD_CACHE_LIMIT = 200
_MATCH_CACHE_TTL = 20 * 60
_MATCH_CACHE_SIZE = 128
_AUDIO_LABELS = {1: "Legendado", 2: "Dublado"}
_RESOLUTION_LABELS = {"2160": "4K", "1440": "2K", "1080": "FHD 1080P",
                      "720": "HD 720P", "576": "576P", "480": "SD 480P"}

logger = logging.getLogger(__name__)


def _note(reason):
    """Guarda o último motivo sem credencial e devolve-o para reuso.

    A rota já loga "0 streams"; sem o motivo, "não puxa" fica sem diagnóstico
    (token recusado, série na temporada errada, catálogo sem o título). Nunca
    inclui token, ``sign`` ou URL de mídia.
    """
    return reason


def _valid_http_url(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 8192:
        return False
    try:
        parts = urlsplit(value.strip())
    except ValueError:
        return False
    return (parts.scheme.lower() in ("http", "https") and bool(parts.hostname)
            and not parts.username and not parts.password)


def _positive_int(value, default=0):
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return number if number > 0 else default


def _episode_label(episode, index):
    title = str(episode.get("title") or "").strip()
    if title and not re.fullmatch(r"\d{1,4}", title):
        return title
    return f"Episódio {_positive_int(episode.get('collection'), index + 1)}"


def _resolutions(episode):
    """Resoluções numéricas entregues pelo detalhe, maiores primeiro."""
    rows = episode.get("vod_resolution") if isinstance(episode, dict) else None
    values = []
    for row in rows if isinstance(rows, (list, tuple)) else ():
        try:
            number = int(str(row).strip())
        except (TypeError, ValueError):
            continue
        if 144 <= number <= 4320 and number not in values:
            values.append(number)
    return sorted(values, reverse=True)


def _playback_url(episode, resolution=None):
    """``down_url`` + resolução + ``/hls/index.m3u8`` montado com o que veio."""
    if not isinstance(episode, dict):
        return "", ""
    resolutions = _resolutions(episode)
    chosen = str(resolution) if resolution is not None else (
        str(resolutions[0]) if resolutions else "")
    if not chosen or not re.fullmatch(r"\d{3,4}", chosen):
        return "", ""
    base = episode.get("down_url")
    if not isinstance(base, str) or not base.strip().lower().startswith(("http://", "https://")):
        return "", ""
    url = f"{base.strip().rstrip('/')}/{chosen}/hls/index.m3u8"
    return (url, chosen) if _valid_http_url(url) else ("", "")


def _card_kind(row):
    """Tipo a partir do cartão de busca, sem abrir o ``/Detail``.

    ``type_pid`` é sempre 2 e não serve. Um filme/episódio único tem 1 item em
    ``vod_collection``; o cartão expõe isso como ``vod_total``/``vod_behind``
    (1) e sem sufixo de temporada. Série tem mais de um item ou numera a
    temporada no nome.
    """
    name = str(row.get("vod_name") or "")
    if split_season(name)[1]:
        return "series"
    for field in ("vod_total", "vod_behind"):
        total = _positive_int(row.get(field))
        if total > 1:
            return "series"
    season = _positive_int(row.get("vod_serial"))
    if season > 1:
        return "series"
    return "movie"


def _resolution_label(resolution):
    value = str(resolution or "")
    return _RESOLUTION_LABELS.get(value, f"{value}P" if value else "")


class PoseidonSource:
    """Fonte FilmoQuiz. O prefixo público `poseidon:` é o único anunciado."""

    prefix = "poseidon"
    display_name = "🌊Poseidon🌊"

    def __init__(self):
        self._client = None
        self._client_lock = threading.Lock()
        self._match_lock = threading.Lock()
        self._matches = {}
        self._overlay = None
        self._overlay_lock = threading.Lock()
        self.last_reason = ""
        self._card_cache = {}

    # -- infraestrutura -----------------------------------------------------

    def _get_client(self):
        if self._client is None:
            with self._client_lock:
                if self._client is None:
                    self._client = FilmoQuizClient(timeout=8)
        return self._client

    def _get_overlay(self):
        if self._overlay is None:
            with self._overlay_lock:
                if self._overlay is None:
                    self._overlay = EpisodeOverlay()
        return self._overlay

    def warmup(self):
        """Abre a sessão de convidado antes do primeiro usuário."""
        self._get_client().init()

    def probe(self):
        """Checagem de disponibilidade: sessão + busca neutra no catálogo.

        A sessão nova custa ``/comm/init`` e a busca autenticada custa
        ``/SearchV2``; cada uma cabe no prazo de 6 s da sonda, então a fonte
        só é considerada indisponível quando as duas etapas passam disso.
        """
        client = self._get_client()
        client.init()
        rows = client.search("naruto", page=1)
        return {"ok": bool(rows), "detail": f"{len(rows)} resultado(s) na busca neutra"}

    def diagnostics(self):
        """Estado sem credencial: sessão, host e por que a última busca falhou."""
        client = self._client
        info = client.diagnostics() if client is not None else {"reason": ""}
        if self.last_reason:
            info = {**info, "reason": self.last_reason}
        return info

    # -- correspondência ----------------------------------------------------

    @staticmethod
    def _match_key(kind, titles, year, season):
        normalized = tuple(sorted({norm_title(title) for title in titles if norm_title(title)}))
        return kind, int(year or 0), int(season or 0), normalized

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
                self._matches.pop(next(iter(self._matches)), None)
            self._matches[key] = (identifier, time.monotonic() + _MATCH_CACHE_TTL)

    def _forget_match(self, key):
        with self._match_lock:
            self._matches.pop(key, None)

    def _find_match(self, client, kind, titles, target_year, season=None):
        """Procura a temporada certa da série, ou o filme, sem tratar IDs como IMDb.

        O orçamento é repassado a cada chamada (``timeout``), não só conferido
        entre elas: sem isso uma sequência de timeouts de socket estoura o
        prazo da rota e a fonte devolve "sem streams" mesmo tendo encontrado o
        título. Assim o pior caso fica em ``_MATCH_BUDGET`` segundos e ainda
        sobra tempo para as outras fontes no mesmo pedido.
        """
        deadline = time.monotonic() + _MATCH_BUDGET

        def remaining():
            return max(0.5, deadline - time.monotonic())

        seen = set()
        best = None
        # Consultas da mais específica para a mais curta: um título com
        # subtítulo/pontuação diferente no catálogo não consome as tentativas.
        for query in search_queries(titles, _MAX_MATCH_QUERIES):
            if time.monotonic() >= deadline:
                break
            try:
                rows = client.search(query, page=1, timeout=remaining())
            except FilmoQuizError as exc:
                self.last_reason = _note(f"busca falhou: {type(exc).__name__}")
                break
            candidates = rank_candidates(rows, titles, target_year, kind, exclude=seen)
            for candidate in candidates[:_MAX_DETAILS_PER_QUERY]:
                if time.monotonic() >= deadline:
                    break
                identifier = candidate["id"]
                if identifier in seen:
                    continue
                seen.add(identifier)
                if kind == "series" and candidate["season"] is not None \
                        and season is not None and candidate["season"] != season:
                    # Título da série na temporada errada: nem vale abrir o detalhe.
                    continue
                try:
                    detail = client.detail(identifier, timeout=remaining())
                except FilmoQuizError as exc:
                    self.last_reason = _note(
                        f"detalhe {identifier} falhou: {type(exc).__name__}")
                    continue
                if not self._confirmed(detail, kind, titles, target_year):
                    continue
                detail_season = _positive_int(detail.get("vod_serial")) or candidate["season"]
                if kind == "series" and season is not None and detail_season \
                        and detail_season != season:
                    continue
                score = candidate["score"]
                if kind == "series" and season is not None and detail_season == season:
                    score += 1.5
                if best is None or score > best[2]:
                    best = (identifier, detail, score, candidate["similarity"])
                if candidate["similarity"] >= 0.94 and (
                        kind == "movie" or season is None or detail_season == season):
                    return identifier, detail
        if best is None and not self.last_reason:
            self.last_reason = _note(
                "nenhum candidato confirmado na busca" if seen else "busca sem candidatos")
        return (best[0], best[1]) if best else None

    @staticmethod
    def _confirmed(detail, kind, titles, target_year):
        if not isinstance(detail, dict) or not source_id(detail):
            return False
        if source_kind(detail) != kind:
            return False
        name = detail.get("vod_name") or ""
        similarity = title_similarity(name, titles)
        if similarity < 0.75:
            return False
        actual_year = source_year(detail)
        if (similarity < 0.8 and actual_year and target_year
                and abs(actual_year - target_year) > 6):
            return False
        return True

    # -- metadados ----------------------------------------------------------

    def meta(self, kind, resid):
        """Metadados do título na rota ``/meta``.

        O ``/Detail`` do FilmoQuiz entrega título, ano, sinopse, pôster e a
        lista de episódios, os mesmos dados que o Stremio pede na ficha. Uma
        única chamada autenticada resolve o caso; se ela falhar, o que o
        ``/stream`` já tiver guardado no overlay ainda permite montar a ficha.
        """
        if kind not in ("movie", "series") or not re.fullmatch(r"\d{1,25}", str(resid or "")):
            return None
        endpoint = str(resid)
        try:
            detail = self._get_client().detail(endpoint, timeout=_MATCH_BUDGET)
        except FilmoQuizError:
            detail = None
        if detail and source_id(detail) and source_kind(detail) == kind:
            record = self._record(kind, endpoint, detail)
            episodes = [row for row in (detail.get("vod_collection") or [])
                        if isinstance(row, dict)]
            if kind == "series" and episodes:
                record["videos"] = self._all_episodes(episodes)
            self._get_overlay().put(endpoint, record)
        else:
            record = self._stored_meta(kind, endpoint)
            if record is None:
                # Ficha vinda da busca: o cartão já tem nome, ano, pôster e
                # sinopse, então a ficha abre mesmo sem `/Detail` disponível.
                record = self._card_meta(kind, endpoint)
        if record is None:
            return None
        item = {"id": f"{self.prefix}:{resid}", "type": kind,
                "name": record.get("name") or f"Poseidon {resid}"}
        for field in ("poster", "background", "description"):
            if record.get(field):
                item[field] = record[field]
        if record.get("year"):
            item["releaseInfo"] = str(record["year"])
        if kind == "series":
            videos = self._videos_from_record(str(resid), record)
            if videos:
                item["videos"] = videos
        return item

    def _card_meta(self, kind, resid):
        """Ficha montada a partir do cartão guardado em cache pela busca.

        ``search()`` memoriza cada cartão em ``self._card_cache``; aqui ele vira
        ``record`` no mesmo formato do overlay, sem precisar de ``/Detail``.
        """
        card = self._card_cache.get(str(resid))
        if not isinstance(card, dict) or _card_kind(card) != kind:
            return None
        record = {"kind": kind, "name": str(card.get("vod_name") or "").strip()}
        card_year = source_year(card)
        if card_year:
            record["year"] = card_year
        poster = card.get("vod_pic")
        if isinstance(poster, str) and _valid_http_url(poster):
            record["poster"] = poster
        blurb = card.get("vod_blurb")
        if isinstance(blurb, str) and blurb.strip():
            record["description"] = blurb.strip()[:2000]
        return record

    def _stored_meta(self, kind, resid):
        record = self._get_overlay().get(resid)
        if not isinstance(record, dict) or record.get("kind") != kind:
            return None
        return record

    def _videos_from_record(self, resid, record):
        rows = record.get("videos")
        if not isinstance(rows, list) or not rows:
            return []
        season = _positive_int(record.get("season"), 1)
        videos, seen = [], set()
        for index, row in enumerate(rows):
            if not isinstance(row, dict):
                continue
            number = _positive_int(row.get("episode"), index + 1)
            if number in seen:
                continue
            seen.add(number)
            videos.append({
                "id": f"{self.prefix}:{resid}:{season}:{number}",
                "title": str(row.get("name") or f"Episódio {number}"),
                "season": season,
                "episode": number,
            })
        return videos

    # -- streams ------------------------------------------------------------

    def streams(self, kind, resid, season=None, episode=None):
        """Streams por ID interno (``poseidon:<vod_id>``)."""
        if kind not in ("movie", "series") or not re.fullmatch(r"\d{1,25}", str(resid or "")):
            return []
        client = self._get_client()
        try:
            detail = client.detail(str(resid), timeout=_MATCH_BUDGET)
        except FilmoQuizError as exc:
            self.last_reason = _note(f"detalhe {resid} falhou: {type(exc).__name__}")
            raise
        if not detail or source_kind(detail) != kind:
            self.last_reason = _note(f"detalhe {resid} não é {kind}")
            return []
        return self._streams_from_detail(kind, str(resid), detail, season, episode)

    def streams_for_imdb(self, kind, metadata, season=None, episode=None):
        """Resolve IMDb por título/ano/temporada; nunca por identificador bruto.

        Sem título do IMDb/TMDB não há como confirmar o vínculo. Nesse caso a
        fonte não chuta nem usa o ``vod_id`` do pedido: devolve vazio e explica
        o motivo em ``diagnostics()``. A rota de catálogo continua sendo o
        caminho correto quando o usuário quer navegar pelo FilmoQuiz.
        """
        if kind not in ("movie", "series"):
            return []
        titles = metadata_titles(metadata)
        if not titles:
            self.last_reason = _note("metadados sem título utilizável")
            return []
        target_year = year_from_value(
            metadata.get("releaseInfo") or metadata.get("year") or metadata.get("releaseYear"))
        requested_season = None
        if kind == "series":
            requested_season = _positive_int(season)
            if not requested_season:
                self.last_reason = _note("série sem temporada no pedido")
                return []
        client = self._get_client()
        key = self._match_key(kind, titles, target_year, requested_season)
        match = self._cached_match(key)
        if match:
            try:
                detail = client.detail(match, timeout=_MATCH_BUDGET)
            except FilmoQuizError:
                detail = None
            if self._confirmed(detail, kind, titles, target_year):
                return self._streams_from_detail(
                    kind, match, detail, season, episode)
            self._forget_match(key)

        found = self._find_match(client, kind, titles, target_year, requested_season)
        if not found:
            logger.info("Poseidon: %s", self.last_reason or "sem correspondência")
            return []
        identifier, detail = found
        self._remember_match(key, identifier)
        self.last_reason = ""
        return self._streams_from_detail(kind, identifier, detail, season, episode)

    def _streams_from_detail(self, kind, resid, detail, season, episode):
        """Monta os streams e guarda os episódios vistos para o ``/meta``."""
        episodes = [row for row in (detail.get("vod_collection") or [])
                    if isinstance(row, dict)]
        if not episodes:
            return []
        record = self._record(kind, resid, detail)
        if kind == "movie":
            selected = episodes[:1]
        else:
            season_number, selected = self._select_episode(detail, episodes, season, episode)
            if not selected:
                return []
            record["season"] = season_number
            record["videos"] = self._all_episodes(episodes)
        self._get_overlay().put(resid, record)

        audio = self._audio_label(detail)
        streams = []
        for row in selected:
            # Uma faixa por resolução realmente entregue; se o detalhe não
            # listar resolução, a URL padrão (a primeira do CDN) é usada.
            resolutions = _resolutions(row) or [None]
            for resolution in resolutions:
                url, chosen = _playback_url(row, resolution)
                if not url:
                    continue
                quality = _resolution_label(chosen)
                title = f"{quality} · {audio}" if audio else quality
                streams.append({"name": "FilmoQuiz", "title": title, "url": url})
        unique = {}
        for stream in streams:
            unique.setdefault((stream["url"], stream["title"]), stream)
        if not unique:
            self.last_reason = _note("detalhe sem resolução/down_url reproduzível")
        return list(unique.values())

    @staticmethod
    def _record(kind, resid, detail):
        record = {"kind": kind, "name": str(detail.get("vod_name") or "").strip(),
                  "updated": int(time.time())}
        picture = detail.get("vod_pic")
        if isinstance(picture, str) and _valid_http_url(picture):
            record["poster"] = picture
            record["background"] = picture
        blurb = detail.get("vod_blurb")
        if isinstance(blurb, str) and blurb.strip():
            record["description"] = blurb.strip()[:4000]
        year = source_year(detail)
        if year:
            record["year"] = year
        season = _positive_int(detail.get("vod_serial"))
        if season:
            record["season"] = season
        return record

    @staticmethod
    def _audio_label(detail):
        options = detail.get("audio_type_option")
        labels = []
        for option in options if isinstance(options, list) else ():
            if not isinstance(option, dict):
                continue
            label = str(option.get("type_name") or "").strip()
            try:
                code = int(option.get("type"))
            except (TypeError, ValueError):
                code = 0
            label = label or _AUDIO_LABELS.get(code, "")
            if label and label not in labels:
                labels.append(label)
        return " / ".join(labels[:2])

    @staticmethod
    def _all_episodes(rows):
        episodes = []
        for index, row in enumerate(rows if isinstance(rows, (list, tuple)) else ()):
            if not isinstance(row, dict):
                continue
            number = _positive_int(row.get("collection"), index + 1)
            episodes.append({"episode": number, "name": _episode_label(row, index)})
            if len(episodes) >= 2000:
                break
        return episodes

    @staticmethod
    def _select_episode(detail, rows, season, episode):
        """Temporada e episódio pedidos → linhas de ``vod_collection``."""
        try:
            requested_season = int(season)
            requested_episode = int(episode)
        except (TypeError, ValueError):
            return 0, []
        detail_season = _positive_int(detail.get("vod_serial")) or \
            (split_season(str(detail.get("vod_name") or ""))[1] or 1)
        if requested_season != detail_season:
            return detail_season, []
        for row in rows:
            if _positive_int(row.get("collection")) == requested_episode:
                return detail_season, [row]
        # Numeração não contígua (o sample tem 1,3,4,5,6): a posição é o
        # último recurso, igual ao índice 0-based documentado do kit.
        if 1 <= requested_episode <= len(rows):
            return detail_season, [rows[requested_episode - 1]]
        return detail_season, []

    # -- catálogo opcional --------------------------------------------------

    def search(self, kind, query):
        """Busca do catálogo do addon (``/catalog/.../kydra-search``).

        O cartão do ``/SearchV2`` já traz ``id``, ``vod_name``, ``vod_year``,
        ``vod_total``, ``vod_pic``, ``vod_blurb`` e ``vod_serial``: dá para
        montar a ficha sem abrir o ``/Detail`` de cada resultado (que custaria
        uma chamada autenticada por item e estouraria o prazo da rota).

        O tipo vem do cartão (sufixo de temporada, ``vod_total``/``vod_behind``,
        ``vod_serial``), nunca de ``type_pid`` (sempre 2).
        """
        if kind not in ("movie", "series") or not isinstance(query, str) or not query.strip():
            return []
        client = self._get_client()
        result, seen = [], set()
        try:
            rows = client.search(query.strip()[:100], page=1, timeout=_MATCH_BUDGET)
        except FilmoQuizError as exc:
            self.last_reason = _note(f"busca de catálogo falhou: {type(exc).__name__}")
            return []
        for row in rows:
            identifier = source_id(row)
            if not identifier or identifier in seen:
                continue
            seen.add(identifier)
            name = str(row.get("vod_name") or "").strip()
            if not name:
                continue
            if _card_kind(row) != kind:
                continue
            item = {"id": f"{self.prefix}:{identifier}", "type": kind, "name": name}
            poster = row.get("vod_pic")
            if isinstance(poster, str) and _valid_http_url(poster):
                item["poster"] = poster
            blurb = row.get("vod_blurb")
            if isinstance(blurb, str) and blurb.strip():
                item["description"] = blurb.strip()[:2000]
            year = source_year(row)
            if year:
                item["releaseInfo"] = str(year)
            result.append(item)
            if len(self._card_cache) < _CARD_CACHE_LIMIT:
                self._card_cache[str(identifier)] = dict(row)
            if len(result) >= _CATALOG_RESULTS:
                break
        if not result:
            self.last_reason = _note(f"catálogo sem {kind} para {query.strip()[:40]!r}")
        return result
