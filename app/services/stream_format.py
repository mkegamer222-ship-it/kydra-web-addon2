"""Apresentação uniforme dos streams retornados pelas fontes."""
import re
from urllib.parse import parse_qsl, urlencode as _urlencode, urlsplit as _urlsplit

DISCORD_URL = 'https://discord.gg/yZqpxb8X3J'
_TORRENT_HASH = re.compile(r'^[a-f0-9]{40}$', re.IGNORECASE)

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


# Identificadores da fonte não são qualidade e não devem aparecer no detalhe.
_ORIGINAL_BRAND = re.compile(r'(?<!\w)fastcine(?:\s+gr[aá]tis)?(?:\s*\(\s*ssmedia\s*\))?(?!\w)|\(\s*ssmedia\s*\)', re.IGNORECASE)
_QUALITY_LABEL = re.compile(
    r'(?<!\w)(?:4320p?|2160p?|1440p?|1080p?|720p?|576p?|480p?|8k|4k|2k|full\s*hd|fhd|hd|hq|sd)(?!\w)',
    re.IGNORECASE,
)


def quality_label(text):
    """Retorna o melhor rótulo explícito, sem interpretar marca como qualidade."""
    labels = _QUALITY_LABEL.findall(str(text or ''))
    return max(labels, key=_quality_rank) if labels else ''


def clean_detail(text):
    """Remove a marca conhecida sem eliminar idioma ou qualidade reais."""
    text = _ORIGINAL_BRAND.sub('', str(text or ''))
    text = re.sub(r'·\s*·', '·', text)
    lines = [line.strip(' \t·|,:;-/') for line in text.splitlines()]
    return '\n'.join(line for line in lines if line).strip(' \t·|,:;-/')


def support_stream(source_name=None):
    """Entrada de apoio exibida logo abaixo da reprodução.

    Usa ``externalUrl`` (e nunca ``url``): o protocolo trata ``url`` como
    vídeo e os clientes tentam dar play; ``externalUrl`` é o ponteiro de
    "abrir no navegador" — no stremio-core o enum é `untagged` com ``Url``
    primeiro, então ter os dois faria o ``externalUrl`` ser ignorado.

    ``source_name`` é o alias da fonte dona da lista, para o item de apoio não
    parecer um stream dela.
    """
    return {
        'name': f'💛 Apoie o projeto · {source_name}' if source_name else '💛 Apoie o projeto',
        'title': '❤️ Apoie o projeto\n💬 Entre no nosso Discord',
        'externalUrl': DISCORD_URL,
    }


_SUBTITLE_WORD = re.compile(
    r'\b(?:legendad[oa]s?|legendas?|legendagem|subbed|subtitled|subtitle|subtitles|'
    r'with\s+subtitles?|closed\s+captions?)\b',
    re.IGNORECASE,
)
# Abreviações são ambíguas em texto corrido ("The Sub Shop" não é legenda),
# então só contam como rótulo quando delimitadas por separador forte
# ([SUB], filme-LEG, 1080p · SUB) ou, com espaço antes, no fim do título
# ("Filme SUB"). Espaço dos dois lados só vale no fim: ali é rótulo, não palavra.
_TAG_EDGE = r'[\[\]{}()·,:/\\_.\-|]'
_TAG_FOLLOWS = r'(?=$|' + _TAG_EDGE + r'|\s)'
_TAG_ENDS = r'(?=\s*$|' + _TAG_EDGE + r')'


def _tag_pattern(*labels):
    words = '|'.join(labels)
    return re.compile(
        rf'(?:(?:^|{_TAG_EDGE})(?:{words}){_TAG_FOLLOWS}|\s(?:{words}){_TAG_ENDS})',
        re.IGNORECASE,
    )


_SUBTITLE_TAG = _tag_pattern('LEG', 'SUB', 'CC')
_DUBBED_WORD = re.compile(
    r'\b(?:dublad[oa]s?|dublagem|dubbed|dubbed\s+audio|audio\s+in\s+portuguese|'
    r'áudio\s+(?:em\s+)?portugu[eê]s)\b',
    re.IGNORECASE,
)
_DUBBED_TAG = _tag_pattern('DUB', 'DUBL')


def _is_dubbed(text):
    text = str(text or '')
    return bool(_DUBBED_WORD.search(text) or _DUBBED_TAG.search(text))


def _is_subtitled(text):
    """Reconhece indicações completas e abreviações claramente usadas como tags."""
    text = str(text or '')
    return bool(_SUBTITLE_WORD.search(text) or _SUBTITLE_TAG.search(text))


def _stream_has_dubbed_audio(stream):
    """Detecta dublagem por rótulo, faixa de áudio explícita ou nome de arquivo."""
    text_fields = [stream.get(key) for key in ('title', 'name', 'description')]
    url = str(stream.get('url') or '').split('?', 1)[0].rsplit('/', 1)[-1]
    if any(_is_dubbed(value) for value in text_fields) or _is_dubbed(url):
        return True
    for key in ('audio', 'audios', 'audio_track', 'audioTrack', 'audio_label', 'audioLabel'):
        value = stream.get(key)
        values = value if isinstance(value, (list, tuple)) else [value]
        for entry in values:
            if isinstance(entry, dict):
                entry = ' '.join(str(entry.get(field) or '') for field in ('label', 'name', 'language'))
            if _is_dubbed(entry):
                return True
    return False


def _stream_has_subtitles(stream):
    """Verifica texto e campos estruturados sem interpretar um URL inteiro como texto."""
    for key in ('subtitles', 'subtitle', 'subtitle_language', 'subtitleLanguage',
                'subtitle_label', 'subtitleLabel', 'caption', 'captions'):
        value = stream.get(key)
        if value is True:
            return True
        if isinstance(value, (list, tuple, dict)) and value:
            return True
        if isinstance(value, str) and value.strip().lower() not in ('', 'false', 'none', 'no', '0'):
            return True
    text_fields = [stream.get(key) for key in ('title', 'name', 'description')]
    # Algumas fontes colocam LEG/SUB no nome do arquivo, não no rótulo.
    url = str(stream.get('url') or '').split('?', 1)[0].rsplit('/', 1)[-1]
    return any(_is_subtitled(value) for value in text_fields) or _is_subtitled(url)


def _audio_rank(title):
    """0 = dublado, 1 = sem indicação, 2 = legendado."""
    text = str(title or '')
    if _is_subtitled(text):
        return 2
    if _is_dubbed(text):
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
    """Ordena streams por qualidade e desempata pelo áudio.

    Qualidade desconhecida fica depois das conhecidas. Na mesma qualidade,
    dublado vem antes de neutro e legendado; empates mantêm a ordem original.
    """
    return sorted(
        streams,
        key=lambda item: (
            -_quality_rank(str(item.get('title') or '')),
            _audio_rank(str(item.get('title') or '')),
        ),
    )


def with_support(streams, source_name=None):
    """Insere a entrada de apoio na lista final (se não vazia).

    Chamado uma única vez por resposta, depois que todos os lotes de fontes
    foram fundidos — o primeiro item é sempre um stream real e a entrada de
    apoio vem em seguida, uma única vez.
    """
    if streams:
        streams.insert(1, support_stream(source_name))
    return streams


# Parâmetros que carregam autorização de mídia: nunca vão para log.
_CREDENTIAL_PARAMS = frozenset({
    'token', 'mediatoken', 'access_token', 'auth', 'apikey', 'api_key',
    'password', 'pass', 'senha', 'user', 'username', 'sig', 'signature', 'key',
    'expires', 'exp',
})


def redact_url(value):
    """URL sem credenciais: usuário/senha e parâmetros sensíveis viram ``…``."""
    if not isinstance(value, str) or not value:
        return ''
    try:
        parts = _urlsplit(value)
    except ValueError:
        return ''
    # Só http(s) interessa em diagnóstico: qualquer outro esquema (ou texto
    # solto) não deve aparecer no log.
    if parts.scheme not in ('http', 'https') or not parts.netloc:
        return ''
    netloc = parts.netloc.rsplit('@', 1)[-1]
    query = parts.query
    if query:
        try:
            pairs = parse_qsl(query, keep_blank_values=True)
            query = _urlencode([(name, '…' if name.lower().replace('-', '_') in _CREDENTIAL_PARAMS
                                 else item) for name, item in pairs], safe='…')
        except ValueError:
            query = ''
    try:
        return parts._replace(netloc=netloc, query=query, fragment='').geturl()
    except ValueError:
        return ''


def diagnostic_url(url, reason, detail=''):
    """Linha de diagnóstico com host, caminho e motivo — sem token."""
    safe = redact_url(url)
    host = _urlsplit(safe).netloc if safe else ''
    path = _urlsplit(safe).path if safe else ''
    text = f'{reason}: {host}{path}'.rstrip(': ')
    return f'{text} ({detail})' if detail else text


def _protocol_subtitles(value):
    """Faixas ``[{id,url,lang}]`` no formato do protocolo, sem duplicar."""
    rows = []
    seen = set()
    for entry in value if isinstance(value, (list, tuple)) else ():
        if not isinstance(entry, dict):
            continue
        url = entry.get('url')
        if not isinstance(url, str) or not url.startswith(('http://', 'https://')):
            continue
        lang = str(entry.get('lang') or entry.get('language') or '').strip()
        identifier = str(entry.get('id') or '').strip()
        key = (url, lang)
        if key in seen:
            continue
        seen.add(key)
        rows.append({'id': (identifier or f'sub{len(rows)}')[:64],
                     'url': url[:4096], 'lang': (lang or 'pt')[:16]})
    return rows


def format_streams(streams, source_name=None):
    result = []
    for stream in streams:
        if not isinstance(stream, dict):
            continue
        item = dict(stream)
        raw_hash = item.get('infoHash')
        torrent_hash = (raw_hash.strip().lower() if isinstance(raw_hash, str)
                        and _TORRENT_HASH.fullmatch(raw_hash.strip()) else '')
        has_url = isinstance(item.get('url'), str) and bool(item['url'].strip())
        if not has_url and not torrent_hash:
            continue
        if torrent_hash:
            item['infoHash'] = torrent_hash
            file_idx = item.get('fileIdx')
            if (isinstance(file_idx, bool) or not isinstance(file_idx, int) or file_idx < 0):
                item.pop('fileIdx', None)
            sources = item.get('sources')
            if isinstance(sources, (list, tuple)):
                safe_sources = [value.strip() for value in sources
                                if isinstance(value, str) and len(value) <= 2048
                                and value.strip().startswith(('tracker:udp://', 'tracker:http://', 'dht:'))]
                if safe_sources:
                    item['sources'] = safe_sources[:20]
                else:
                    item.pop('sources', None)
            else:
                item.pop('sources', None)
        else:
            item.pop('infoHash', None)
            item.pop('fileIdx', None)
            item.pop('sources', None)
        detail = clean_detail(item.get('title')) or 'Qualidade não informada'
        # Algumas fontes identificam a faixa apenas como LEG/SUB ou por nome;
        # preserve o texto original, mas normalize a indicação para o cliente.
        if (_stream_has_subtitles(item)
                and not re.search(r'\blegendad[oa]s?\b', detail, re.IGNORECASE)):
            detail = f'{detail} · Legendado'
        if (_stream_has_dubbed_audio(item)
                and not re.search(r'\bdublad[oa]s?\b', detail, re.IGNORECASE)):
            detail = f'{detail} · Dublado'
        item['name'] = f'🎬 Kydra Web · {source_name}' if source_name else '🎬 Kydra Web'
        item['title'] = f'✨ A melhor addon\n📺 {detail}'
        tracks = _protocol_subtitles(item.get('subtitles'))
        if tracks:
            item['subtitles'] = tracks
        else:
            item.pop('subtitles', None)
        result.append(item)
    return result
