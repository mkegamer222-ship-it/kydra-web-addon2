"""Apresentação uniforme dos streams retornados pelas fontes."""
import re

DISCORD_URL = 'https://discord.gg/yZqpxb8X3J'

# Qualidade em ordem decrescente; testada nessa ordem (1080 antes de hd).
_QUALITY = (
    (re.compile(r'\b8k\b|4320'), 8),
    (re.compile(r'\b4k\b|2160'), 7),
    (re.compile(r'1440|\b2k\b'), 6),
    (re.compile(r'1080|full\s*hd|\bfhd\b'), 5),
    (re.compile(r'720'), 4),
    (re.compile(r'\bhd\b|\bhq\b'), 3),
    (re.compile(r'480|576|\bsd\b'), 2),
)


def support_stream():
    """Entrada de apoio exibida em segundo lugar em cada lista de streams.

    Usa ``externalUrl`` (e nunca ``url``): o protocolo trata ``url`` como
    vídeo e os clientes tentam dar play; ``externalUrl`` é o ponteiro de
    "abrir no navegador" — no stremio-core o enum é `untagged` com ``Url``
    primeiro, então ter os dois faria o ``externalUrl`` ser ignorado.
    """
    return {
        'name': '💛 Apoie o projeto',
        'title': '❤️ Apoie o projeto\n💬 Entre no nosso Discord',
        'externalUrl': DISCORD_URL,
    }


def _audio_rank(title):
    """0 = dublado, 1 = sem indicação, 2 = legendado."""
    text = title.lower()
    if 'legendado' in text:
        return 2
    if 'dublado' in text:
        return 0
    return 1


def _quality_rank(title):
    """Maior = melhor; 0 quando a qualidade não está indicada (fica por último)."""
    text = title.lower()
    for pattern, rank in _QUALITY:
        if pattern.search(text):
            return rank
    return 0


def prioritize(streams):
    """Reordena a lista final por dublagem e qualidade, sem tratar fonte.

    Dublado antes de neutro antes de legendado; dentro de cada grupo, maior
    qualidade primeiro. A ordenação é estável e usa só o conteúdo do título —
    empates mantêm a ordem de chegada das fontes, sem privilegiar origem.
    """
    return sorted(
        streams,
        key=lambda item: (
            _audio_rank(str(item.get('title') or '')),
            -_quality_rank(str(item.get('title') or '')),
        ),
    )


def with_support(streams):
    """Insere a entrada de apoio em segundo lugar na lista final (se não vazia).

    Chamado uma única vez por resposta, depois que todos os lotes de fontes
    foram fundidos — o primeiro item é sempre um stream real e a entrada de
    apoio vem em seguida, uma única vez.
    """
    if streams:
        streams.insert(1, support_stream())
    return streams


def format_streams(streams, live=False, source_name=None):
    result = []
    for stream in streams:
        if not isinstance(stream, dict) or not stream.get('url'):
            continue
        item = dict(stream)
        detail = str(item.get('title') or 'Qualidade não informada').strip()
        if live:
            item['name'] = '📺 Kydra Web'
            item['title'] = f'🟢 Ao vivo\n📺 {detail}'
        else:
            item['name'] = f'🎬 Kydra Web · {source_name}' if source_name else '🎬 Kydra Web'
            item['title'] = f'✨ A melhor addon\n📺 {detail}'
        result.append(item)
    return result
