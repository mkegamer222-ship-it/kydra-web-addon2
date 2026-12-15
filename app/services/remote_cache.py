"""Cache opcional Upstash Redis REST para dados estáveis, nunca streams.

A camada local é consultada primeiro. Erros, limites e respostas inválidas da
camada externa são tratados como miss; credenciais nunca aparecem nos logs.
"""
import hashlib
import json
import threading
import time
from urllib.parse import urlsplit

import urllib3

MAX_VALUE_BYTES = 524_288
MAX_RESPONSE_BYTES = MAX_VALUE_BYTES * 2 + 4096
COOLDOWN = 30


class RemoteCache:
    def __init__(self, url, token, pool=None, clock=time.monotonic):
        parts = urlsplit(url)
        if (parts.scheme != 'https' or not parts.hostname
                or not parts.hostname.endswith('.upstash.io')
                or parts.username or parts.password or parts.port not in (None, 443)
                or parts.path not in ('', '/') or parts.query or parts.fragment):
            raise ValueError('URL do cache externo inválida')
        if not token or '\n' in token or '\r' in token:
            raise ValueError('Token do cache externo inválido')
        self._url = url.rstrip('/')
        self._headers = {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'}
        self._pool = pool or urllib3.PoolManager(num_pools=1, maxsize=4, retries=False)
        self._clock = clock
        self._lock = threading.Lock()
        self._retry_at = 0
        self.hits = self.misses = self.writes = self.errors = 0

    @staticmethod
    def _key(key):
        encoded = json.dumps(key, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        return 'kydra:v1:' + hashlib.sha256(encoded).hexdigest()

    def _command(self, command):
        with self._lock:
            if self._clock() < self._retry_at:
                return None
        response = None
        try:
            response = self._pool.request(
                'POST', self._url, body=json.dumps(command, ensure_ascii=False).encode('utf-8'),
                headers=self._headers, timeout=urllib3.Timeout(connect=0.6, read=0.8),
                retries=False, redirect=False, preload_content=False)
            if response.status != 200:
                raise ValueError('Cache indisponível')
            data = response.read(MAX_RESPONSE_BYTES + 1)
            if len(data) > MAX_RESPONSE_BYTES:
                raise ValueError('Resposta excessiva')
            envelope = json.loads(data)
            if not isinstance(envelope, dict) or 'result' not in envelope or envelope.get('error'):
                raise ValueError('Resposta inválida')
            return envelope['result']
        except Exception:
            with self._lock:
                self.errors += 1
                self._retry_at = self._clock() + COOLDOWN
            return None
        finally:
            if response is not None:
                # Descartar a conexão também protege contra corpos parcialmente lidos.
                response.close()
                response.release_conn()

    def get(self, key):
        result = self._command(['GET', self._key(key)])
        if not isinstance(result, str) or len(result.encode('utf-8')) > MAX_VALUE_BYTES:
            with self._lock:
                self.misses += 1
            return None
        try:
            value = json.loads(result)
        except (TypeError, ValueError):
            with self._lock:
                self.misses += 1
            return None
        with self._lock:
            self.hits += 1
        return value

    def set(self, key, value, ttl):
        try:
            payload = json.dumps(value, ensure_ascii=False, separators=(',', ':'))
            if len(payload.encode('utf-8')) > MAX_VALUE_BYTES or ttl <= 0:
                return
            result = self._command(['SET', self._key(key), payload, 'EX', int(ttl)])
            if result == 'OK':
                with self._lock:
                    self.writes += 1
        except (TypeError, ValueError, OverflowError):
            return

    def stats(self):
        with self._lock:
            return {'enabled': True, 'hits': self.hits, 'misses': self.misses,
                    'writes': self.writes, 'errors': self.errors,
                    'degraded': self._clock() < self._retry_at}


class LayeredCache:
    def __init__(self, local, remote):
        self.local, self.remote = local, remote

    def get(self, key):
        value = self.local.get(key) if self.local else None
        return value if value is not None else self.remote.get(key)

    def set(self, key, value, ttl):
        if self.local:
            self.local.set(key, value, ttl)
        self.remote.set(key, value, ttl)
