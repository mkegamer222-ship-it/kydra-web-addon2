"""Cliente mínimo do protocolo da fonte, limitado a busca, detalhes e reprodução."""
import base64
import json
import secrets
import threading
import time
from functools import partial
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.padding import PKCS7

from ...services.http import open_request

HOSTS = (
    'https://api.hcxoc.com', 'https://api.blxoc.com', 'https://api.fbzow.com',
    'https://api.hlufk.com', 'https://api.fklou.com', 'https://api.tkwow.com',
)
PACKAGE = 'com.extremelyexcited.carnavalflicks'
CHANNEL = 'BRGoogle9'
MAX_RESPONSE = 2_000_000
TIMEOUT = 3


def _read(response):
    data = response.read(MAX_RESPONSE + 1)
    if len(data) > MAX_RESPONSE:
        raise ValueError('Resposta da fonte muito grande')
    return data


def _decode(data, key):
    data = data.strip()
    if data.startswith((b'{', b'[')):
        return json.loads(data)
    ciphertext = base64.b64decode(data, validate=True)
    cipher = Cipher(algorithms.AES(key), modes.CBC(key)).decryptor()
    padded = cipher.update(ciphertext) + cipher.finalize()
    unpadder = PKCS7(128).unpadder()
    return json.loads(unpadder.update(padded) + unpadder.finalize())


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Client:
    def __init__(self, opener=None, clock=time.monotonic):
        # Nunca seguir redirecionamentos da API para endereços arbitrários;
        # o pool reaproveita conexões TCP/TLS entre chamadas do mesmo host.
        self._open = opener or partial(open_request, follow=False)
        self._clock = clock
        self._lock = threading.RLock()
        self._host = None
        self._key = None
        self._expires = 0
        self._retry_at = 0

    @property
    def origin(self):
        return self._host

    def _initialize(self, force=False):
        with self._lock:
            now = self._clock()
            if not force and self._key and now < self._expires:
                return
            if now < self._retry_at:
                raise RuntimeError('Fonte temporariamente indisponível')
            # Limita o custo de indisponibilidade e evita repetir descoberta a cada consulta.
            self._retry_at = now + 30
            for host in HOSTS:
                try:
                    request = Request(host + '/v0.1/system/getSecurityKey/1',
                                      headers={'User-Agent': 'okhttp/4.12.0', 'Accept': 'application/json'})
                    with self._open(request, timeout=TIMEOUT) as response:
                        data = json.loads(_read(response))
                    if data.get('code') != 200:
                        continue
                    key = base64.b64decode(data['data'], validate=True) + b'T!BgJB'
                    if len(key) != 16:
                        continue
                    self._host, self._key, self._expires = host, key, self._clock() + 600
                    self._retry_at = 0
                    return
                except Exception:
                    continue
            self._host, self._key, self._expires = None, None, 0
            raise RuntimeError('Fonte temporariamente indisponível')

    def _call(self, path, query=None, body=None):
        # Serializa a troca de host/chave para que headers e corpo usem a mesma origem.
        with self._lock:
            for attempt in range(2):
                self._initialize(force=bool(attempt))
                params = {'clientType': '1', 'packageName': PACKAGE, 'channel': CHANNEL, 'lang': 'en-US'}
                params.update(query or {})
                headers = {'User-Agent': 'okhttp/4.12.0', 'clientType': '1',
                           'version': '2.1.3', 'channel': CHANNEL}
                data = None
                if body is not None:
                    data = json.dumps(body, separators=(',', ':')).encode()
                    headers.update({'Content-Type': 'application/json',
                                    'timestamp': str(int(time.time() * 1000))})
                    headers['nonce'] = secrets.token_hex(16)
                request = Request(f'{self._host}/{path}?{urlencode(params)}', data=data, headers=headers)
                try:
                    with self._open(request, timeout=TIMEOUT) as response:
                        result = _decode(_read(response), self._key)
                    if isinstance(result, dict) and result.get('code') == 401 and not attempt:
                        continue
                    return result
                except Exception:
                    if attempt:
                        raise
                    self._key = None
            raise RuntimeError('Falha na origem')

    def search(self, title):
        result = self._call('film-api/v2.1.2/movie/searchByKeyword', {
            'keyword': title, 'page': '1', 'size': '20', 'mode': '0', 'secure': '0',
            'contentLang': 'en-US', 'appMarket': 'Google'})
        data = result.get('data') if isinstance(result, dict) and result.get('code') == 200 else None
        rows = data.get('rows') if isinstance(data, dict) else data
        return rows if isinstance(rows, list) else []

    def detail(self, identifier):
        result = self._call('film-api/v2.1.2/movie', {
            'movieId': str(identifier), 'mode': '0', 'secure': '0',
            'contentLang': 'en-US', 'appMarket': 'Google'})
        data = result.get('data') if isinstance(result, dict) and result.get('code') == 200 else None
        return data if isinstance(data, dict) else None

    def play(self, movie_id, episode_id, resolution, language):
        result = self._call('film-api/v2.0.7/movie/getVideo2', body={
            'clientType': '1', 'episodeId': str(episode_id), 'movieId': str(movie_id),
            'resolution': str(resolution), 'languageId': str(language), 'mode': '0',
            'appMarket': 'Google', 'woolUser': 'false', 'isNewUser': 'false',
            'useVipCdn': 'false', 'androidVersion': '13', 'networkType': 'WIFI',
            'packageName': PACKAGE, 'apkSignKey': 'EF065B5FAE726B732BD8FEF18DDEBCEAB865583F',
        })
        return result.get('data') if isinstance(result, dict) and result.get('code') == 200 else None
