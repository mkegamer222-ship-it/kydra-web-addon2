"""Registro das fontes Stremio carregadas por padrão."""
from .carnavalflicks import CarnavalFlicksSource
from .poseidon import PoseidonSource
from .zapptv import ZappTVSource


def get_sources():
    """Retorna as fontes ativas: ZappTV, CarnavalFlicks e FilmoQuiz."""
    return [ZappTVSource(), CarnavalFlicksSource(), PoseidonSource()]
