"""Correspondência conservadora entre metadados IMDb/TMDB e títulos FilmoQuiz.

A API só conhece IDs internos (``vod_id``) e o catálogo nomeia cada temporada
como um título próprio (``Série - Temporada 2``). A correspondência usa:

* título base (sem sufixo de temporada), normalizado e sem acentos;
* ano do catálogo como sinal fraco (pode ser o ano de entrada no catálogo);
* temporada explícita, extraída do nome ou do campo ``vod_serial``.

Nada é vinculado com base em ID: um ``vod_id`` interno nunca é tratado como ID
externo.
"""
from difflib import SequenceMatcher
import re
import unicodedata


_SEASON_SUFFIX = re.compile(
    r"\s*[-–—:|]\s*(?:temporada|season|saison|parte|part)\s*(\d{1,3})\s*$",
    re.IGNORECASE,
)
_SEASON_LOOSE = re.compile(
    r"\b(?:temporada|season|saison)\s*(\d{1,3})\s*$",
    re.IGNORECASE,
)
_YEAR = re.compile(r"(?<!\d)(19\d{2}|20\d{2})(?!\d)")
_SERIES_LABEL = re.compile(r"\b(?:tv|series?|shows?|s[eé]ries?|televis(?:ion|iva))\b", re.I)
_MOVIE_LABEL = re.compile(r"\b(?:movies?|films?|filmes?|cinema)\b", re.I)
_NON_WORD = re.compile(r"[^a-z0-9]+")


def deaccent(text):
    if not isinstance(text, str) or not text:
        return ""
    normalized = unicodedata.normalize("NFKD", text)
    return "".join(char for char in normalized if not unicodedata.combining(char))


def norm_title(text):
    """Minúsculas, sem acentos, ``&`` → ``e``, pontuação vira espaço."""
    value = deaccent(text).casefold().replace("&", " e ")
    return re.sub(r"\s+", " ", _NON_WORD.sub(" ", value)).strip()


def split_season(title):
    """Separa ``Título - Temporada 2`` em ``("Título", 2)``."""
    text = title.strip() if isinstance(title, str) else ""
    if not text:
        return "", None
    match = _SEASON_SUFFIX.search(text) or _SEASON_LOOSE.search(text)
    if not match:
        return text, None
    base = re.sub(r"[\s\-–—:,|]+$", "", text[:match.start()]).strip()
    return (base or text), int(match.group(1))


def base_title(title):
    return split_season(title)[0]


def year_from_value(value):
    """Lê um ano explícito ou um timestamp Unix em segundos/milissegundos."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        number = int(value)
        if 1900 <= number <= 2100:
            return number
        if number >= 100_000_000_000:
            number //= 1000
        if 1_000_000_000 <= number <= 4_102_444_800:
            try:
                from datetime import datetime, timezone
                return datetime.fromtimestamp(number, tz=timezone.utc).year
            except (OverflowError, OSError, ValueError):
                return 0
        return 0
    text = str(value or "").strip()
    match = _YEAR.search(text)
    return int(match.group(1)) if match else 0


def metadata_titles(metadata):
    """Título principal, original e alternativos, sem duplicatas."""
    if not isinstance(metadata, dict):
        return []
    values = [metadata.get("name"), metadata.get("originalTitle"),
              metadata.get("original_title")]
    alternatives = metadata.get("alternative_titles") or metadata.get("altTitles") or []
    if isinstance(alternatives, str):
        values.append(alternatives)
    elif isinstance(alternatives, (list, tuple, set)):
        values.extend(alternatives)
    result, seen = [], set()
    for value in values:
        if not isinstance(value, str) or not value.strip():
            continue
        title = value.strip()
        normalized = norm_title(title)
        if normalized and normalized not in seen:
            result.append(title)
            seen.add(normalized)
    return result[:5]


def title_similarity(source_title, wanted):
    """Similaridade 0–1 entre o título da fonte e o conjunto de títulos alvo."""
    source = norm_title(base_title(source_title))
    if not source or not wanted:
        return 0.0
    source_tokens = set(source.split())
    best = 0.0
    for title in wanted:
        target = norm_title(base_title(title))
        if not target:
            continue
        if source == target:
            return 1.0
        target_tokens = set(target.split())
        shared = len(source_tokens & target_tokens)
        if shared:
            jaccard = shared / max(len(source_tokens), len(target_tokens))
            containment = shared / min(len(source_tokens), len(target_tokens))
            best = max(best, jaccard, containment * 0.9)
        if best < 0.99:
            best = max(best, max(0.0, 0.65 * SequenceMatcher(None, source, target).ratio() - 0.10))
    return min(1.0, best)


def source_kind(detail):
    """Converte os rótulos/códigos do catálogo em ``movie`` ou ``series``.

    O detalhe não traz um campo de tipo explícito: ``type_pid`` é sempre 2 nos
    samples. O total de episódios (``vod_total``) e a temporada (``vod_serial``)
    distinguem temporada de série (vários episódios) de filme (um item).

    Cartões de busca têm a sua própria regra em ``adapter._card_kind``, que
    olha o mesmo ``vod_total``/``vod_serial`` sem exigir ``vod_collection``.
    """
    if not isinstance(detail, dict):
        return None
    for field in ("movieTypeName", "typeName", "mediaType"):
        label = detail.get(field)
        if isinstance(label, str) and label.strip():
            if _SERIES_LABEL.search(label):
                return "series"
            if _MOVIE_LABEL.search(label):
                return "movie"
    # Sinais, do mais forte ao mais fraco. `vod_serial` só decide no fim: o
    # catálogo marca filme com `vod_serial=1`, então usá-lo antes rotularia
    # filme como série (o `videwo`/coleção de um filme tem um item só, e o nome
    # de uma temporada traz o sufixo explícito).
    name = detail.get("vod_name")
    if isinstance(name, str) and split_season(name)[1]:
        return "series"
    try:
        total = int(detail.get("vod_total"))
    except (TypeError, ValueError, OverflowError):
        total = 0
    if total > 1:
        return "series"
    for field in ("seasonNumber", "season_number", "vod_serial"):
        try:
            season = int(detail.get(field))
        except (TypeError, ValueError, OverflowError):
            season = 0
        # ``vod_serial == 1`` aparece tanto em filme quanto na 1ª temporada;
        # só uma temporada > 1 é sinal de série quando o total é 1.
        if season > 1:
            return "series"
    return "movie"


def source_id(row):
    """``vod_id`` decimal aceito pelas rotas do addon, ou ``""``."""
    if not isinstance(row, dict):
        return ""
    value = row.get("id", row.get("vod_id"))
    identifier = str(value or "")
    return identifier if re.fullmatch(r"\d{1,25}", identifier) else ""


def source_year(row):
    return year_from_value(row.get("vod_year")) if isinstance(row, dict) else 0


def rank_candidates(rows, titles, target_year, kind, exclude=()):
    """Ordena cartões de busca por similaridade, ano e temporada.

    Um título forte (≥ 0.9) dispensa bônus de ano: o catálogo pode republicar
    um título com o ano de entrada, então o ano nunca elimina um casamento
    textual exato.
    """
    ranked = []
    if not isinstance(rows, (list, tuple)):
        return ranked
    for position, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        identifier = source_id(row)
        if not identifier or identifier in exclude:
            continue
        name = row.get("vod_name") or row.get("name") or ""
        similarity = title_similarity(name, titles)
        if similarity < 0.72:
            continue
        actual_year = source_year(row)
        year_diff = abs(actual_year - target_year) if actual_year and target_year else None
        if similarity < 0.8 and year_diff is not None and year_diff > 3:
            continue
        year_bonus = (2 if year_diff == 0 else 1.2 if year_diff == 1
                      else 0.5 if year_diff is not None and year_diff <= 3 else 0)
        season = split_season(name)[1] if kind == "series" else None
        ranked.append({
            "row": row,
            "id": identifier,
            "similarity": similarity,
            "season": season,
            "score": similarity * 4 + year_bonus,
            "position": position,
        })
    ranked.sort(key=lambda item: (-item["score"], item["position"]))
    return ranked


def search_queries(titles, limit=6):
    """Consultas para o ``/SearchV2``, da mais específica para a mais curta.

    A busca do FilmoQuiz é textual: mandar o título inteiro (com ``:``, ``&`` e
    subtítulo) costuma voltar vazia quando o catálogo o registra com outra
    pontuação ou só pelo subtítulo. O kit usa o título base (sem temporada);
    aqui a mesma ideia é estendida a pedaços progressivamente menores, para que
    um título não casado não consuma todas as tentativas.

    A ordem importa: as primeiras consultas são as do kit (título completo);
    as variações vêm depois e podem trazer mais ruído — a confirmação no
    ``/Detail`` continua filtrando.
    """
    candidates = []

    def add(value):
        value = str(value or "").strip(" \t-–—:,|./")
        if len(value) < 2 or value in candidates:
            return
        # Só pontuação não é consulta útil.
        if not re.search(r"[0-9a-zA-ZÀ-ÿ]", value):
            return
        candidates.append(value)

    for title in titles:
        if not isinstance(title, str) or not title.strip():
            continue
        full = title.strip()
        base = base_title(full).strip()
        add(full)
        add(base)
        # Subtítulo depois de ":" costuma ser o nome comercial no catálogo.
        if ":" in base:
            head, _, tail = base.partition(":")
            add(tail)
            add(head)
        # Título com "&": as metades ainda são distintivas.
        if "&" in base:
            for part in base.split("&"):
                add(part)
        # Título comprido: o começo ainda é distintivo.
        words = base.split()
        if len(words) > 4:
            add(" ".join(words[:4]))
    return candidates[:limit]
