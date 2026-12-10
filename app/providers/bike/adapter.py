"""Fonte somente de streams: BXStreams, resolvida por ID IMDb direto.

Não há busca nem metadados — o addon de origem também não tem. O Cinemeta
resolve o título e ``streams_for_id`` recebe o ID completo (``tt…`` e
``tt…:S:E`` para séries). Os itens promocionais da origem (``externalUrl``)
são descartados e o restante é normalizado para
``Qualidade · Áudio · ⚡ Codinome``, com deduplicação por esse triplo (o mesmo
arquivo pode aparecer em dois painéis com URLs distintas).
"""
import ipaddress
import re
from urllib.parse import urlsplit

from .client import Client, EPISODE, IMDB

BOX_LINE = re.compile(r'^[┌├└]\s*(.*)$')
AUDIO = re.compile(r'Dublado|Legendado')


def public_url(value):
    """URL de mídia aceitável. Como a das demais fontes, mas aceita a porta
    dos painéis da origem (ex.: ``:8880``)."""
    if not isinstance(value, str) or len(value) > 4096 or any(c.isspace() for c in value):
        return False
    try:
        parts = urlsplit(value)
        host = (parts.hostname or '').lower().rstrip('.')
        if (parts.scheme not in ('https', 'http') or not host or parts.username
                or parts.password or parts.port == 0 or host == 'localhost'
                or host.endswith(('.local', '.localhost', '.internal'))):
            return False
        try:
            return ipaddress.ip_address(host).is_global
        except ValueError:
            return '.' in host
    except ValueError:
        return False


def format_detail(name, title):
    """``BXStreams | 1080p`` + bloco ``┌ ├ └`` → ``1080p · Dublado · ⚡ Lucy``.

    A marca da origem (prefixo do ``name`` e a linha ``🔗``) é descartada;
    faltando tudo, devolve string vazia (a formatação comum mostra o padrão).
    """
    quality = ''
    raw_name = str(name or '')
    if '|' in raw_name:
        quality = raw_name.split('|', 1)[1].strip()
    audio = codinome = ''
    for line in str(title or '').splitlines():
        match = BOX_LINE.match(line.strip())
        text = (match.group(1) if match else line).strip()
        if not audio and ('🇧🇷' in text or '🇺🇸' in text):
            found = AUDIO.search(text)
            if found:
                audio = found.group(0)
        if not codinome and text.startswith('⚡'):
            codinome = text.strip()
    return ' · '.join(part for part in (quality, audio, codinome) if part)


class Bike:
    prefix = None
    display_name = '🚲 Bike 🚲'
    # Sem atributo ``priority``: pool prioritário (5 workers). O pool
    # secundário tem 1 slot compartilhado com o Ligeirinho e caberia mal aqui,
    # já que a cota da origem é serializada pelo próprio cliente (≥6 s).

    def __init__(self, client=None):
        self.client = client or Client()

    def streams_for_id(self, kind, identifier):
        if kind not in ('movie', 'series'):
            return []
        identifier = str(identifier or '')
        if not (EPISODE if kind == 'series' else IMDB).fullmatch(identifier):
            return []
        try:
            rows = self.client.streams(kind, identifier)
        except Exception:
            return []
        output, seen = [], set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            url = row.get('url')
            if not public_url(url):
                continue
            detail = format_detail(row.get('name'), row.get('title'))
            # Deduplica por (qualidade, áudio, codinome), como manda o
            # contrato da origem; sem detalhe, cai na URL.
            key = detail or url
            if key in seen:
                continue
            seen.add(key)
            output.append({
                'url': url,
                'title': detail,
                'behaviorHints': {'notWebReady': True},
            })
        return output
