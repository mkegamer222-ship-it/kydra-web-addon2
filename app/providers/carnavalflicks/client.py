"""Cliente mínimo da API CarnavalFlicks 2.1.3 usado pelo adaptador Stremio."""
import base64
import json
import re
import threading
import time
import urllib.error
import uuid
from urllib.parse import urlencode
from urllib.request import Request

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from...services.env_keys import find_key
from...services.http import open_request


HOSTS = (
    "https://api.hcxoc.com",
    "https://api.blxoc.com",
    "https://api.fbzow.com",
    "https://api.hlufk.com",
    "https://api.fklou.com",
    "https://api.tkwow.com",
)
PACKAGE_NAME = "com.extremelyexcited.carnavalflicks"
CHANNEL = "BRGoogle9"
APP_MARKET = "Google"
VERSION = "2.1.3"
PLAYBACK_RESOLUTION = "3"  # Prioriza FHD; o endpoint de playback confirma a liberação da sessão.
PLAYBACK_FALLBACK_RESOLUTION = "2"  # HD 720p, mantido como opção gratuita.
PLAYBACK_RESOLUTIONS = (PLAYBACK_RESOLUTION, PLAYBACK_FALLBACK_RESOLUTION)
DEFAULT_LANGUAGE_ID = "1024"  # Português, usado quando o detalhe não informa faixas.
SECURITY_KEY_PATH = "v0.1/system/getSecurityKey/1"
SEARCH_PATH = "film-api/v2.1.2/movie/searchByKeyword"
DETAIL_PATH = "film-api/v2.1.2/movie"
PLAYBACK_PATH = "film-api/v2.0.7/movie/getVideo2"
SECURITY_KEY_TTL = 600
MAX_RESPONSE_BYTES = 4_000_000
MAX_HOST_ATTEMPTS = 2

# Segredo nativo público do cliente do app (6 bytes); não é uma credencial de usuário.
_NATIVE_SECRET = b"T!BgJB"
# SHA-1 do certificado do app; getVideo2 exige o campo, mas não uma conta logada.
APK_SIGN_KEY = "EF065B5FAE726B732BD8FEF18DDEBCEAB865583F"


class CarnavalError(RuntimeError):
    """Falha de transporte ou formato ao contatar a API CarnavalFlicks."""


class CarnavalRetryableError(CarnavalError):
    """Falha transitória que permite tentar outro domínio da própria fonte."""


class CarnavalAPIError(CarnavalError):
    """Envelope da API com código de erro."""

    def __init__(self, code, path):
        self.code = code
        self.path = path
        super().__init__(f"API CarnavalFlicks respondeu code={code} em {path}")


def _response_code(payload):
    try:
        return int(payload.get("code"))
    except (AttributeError, TypeError, ValueError):
        return None


def _derive_aes_key(security_key):
    if not isinstance(security_key, str) or not security_key:
        raise CarnavalError("securityKey inválida")
    try:
        key = base64.b64decode(security_key, validate=True) + _NATIVE_SECRET
    except (ValueError, TypeError) as exc:
        raise CarnavalError("securityKey inválida") from exc
    if len(key) != 16:
        raise CarnavalError("securityKey com tamanho inválido")
    return key


def decrypt_response(raw, security_key):
    """Decifra o JSON AES-128-CBC da API ou aceita respostas JSON em claro."""
    if not isinstance(raw, (bytes, bytearray)):
        raise CarnavalError("Resposta da API em formato inválido")
    stripped = bytes(raw).strip()
    if not stripped:
        raise CarnavalError("Resposta vazia da API")
    try:
        if stripped.startswith(b"{"):
            payload = json.loads(stripped.decode("utf-8-sig"))
        else:
            key = _derive_aes_key(security_key)
            ciphertext = base64.b64decode(stripped, validate=True)
            decryptor = Cipher(algorithms.AES(key), modes.CBC(key)).decryptor()
            padded = decryptor.update(ciphertext) + decryptor.finalize()
            unpadder = padding.PKCS7(algorithms.AES.block_size).unpadder()
            plaintext = unpadder.update(padded) + unpadder.finalize()
            payload = json.loads(plaintext.decode("utf-8-sig"))
    except CarnavalError:
        raise
    except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CarnavalError("Não foi possível decifrar a resposta da API") from exc
    if not isinstance(payload, dict):
        raise CarnavalError("Envelope da API em formato inválido")
    return payload


class CarnavalClient:
    """Cliente thread-safe com chave de sessão curta e fallback entre domínios."""

    def __init__(self, host=None, timeout=5, lang="en-US", opener=None):
        if host is not None and host not in HOSTS:
            raise ValueError("Domínio CarnavalFlicks não permitido")
        self.host = host or HOSTS[0]
        self.timeout = timeout
        self.lang = lang
        self._open = opener or open_request
        self._security_keys = {}
        self._pinned_seen = ''
        self._state_lock = threading.RLock()

    @staticmethod
    def _url(host, path, query=None):
        url = f"{host}/{path.lstrip('/')}"
        query_string = urlencode(query or {}, doseq=True)
        return f"{url}?{query_string}" if query_string else url

    def _read_bytes(self, host, path, method="GET", query=None, body=None, headers=None):
        request = Request(
            self._url(host, path, query), data=body, method=method,
            headers=headers or {"User-Agent": "okhttp/4.12.0", "Accept": "*/*"},
        )
        try:
            with self._open(request, timeout=self.timeout) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as exc:
            if exc.code >= 500:
                raise CarnavalRetryableError("Falha transitória na API CarnavalFlicks") from exc
            raise CarnavalError("Resposta HTTP rejeitada pela API CarnavalFlicks") from exc
        except (OSError, TimeoutError, urllib.error.URLError) as exc:
            raise CarnavalRetryableError("Falha de rede na API CarnavalFlicks") from exc
        if len(raw) > MAX_RESPONSE_BYTES:
            raise CarnavalError("Resposta da API CarnavalFlicks excede o limite")
        return raw

    def _get_security_key(self, host, refresh=False):
        # securityKey publica do painel: tem precedencia sobre a requisicao
        # remota, que so acontece quando nao ha valor configurado (ou ele nao
        # decifra, caso em que e ignorado).
        pinned = self._pinned_security_key()
        if pinned:
            return pinned
        now = time.monotonic()
        with self._state_lock:
            cached = self._security_keys.get(host)
            if not refresh and cached and now - cached[1] < SECURITY_KEY_TTL:
                return cached[0]

            headers = {"User-Agent": "okhttp/4.12.0", "Accept": "*/*"}
            raw = self._read_bytes(host, SECURITY_KEY_PATH, headers=headers)
            try:
                payload = json.loads(raw.decode("utf-8-sig"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise CarnavalRetryableError("Resposta de securityKey inválida") from exc
            if not isinstance(payload, dict):
                raise CarnavalRetryableError("Resposta de securityKey inválida")
            code = _response_code(payload)
            if code not in (None, 0, 200):
                if code >= 500:
                    raise CarnavalRetryableError("Falha transitória ao obter securityKey")
                raise CarnavalAPIError(code, SECURITY_KEY_PATH)
            security_key = payload.get("data")
            try:
                _derive_aes_key(security_key)
            except CarnavalError as exc:
                raise CarnavalRetryableError("securityKey CarnavalFlicks inválida") from exc
            self._security_keys[host] = (security_key, time.monotonic())
            return security_key

    def _pinned_security_key(self):
        """securityKey configurada no ambiente, ou ``''`` quando não há."""
        value = find_key(('CARNAVAL', 'ATENA', 'FLICKS'),
                         ('CARNAVAL_SECURITY_KEY', 'CARNAVALFLICKS_SECURITY_KEY'))[1]
        if not value or not self._pinned_usable(value):
            return ''
        if value != self._pinned_seen:
            self._pinned_seen = value
            with self._state_lock:
                # Trocar o valor configurado invalida o cache em memória.
                self._security_keys.clear()
        return value

    @staticmethod
    def _pinned_usable(value):
        try:
            return len(_derive_aes_key(value)) == 16
        except CarnavalError:
            return False

    def _host_order(self):
        with self._state_lock:
            active = self.host
        return (active,) + tuple(host for host in HOSTS if host != active)

    def _request_host(self, host, method, path, query, body):
        security_key = self._get_security_key(host)
        merged_query = {
            "clientType": "1",
            "packageName": PACKAGE_NAME,
            "channel": CHANNEL,
            "lang": self.lang,
        }
        merged_query.update(query or {})
        headers = {
            "User-Agent": "okhttp/4.12.0",
            "Accept": "*/*",
            "clientType": "1",
            "version": VERSION,
            "channel": CHANNEL,
        }
        body_bytes = None
        if method == "POST":
            body_bytes = json.dumps(body or {}, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json"

        for attempt in range(2):
            if attempt:
                security_key = self._get_security_key(host, refresh=True)
            request_headers = dict(headers)
            if method == "POST":
                request_headers["timestamp"] = str(int(time.time() * 1000))
                request_headers["nonce"] = uuid.uuid4().hex
            raw = self._read_bytes(host, path, method, merged_query, body_bytes, request_headers)
            try:
                payload = decrypt_response(raw, security_key)
            except CarnavalError:
                if attempt == 0:
                    continue
                raise CarnavalRetryableError("Resposta indecifrável da API CarnavalFlicks")
            code = _response_code(payload)
            if code == 401 and attempt == 0:
                continue
            if code is not None and code >= 500:
                raise CarnavalRetryableError("Falha transitória da API CarnavalFlicks")
            if code not in (None, 0, 200):
                raise CarnavalAPIError(code, path)
            return payload
        raise CarnavalRetryableError("Chave da API CarnavalFlicks recusada")

    def request(self, method, path, query=None, body=None):
        method = method.upper()
        if method not in ("GET", "POST"):
            raise ValueError("Verbo HTTP não permitido")
        last_error = None
        for host in self._host_order()[:MAX_HOST_ATTEMPTS]:
            try:
                payload = self._request_host(host, method, path, query, body)
            except CarnavalAPIError:
                raise
            except CarnavalRetryableError as exc:
                last_error = exc
                continue
            with self._state_lock:
                self.host = host
            return payload
        raise CarnavalRetryableError("Domínios CarnavalFlicks indisponíveis") from last_error

    def warmup(self):
        """Obtém a securityKey sem abrir sessão de usuário."""
        self._get_security_key(self.host)

    def search_items(self, keyword, count=20):
        if not isinstance(keyword, str) or not keyword.strip():
            return []
        try:
            size = max(1, min(int(count), 50))
        except (TypeError, ValueError):
            size = 20
        payload = self.request("GET", SEARCH_PATH, query={
            "keyword": keyword.strip()[:100],
            "page": "1",
            "size": str(size),
            "mode": "0",
            "rating": "0",
            "secure": "0",
            "contentLang": self.lang,
            "appMarket": APP_MARKET,
        })
        data = payload.get("data")
        if isinstance(data, list):
            rows = data
        elif isinstance(data, dict):
            rows = next((data.get(key) for key in ("rows", "movies", "list", "records", "items", "results")
                         if isinstance(data.get(key), list)), [])
        else:
            rows = []
        return [dict(row) for row in rows[:size] if isinstance(row, dict)]

    def detail_info(self, movie_id):
        identifier = str(movie_id or "")
        if not re.fullmatch(r"\d{1,25}", identifier):
            return None
        payload = self.request("GET", DETAIL_PATH, query={
            "movieId": identifier,
            "mode": "0",
            "contentLang": self.lang,
            "appMarket": APP_MARKET,
        })
        data = payload.get("data")
        return dict(data) if isinstance(data, dict) else None

    def playback_info(self, movie_id, episode_id, language_id=DEFAULT_LANGUAGE_ID,
                      resolution=PLAYBACK_RESOLUTION):
        movie = str(movie_id or "")
        episode = str(episode_id or "")
        if not re.fullmatch(r"\d{1,25}", movie) or not re.fullmatch(r"\d{1,25}", episode):
            raise ValueError("IDs de reprodução inválidos")
        resolution = str(resolution or PLAYBACK_RESOLUTION)
        if resolution not in PLAYBACK_RESOLUTIONS:
            raise ValueError("Resolução de reprodução inválida")
        language = str(language_id or DEFAULT_LANGUAGE_ID)
        if not re.fullmatch(r"\d{1,8}", language):
            language = DEFAULT_LANGUAGE_ID
        body = {
            "clientType": "1",
            "episodeId": episode,
            "movieId": movie,
            "resolution": resolution,
            "languageId": language,
            "mode": "0",
            "appMarket": APP_MARKET,
            "woolUser": "false",
            "isNewUser": "false",
            "useVipCdn": "false",
            "androidVersion": "13",
            "networkType": "WIFI",
            "packageName": PACKAGE_NAME,
            "apkSignKey": APK_SIGN_KEY,
        }
        return self.request("POST", PLAYBACK_PATH, body=body)
