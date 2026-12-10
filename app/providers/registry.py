from .bike.adapter import Bike
from .carnaval.adapter import Carnaval
from .ligeirinho.adapter import Ligeirinho
from .live.adapter import LiveChannels
from .zapptv.adapter import SourceOne


def get_sources():
    return [SourceOne(), Carnaval(), Ligeirinho(), Bike(), LiveChannels()]
