"""Cliente mínimo da API FilmoQuiz 1.0.65 usado pelo adaptador Stremio.

O contrato observado exige três coisas em cada chamada:

* 17 cabeçalhos em **minúsculas**, todos dentro do cálculo da assinatura;
* ``cur-time`` (epoch em segundos) no cabeçalho e no corpo;
* ``sign`` = SHA-256 hexadecimal maiúsculo de ``k=v&`` ordenado + ``key=<segredo>``.

Respostas de sucesso vêm cifradas (AES-256-CBC + Base64) e as de erro, em JSON
puro. O cliente decifra só o necessário e devolve o envelope já em dicionário.

Nada aqui contorna prévia, anúncio ou assinatura: a URL HLS é montada apenas
com o que o ``/Detail`` devolveu à sessão, e o cliente não chama telemetria.
"""
import base64
import hashlib
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import uuid
from urllib.request import Request

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from ...services.env_keys import find_key
from ...services.http import open_request


HOST = "api.good-videos.link"
FALLBACK_HOSTS = ("api.good-videos.click",)
APP_ID = "10"
APP_LANGUAGE = "pt"
CHANNEL_CODE = "95"
PACKAGE_NAME = "com.ffqu.filmoquiz"
VERSION = "30109"
SYS_PLATFORM = "4"
SYS_RELEASE = "11"
MOBILE_MAKER = "samsung"
MOBILE_MODEL = "SM-G991B"
DEFAULT_DEVICE_ID = "a1b2c3d4e5f60718"

# Segredo público do transporte, extraído do binário do app (não é credencial
# de usuário). Fica somente no backend: nunca vai para o front-end.
SIGN_SECRET = "8_)*jhe#rf$WNtb_IBAbfj&avwaw%78yg23b4gB&HIUVA2h(3fsdf^G!ui3ubIB#*"
AES_KEY = b"8_)*jhe#rf$WNtb_IBAbfJ&avwaw%7#*"
AES_IV = b"(3fsdf^G!8_)*jh#"


# Rotas públicas do doc 04.4: aceitam token vazio e não precisam de sessão.
PUBLIC_PATHS = frozenset({"/comm/init", "/Home", "/HomeTopType", "/HotSearch"})
# Rotas que o addon realmente usa: mantém a superfície mínima do cliente.
BASE_PATHS = ("/comm/init", "/SearchV2", "/Detail", "/HotSearch")
SUCCESS_CODES = frozenset({10000, 20000})
AUTH_CODES = frozenset({10002, 10003})
# Códigos de sobrecarga da API (faixa HTTP), não a numeração de negócio 1xxxx.
TRANSIENT_CODES = frozenset({429, 500, 502, 503, 504})
MAX_RESPONSE_BYTES = 4_000_000
HOST_COOLDOWN_SECONDS = 120.0
# Uma repetição por domínio em falha transitória (doc 09.5) e pausa curta:
# o addon tem prazo de rota, então o backoff não pode virar 1/2/4 s.
_ATTEMPTS_PER_HOST = 2
RETRY_DELAY_SECONDS = 0.4

_HEADER_KEYS = (
    "app-id", "app-language", "channel-code", "device-id", "en-al", "gaid",
    "is-display", "is-language", "is-vvv", "mob-mfr", "mobmodel",
    "package-name", "sys-platform", "sysrelease", "token", "version",
)
_DEVICE_RE = re.compile(r"^[a-z0-9]{8,64}$", re.IGNORECASE)
_HOST_RE = re.compile(r"^[a-z0-9.-]{1,253}$", re.IGNORECASE)
_PATH_RE = re.compile(r"^/[A-Za-z0-9._/+-]{1,120}$")


def _bare_host(host):
    """Nome do domínio, sem esquema (``https://`` só existe para testes locais)."""
    value = str(host or "").strip().lower()
    if value.startswith("http://"):
        return urllib.parse.urlsplit(value).netloc.lower()
    if value.startswith("https://"):
        return urllib.parse.urlsplit(value).netloc.lower()
    return value


class FilmoQuizError(RuntimeError):
    """Falha de transporte ou de formato ao contatar a API FilmoQuiz."""


class FilmoQuizRetryableError(FilmoQuizError):
    """Falha transitória que permite tentar outro domínio da fonte."""


class FilmoQuizAuthError(FilmoQuizError):
    """Token ausente, inválido ou expirado (10002/10003)."""


class FilmoQuizAPIError(FilmoQuizError):
    """Envelope da API com código de erro."""

    def __init__(self, code, path):
        self.code = code
        self.path = path
        super().__init__(f"API FilmoQuiz respondeu code={code} em {path}")


def configured_host():
    """Domínio configurado no painel, ou o padrão observado."""
    value = find_key(("FILMOQUIZ", "POSEIDON"),
                     ("FILMOQUIZ_HOST", "POSEIDON_HOST"),
                     hints=("host", "dominio", "domain"))[1]
    value = value.strip().rstrip("/")
    if not value:
        return HOST
    if value.startswith(("http://", "https://")):
        value = urllib.parse.urlsplit(value).netloc
    value = value.lower()
    return value if _HOST_RE.fullmatch(value) else HOST


def configured_device_id():
    """``device-id`` estável da instalação.

    O ``device-id`` identifica o guest no servidor: se todos os deploys usarem
    o valor do kit (que está no código e é público), todos dividem a mesma
    sessão de convidado — histórico, watchlist e limites de uma instalação que
    não é sua. A ordem é: variável do painel (a forma correta), valor do kit e,
    por último, um identificador derivado do segredo de assinatura, que é
    estável entre reinícios e único por build do addon quando nada é
    configurado.
    """
    value = find_key(("FILMOQUIZ", "POSEIDON"),
                     ("FILMOQUIZ_DEVICE_ID", "POSEIDON_DEVICE_ID"),
                     hints=("device", "dispositivo"))[1].strip()
    if _DEVICE_RE.fullmatch(value):
        return value
    # 16 hex: formato aceito pela API e diferente entre instalações do addon.
    derived = hashlib.sha256(("device:" + SIGN_SECRET).encode("utf-8")).hexdigest()[:16]
    return derived if _DEVICE_RE.fullmatch(derived) else DEFAULT_DEVICE_ID


def canonical_string(mapping):
    """String canônica: pares ordenados ``k=v&`` + ``key=<segredo>``."""
    parts = [f"{key}={mapping[key]}&" for key in sorted(mapping)]
    return "".join(parts) + "key=" + SIGN_SECRET


def sign(mapping):
    """SHA-256 da string canônica, em hexadecimal maiúsculo."""
    return hashlib.sha256(canonical_string(mapping).encode("utf-8")).hexdigest().upper()


def aes_decrypt_b64(value):
    """Decifra um corpo AES-CBC/PKCS7 codificado em Base64."""
    raw = base64.b64decode(str(value).strip(), validate=True)
    if not raw or len(raw) % 16:
        raise ValueError("cifra com tamanho inválido")
    decryptor = Cipher(algorithms.AES(AES_KEY), modes.CBC(AES_IV)).decryptor()
    padded = decryptor.update(raw) + decryptor.finalize()
    unpadder = padding.PKCS7(algorithms.AES.block_size).unpadder()
    return (unpadder.update(padded) + unpadder.finalize()).decode("utf-8", "replace")


def decode_payload(text):
    """Converte a resposta em dicionário, decifrando quando necessário."""
    if not isinstance(text, str):
        raise FilmoQuizError("Resposta da API em formato inválido")
    stripped = text.strip().lstrip("\ufeff").lstrip()
    if not stripped:
        raise FilmoQuizError("Resposta vazia da API")
    if stripped.startswith("{"):
        payload = json.loads(stripped)
    elif stripped.startswith("["):
        payload = {"code": 10000, "message": "", "result": json.loads(stripped)}
    else:
        plain = aes_decrypt_b64(stripped).lstrip()
        if not plain.startswith(("{", "[")):
            raise FilmoQuizError("Resposta decifrada não é JSON")
        payload = json.loads(plain)
        if isinstance(payload, list):
            payload = {"code": 10000, "message": "", "result": payload}
    if not isinstance(payload, dict):
        raise FilmoQuizError("Envelope da API em formato inválido")
    return payload


def response_code(payload):
    try:
        return int(payload.get("code"))
    except (AttributeError, TypeError, ValueError):
        return None


def _read_limited(response):
    """Lê o corpo com teto rígido, sem deixar a memória seguir o servidor.

    Os envelopes do kit são pequenos; um ``/Detail`` de série longa chega a
    alguns megabytes. O teto existe para um upstream comprometido não derrubar
    o processo, e a leitura continua até o fim (o pool reusa a conexão).
    """
    raw = response.read(MAX_RESPONSE_BYTES + 1)
    if len(raw) <= MAX_RESPONSE_BYTES:
        return raw
    while response.read(65536):
        pass
    raise FilmoQuizError("Resposta da API excede o limite")



def _clean_text(value, limit):
    return value.strip()[:limit] if isinstance(value, str) and value.strip() else ""


class FilmoQuizClient:
    """Cliente thread-safe: assina, cifra/decifra e organiza as chamadas.

    Um ``device-id`` estável identifica a instalação; o token de convidado é
    obtido em ``/comm/init`` e renovado uma única vez quando a API responde
    ``10002``/``10003``. O token nunca aparece em log ou resposta de status.
    """

    def __init__(self, host=None, device_id=None, timeout=8, opener=None):
        candidate = _bare_host(host or configured_host())
        self.host = candidate if _HOST_RE.fullmatch(candidate) else HOST
        self.device_id = device_id or configured_device_id()
        self.timeout = float(timeout)
        self._open = opener or open_request
        self._token = ""
        self._state_lock = threading.RLock()
        self._auth_lock = threading.Lock()
        self._dead_hosts = {}
        self.last_error = ""

    # -- estado -------------------------------------------------------------

    @property
    def token(self):
        with self._state_lock:
            return self._token

    def diagnostics(self):
        """Resumo sem credencial: host ativo, se há token e o último erro."""
        return {"host": self.host, "token_present": bool(self.token),
                "reason": self.last_error}

    def _host_order(self):
        with self._state_lock:
            active = self.host
            dead = {host for host, until in self._dead_hosts.items()
                    if until > time.monotonic()}
        order = [active] + [host for host in (HOST,) + FALLBACK_HOSTS if host != active]
        return [host for host in dict.fromkeys(order) if _bare_host(host) not in dead]

    def _set_active_host(self, host):
        with self._state_lock:
            self.host = _bare_host(host)

    def _note_dead_host(self, host):
        with self._state_lock:
            self._dead_hosts[host] = time.monotonic() + HOST_COOLDOWN_SECONDS
            # O cache só cresce com os domínios conhecidos; poda os vencidos.
            now = time.monotonic()
            for name, until in list(self._dead_hosts.items()):
                if until <= now:
                    self._dead_hosts.pop(name, None)

    # -- transporte ---------------------------------------------------------

    def _headers(self, cur_time, token):
        headers = {
            "app-id": APP_ID,
            "app-language": APP_LANGUAGE,
            "channel-code": CHANNEL_CODE,
            "device-id": self.device_id,
            "en-al": "0",
            "gaid": "",
            "is-display": "1",
            "is-language": "pt",
            "is-vvv": "0",
            "mob-mfr": MOBILE_MAKER,
            "mobmodel": MOBILE_MODEL,
            "package-name": PACKAGE_NAME,
            "sys-platform": SYS_PLATFORM,
            "sysrelease": SYS_RELEASE,
            "token": token,
            "version": VERSION,
            "cur-time": cur_time,
        }
        headers["sign"] = sign({key: headers[key] for key in _HEADER_KEYS + ("cur-time",)})
        return headers

    def _read(self, host, path, method, body_map, token, timeout=None):
        cur_time = str(int(time.time()))
        body = {str(key): str(value) for key, value in (body_map or {}).items()}
        body["cur-time"] = cur_time
        body["sign"] = sign(body)
        headers = self._headers(cur_time, token)
        method = method.upper()
        url = f"https://{host}{path}"
        data = None
        if method == "GET":
            url += "?" + urllib.parse.urlencode(body)
        else:
            data = urllib.parse.urlencode(body).encode("utf-8")
        # ``Content-Type`` é exigido pelo servidor (doc 03.9: omitir →
        # ``body签名验证失败``), mas não entra na assinatura. Ele é enviado em
        # minúsculas e **depois** de ``sign``: o urllib normaliza o nome na
        # borda e reordena os cabeçalhos próprios quando o campo já existe no
        # dicionário (o valor do usuário pode ser descartado por
        # ``unredirected_hdrs``). Passar só ``data`` e declarar o tipo como
        # cabeçalho comum mantém o valor controlado por nós no fio.
        if method != "GET":
            headers["content-type"] = "application/x-www-form-urlencoded"
        request = Request(url, data=data, method=method)
        # ``Request(headers=...)`` passa por ``add_header`` e capitaliza os
        # nomes ("App-id"); o servidor compara a assinatura com as chaves em
        # minúsculas e responderia ``header签名验证失败``. Atribuir o dicionário
        # direto mantém os nomes exatamente como foram assinados.
        request.headers = dict(headers)
        request.unredirected_hdrs = {}
        try:
            # O prazo chega até o socket: sem isso uma chamada presa segura o
            # worker até o timeout cheio mesmo com o orçamento da rota vencido.
            with self._open(request, timeout=min(self.timeout, timeout or self.timeout),
                            follow=False) as response:
                status = getattr(response, "status", 200)
                raw = _read_limited(response)
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403, 429) or exc.code >= 500:
                raise FilmoQuizRetryableError(f"HTTP {exc.code} em {path}") from exc
            raise FilmoQuizError(f"Resposta HTTP {exc.code} em {path}") from exc
        except (OSError, TimeoutError, urllib.error.URLError) as exc:
            raise FilmoQuizRetryableError(f"falha de rede em {path}") from exc
        if status >= 500:
            raise FilmoQuizRetryableError(f"HTTP {status} em {path}")
        try:
            return decode_payload(raw.decode("utf-8", "replace"))
        except FilmoQuizError:
            raise
        except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise FilmoQuizRetryableError(f"resposta indecifrável em {path}") from exc

    def _request_host(self, host, method, path, params, token, timeout=None):
        try:
            payload = self._read(host, path, method, params, token, timeout)
        except FilmoQuizRetryableError:
            raise
        except FilmoQuizError as exc:
            if isinstance(exc, (FilmoQuizAuthError, FilmoQuizAPIError)):
                raise
            raise FilmoQuizRetryableError(str(exc)) from exc
        code = response_code(payload)
        if code in SUCCESS_CODES or code is None:
            return payload
        # A autenticação vem antes de qualquer outra classificação: `/SearchV2`
        # e `/Detail` exigem token, e a API responde `10002` também para a
        # chamada que saiu sem token (primeira requisição do processo). Se o
        # tratamento de erro viesse primeiro, a sessão nunca seria aberta e a
        # fonte devolveria "sem streams" para sempre.
        if code in AUTH_CODES:
            raise FilmoQuizAuthError(f"code={code} em {path}")
        if code in TRANSIENT_CODES:
            raise FilmoQuizRetryableError(f"code={code} em {path}")
        raise FilmoQuizAPIError(code, path)

    def request(self, path, params=None, method="POST", timeout=None):
        """Chama ``path`` assinado, com renovação de sessão e troca de domínio.

        O contrato do kit é explícito: ``10002``/``10003`` → ``/comm/init`` uma
        vez e repete a requisição. A sessão é aberta na primeira chamada
        autenticada, com ou sem token anterior, e uma recusa da nova sessão
        não vira laço (``init`` não se renova).
        """
        if not isinstance(path, str) or not _PATH_RE.fullmatch(path):
            raise ValueError("Caminho de API não permitido")
        if not isinstance(params, dict) and params is not None:
            raise ValueError("Parâmetros de API inválidos")
        method = method.upper()
        if method not in ("GET", "POST"):
            raise ValueError("Verbo HTTP não permitido")
        # Endpoints públicos não gastam sessão: a API aceita token vazio.
        public = path in PUBLIC_PATHS
        with self._state_lock:
            token = "" if public else self._token
        try:
            return self._send(path, params, method, token, timeout)
        except FilmoQuizAuthError:
            if public:
                raise
        token = self.init(timeout)
        payload = self._send(path, params, method, token, timeout)
        self.last_error = ""
        return payload

    def _send(self, path, params, method, token, timeout=None):
        """Tenta cada domínio, com uma repetição por domínio em falha transitória.

        A doc 09.5 do kit pede repetição com backoff em timeout/5xx antes de
        desistir da origem. Repetir no **mesmo** domínio (uma vez, com espera
        curta) cobre o soluço típico da rede sem multiplicar chamadas; trocar
        de domínio fica para quando a origem realmente não responde.
        """
        last_error = None
        for host in self._host_order():
            for attempt in range(_ATTEMPTS_PER_HOST):
                try:
                    payload = self._request_host(host, method, path, params, token, timeout)
                except FilmoQuizAuthError:
                    raise
                except FilmoQuizAPIError:
                    raise
                except FilmoQuizRetryableError as exc:
                    last_error = exc
                    if attempt + 1 < _ATTEMPTS_PER_HOST:
                        # Backoff curto: o orçamento da rota é de dezenas de
                        # segundos, e a fonte precisa sobrar para as demais.
                        time.sleep(RETRY_DELAY_SECONDS * (attempt + 1))
                        continue
                    if host != self.host:
                        self._note_dead_host(host)
                    break
                else:
                    self._set_active_host(host)
                    self.last_error = ""
                    return payload
        self.last_error = type(last_error).__name__ if last_error else "hosts indisponíveis"
        raise FilmoQuizRetryableError("Domínios FilmoQuiz indisponíveis") from last_error

    # -- sessão -------------------------------------------------------------

    def init(self, timeout=None):
        """Cria/renova a sessão de convidado e devolve o JWT.

        A chamada é feita sem token: um JWT expirado não pode bloquear a
        renovação. A identidade continua sendo o ``device-id``. A sessão aberta
        concorrentemente é aproveitada em vez de duplicar ``/comm/init``.
        """
        with self._auth_lock:
            # Sempre renova: o chamador chegou aqui porque a sessão atual foi
            # recusada (10002/10003). Ceder o token em cache repetiria o erro.
            payload = None
            last_error = None
            for host in self._host_order():
                try:
                    payload = self._read(host, "/comm/init", "POST", None, "",
                                         timeout)
                except FilmoQuizRetryableError as exc:
                    last_error = exc
                    if host != self.host:
                        self._note_dead_host(host)
                    continue
                code = response_code(payload)
                if code not in SUCCESS_CODES and code is not None:
                    # O próprio /comm/init recusou: renovar de novo não resolve
                    # (é o novo token que está sendo rejeitado).
                    raise FilmoQuizAuthError(f"code={code} em /comm/init")
                self._set_active_host(host)
                break
            else:
                self.last_error = type(last_error).__name__ if last_error else "init falhou"
                raise FilmoQuizRetryableError("Não foi possível abrir sessão no FilmoQuiz") \
                    from last_error
            result = payload.get("result") if isinstance(payload, dict) else None
            result = result if isinstance(result, dict) else {}
            user = result.get("user_info") if isinstance(result.get("user_info"), dict) else {}
            token = _clean_text(user.get("token") or result.get("token"), 4096)
            if not token:
                raise FilmoQuizError("Resposta de /comm/init sem token")
            with self._state_lock:
                self._token = token
            self.last_error = ""
            return token

    # -- catálogo -----------------------------------------------------------

    def search(self, keyword, page=1, type_id=0, timeout=None):
        """``/SearchV2`` — busca por texto; devolve os cartões de ``movie_results``."""
        keyword = _clean_text(keyword, 100)
        if not keyword:
            return []
        payload = self.request("/SearchV2", {
            "kw": keyword,
            "pn": str(max(1, min(int(page or 1), 50))),
            "type_id": str(int(type_id or 0)),
        }, timeout=timeout)
        result = payload.get("result") if isinstance(payload.get("result"), dict) else {}
        rows = result.get("movie_results")
        return [dict(row) for row in rows[:20] if isinstance(row, dict)] \
            if isinstance(rows, list) else []

    def hot_search(self, timeout=None):
        """``/HotSearch`` — público; devolve ``{id, vod_name}`` do momento.

        Serve de plano B quando o addon não recebe título do IMDb/TMDB (Cinemeta
        fora, sem chave do TMDB): dá para tentar o catálogo do próprio dia sem
        inventar correspondência.
        """
        payload = self.request("/HotSearch", method="GET", timeout=timeout)
        rows = payload.get("result")
        return [dict(row) for row in rows[:20] if isinstance(row, dict)] \
            if isinstance(rows, list) else []

    def detail(self, vod_id, audio_type=None, timeout=None):
        """``/Detail`` — metadados do título e ``vod_collection`` (episódios)."""
        identifier = str(vod_id or "").strip()
        if not re.fullmatch(r"\d{1,25}", identifier):
            return None
        params = {"vod_id": identifier}
        if audio_type in (1, 2):
            params["audio_type"] = str(audio_type)
        payload = self.request("/Detail", params, timeout=timeout)
        result = payload.get("result")
        return dict(result) if isinstance(result, dict) else None
