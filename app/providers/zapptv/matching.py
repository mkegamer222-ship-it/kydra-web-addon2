"""Critérios conservadores para relacionar resultados locais a metadados externos."""
from difflib import SequenceMatcher
from .reference.zapptv_tmdb import norm_title, split_season, tmdb_image_path


def similarity(title, wanted):
    base, _ = split_season(title or '')
    normalized = norm_title(base)
    if not normalized:
        return 0.0
    if normalized in wanted:
        return 1.0
    if len(normalized) < 8:
        return 0.0
    return max((SequenceMatcher(None, normalized, other).ratio() for other in wanted if len(other) >= 8), default=0.0)


def matches(detail, kind, wanted, year, season, images):
    if not detail.get('found') or bool(detail.get('is_series')) != (kind == 'series'):
        return False
    if kind == 'series' and (detail.get('season') or 1) != int(season):
        return False
    actual_year = detail.get('year') or 0
    # A temporada 2+ pode ter ano diferente da estreia da série.
    compare_year = kind == 'movie' or (kind == 'series' and int(season) == 1)
    if compare_year and year and actual_year and year != actual_year:
        return False
    score = similarity(detail.get('title'), wanted)
    source_images = {tmdb_image_path(detail.get('posterurl')), tmdb_image_path(detail.get('bgposterurl'))} - {''}
    image_matches = bool(source_images.intersection(images))
    same_year = bool(compare_year and year and actual_year and year == actual_year)
    return score == 1.0 or (score >= 0.93 and (same_year or image_matches))
