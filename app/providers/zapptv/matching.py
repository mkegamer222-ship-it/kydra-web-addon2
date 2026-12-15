"""Critérios conservadores para correlacionar títulos ZappTV com metadados IMDb/TMDB."""
from difflib import SequenceMatcher
import re
import unicodedata
from urllib.parse import urlsplit

_TMDB_IMAGE_HOSTS = ('aiphotoalbum1.com', 'aiphotoalbum.com', 'image.tmdb.org')
_IMAGE_RE = re.compile(r'/t/p/(?:[^/]+/)?([^/?#]+\.(?:jpe?g|png|webp))', re.IGNORECASE)
_SEASON_PATTERNS = (
    re.compile(r'\b(?:temporada|temporadas|season)\s*(\d{1,3})\b', re.IGNORECASE),
    re.compile(r'\bT(\d{1,2})\b'),
)


def deaccent(text):
    if not text:
        return ''
    normalized = unicodedata.normalize('NFKD', text)
    return ''.join(character for character in normalized
                   if not unicodedata.combining(character))


def norm_title(text):
    text = deaccent(text or '').lower().replace('&', ' e ')
    return re.sub(r'[^a-z0-9]+', ' ', text).strip()


def split_season(title):
    """Separa o nome e o número da temporada quando ela está explícita."""
    title = (title or '').strip()
    for pattern in _SEASON_PATTERNS:
        match = pattern.search(title)
        if match:
            base = re.sub(r'[\s\-:,|]+$', '', title[:match.start()]).strip()
            return base or title, int(match.group(1))
    return title, None


def tmdb_image_path(*urls):
    """Extrai um caminho de imagem TMDB de uma URL de imagem da ZappTV."""
    for url in urls:
        if not isinstance(url, str) or not url:
            continue
        host = (urlsplit(url).hostname or '').lower().rstrip('.')
        if host and not any(host == hint or host.endswith('.' + hint)
                            for hint in _TMDB_IMAGE_HOSTS):
            continue
        match = _IMAGE_RE.search(url)
        if match:
            return '/' + match.group(1)
    return ''


def similarity(title, wanted):
    base, _ = split_season(title or '')
    normalized = norm_title(base)
    if not normalized:
        return 0.0
    if normalized in wanted:
        return 1.0
    if len(normalized) < 8:
        return 0.0
    return max((SequenceMatcher(None, normalized, other).ratio()
                for other in wanted if len(other) >= 8), default=0.0)


def matches(detail, kind, wanted, year, season, images):
    if not detail.get('found') or bool(detail.get('is_series')) != (kind == 'series'):
        return False
    if kind == 'series':
        try:
            requested_season = int(season)
        except (TypeError, ValueError):
            return False
        if (detail.get('season') or 1) != requested_season:
            return False
    actual_year = detail.get('year') or 0
    # Temporadas posteriores podem ter um ano diferente da estreia da série.
    compare_year = kind == 'movie' or (kind == 'series' and int(season) == 1)
    if compare_year and year and actual_year and year != actual_year:
        return False
    score = similarity(detail.get('title'), wanted)
    source_images = {
        tmdb_image_path(detail.get('posterurl')),
        tmdb_image_path(detail.get('bgposterurl')),
    } - {''}
    image_matches = bool(source_images.intersection(images))
    same_year = bool(compare_year and year and actual_year and year == actual_year)
    return score == 1.0 or (score >= 0.93 and (same_year or image_matches))
