"""Correspondência conservadora entre títulos Cinemeta/TMDB e CarnavalFlicks."""
from datetime import datetime, timezone
import re
import unicodedata


_SEASON_SUFFIX = re.compile(
    r"(?:^|[\s\-:|])(?:season|temporada|saison)\s*\d{1,3}\b.*$",
    re.IGNORECASE,
)
_YEAR = re.compile(r"(?<!\d)(19\d{2}|20\d{2})(?!\d)")
_SERIES_LABEL = re.compile(r"\b(?:tv|series?|shows?|s[eé]ries?|televis(?:ion|iva))\b", re.I)
_MOVIE_LABEL = re.compile(r"\b(?:movies?|films?|filmes?|cinema)\b", re.I)


def norm_title(value):
    """Normaliza título e remove um sufixo explícito de temporada."""
    if not isinstance(value, str) or not value.strip():
        return ""
    value = _SEASON_SUFFIX.sub("", value.strip())
    value = unicodedata.normalize("NFKD", value).casefold()
    value = "".join(char for char in value if not unicodedata.combining(char))
    value = value.replace("&", " e ")
    return re.sub(r"[^a-z0-9]+", " ", value).strip()


def title_similarity(source_title, target_titles):
    """Pontua títulos por igualdade, tokens e contenção (0–1)."""
    source = norm_title(source_title)
    if not source:
        return 0.0
    source_tokens = set(source.split())
    best = 0.0
    for title in target_titles:
        target = norm_title(title)
        if not target:
            continue
        if source == target:
            return 1.0
        target_tokens = set(target.split())
        shared = len(source_tokens & target_tokens)
        if not shared:
            continue
        jaccard = shared / max(len(source_tokens), len(target_tokens))
        containment = shared / min(len(source_tokens), len(target_tokens))
        best = max(best, jaccard, containment * 0.9)
    return best


def year_from_value(value):
    """Lê um ano explícito ou um timestamp Unix em segundos/milissegundos."""
    if isinstance(value, (int, float)):
        number = int(value)
        if 1900 <= number <= 2100:
            return number
        if number >= 100_000_000_000:
            number //= 1000
        if 1_000_000_000 <= number <= 4_102_444_800:
            try:
                return datetime.fromtimestamp(number, tz=timezone.utc).year
            except (OverflowError, OSError, ValueError):
                return 0
    text = str(value or "").strip()
    if text.isdigit():
        try:
            number = int(text)
        except ValueError:
            number = 0
        if 1900 <= number <= 2100:
            return number
        if number >= 100_000_000_000:
            number //= 1000
        if 1_000_000_000 <= number <= 4_102_444_800:
            try:
                return datetime.fromtimestamp(number, tz=timezone.utc).year
            except (OverflowError, OSError, ValueError):
                return 0
    match = _YEAR.search(text)
    return int(match.group(1)) if match else 0


def metadata_titles(metadata):
    """Extrai título principal, original e nomes alternativos sem duplicatas."""
    if not isinstance(metadata, dict):
        return []
    values = [metadata.get("name"), metadata.get("originalTitle"), metadata.get("original_title")]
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


def source_kind(item):
    """Converte os rótulos/códigos observados no detalhe em movie ou series."""
    if not isinstance(item, dict):
        return None
    for field in ("movieTypeName", "movie_type_name", "typeName", "mediaType", "type"):
        label = item.get(field)
        if not isinstance(label, str):
            continue
        if _SERIES_LABEL.search(label):
            return "series"
        if _MOVIE_LABEL.search(label):
            return "movie"

    raw_type = item.get("movieType", item.get("movie_type"))
    try:
        numeric_type = int(raw_type)
    except (TypeError, ValueError):
        numeric_type = None
    if numeric_type == 1:
        return "series"
    if numeric_type in (0, 2):
        return "movie"

    seasons = item.get("seasons")
    if isinstance(seasons, list) and seasons:
        return "series"
    if item.get("seasonNumber") or item.get("season_number"):
        return "series"
    return None


def source_id(item):
    """Retorna apenas IDs decimais aceitos pelo protocolo de rotas do addon."""
    if not isinstance(item, dict):
        return ""
    value = item.get("id") or item.get("movieId") or item.get("movie_id")
    identifier = str(value or "")
    return identifier if re.fullmatch(r"\d{1,25}", identifier) else ""


def source_year(item):
    """O ano de catálogo é apenas um sinal fraco; não é tratado como estreia."""
    if not isinstance(item, dict):
        return 0
    for field in ("year", "releaseYear", "release_year", "publishTime", "publish_time"):
        year = year_from_value(item.get(field))
        if year:
            return year
    return 0


def rank_candidates(rows, titles, target_year, kind):
    """Ordena candidatos; título forte prevalece sobre publishTime da fonte."""
    ranked = []
    if not isinstance(rows, (list, tuple)):
        return ranked
    for position, row in enumerate(rows):
        if not isinstance(row, dict) or not source_id(row):
            continue
        row_kind = source_kind(row)
        if row_kind and row_kind != kind:
            continue
        title = row.get("title") or row.get("name") or ""
        similarity = title_similarity(title, titles)
        if similarity < 0.75:
            continue
        actual_year = source_year(row)
        year_diff = abs(actual_year - target_year) if actual_year and target_year else None
        # publishTime pode ser a entrada no catálogo. Só um título fraco é
        # descartado quando a diferença temporal é muito grande.
        if similarity < 0.8 and year_diff is not None and year_diff > 6:
            continue
        year_bonus = (2 if year_diff == 0 else 1.2 if year_diff == 1
                      else 0.5 if year_diff is not None and year_diff <= 3 else 0)
        ranked.append({
            "row": row,
            "similarity": similarity,
            "score": similarity * 4 + year_bonus,
            "position": position,
        })
    ranked.sort(key=lambda item: (-item["score"], item["position"]))
    return ranked
