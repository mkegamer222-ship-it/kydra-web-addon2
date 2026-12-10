"""Cache em disco (SQLite) que sobrevive a reinícios do processo.

Habilitado com ``KYDRA_DISK_CACHE=1`` (ativo no Render via ``render.yaml``) e
desligado por padrão — os testes nunca tocam o disco. O caminho pode ser
ajustado com ``KYDRA_DISK_CACHE_PATH`` (padrão ``/tmp/kydra_cache.sqlite3``,
disco efêmero do Render: vale para a vida da instância e apaga no deploy).

Só persistem aqui os caches de **busca e metadados** (títulos, IDs, posters,
episódios — dados estáveis). URLs de stream e playlists ficam de fora: os
tokens expiram em minutos. Qualquer falha de disco degrada silenciosamente
para o cache em memória — a requisição nunca quebra por causa do arquivo.
"""
import json
import os
import sqlite3
import threading
import time

ENABLED_ENV = 'KYDRA_DISK_CACHE'
PATH_ENV = 'KYDRA_DISK_CACHE_PATH'
DEFAULT_PATH = '/tmp/kydra_cache.sqlite3'
MAX_ENTRIES = 4096
TABLE = 'CREATE TABLE IF NOT EXISTS cache (k TEXT PRIMARY KEY, expires REAL, v TEXT NOT NULL)'


def disk_cache_enabled():
    return os.environ.get(ENABLED_ENV, '').strip().lower() in ('1', 'true', 'yes', 'on')


class DiskCache:
    """``get(key)`` / ``set(key, value, ttl)`` com expiração por entrada.

    Uma única conexão por processo, serializada por lock (os caches em
    memória já acoplam as chamadas; o volume é baixo: uma escrita por
    resultado novo, uma leitura só quando a memória perdeu a entrada).
    """

    def __init__(self, path=None, clock=time.time):
        self._path = path or os.environ.get(PATH_ENV) or DEFAULT_PATH
        self._clock = clock
        self._lock = threading.Lock()
        self._conn = None
        self._broken = False

    @staticmethod
    def _dump(key):
        return json.dumps(key, ensure_ascii=False, separators=(',', ':'))

    def _connect(self):
        if self._broken:
            return None
        if self._conn is None:
            conn = sqlite3.connect(self._path, timeout=5, check_same_thread=False)
            conn.execute('PRAGMA synchronous=NORMAL')
            conn.execute(TABLE)
            conn.commit()
            self._conn = conn
        return self._conn

    def get(self, key):
        """Valor persistido e ainda válido, ou ``None`` (nunca levanta)."""
        try:
            blob = self._dump(key)
            with self._lock:
                conn = self._connect()
                if conn is None:
                    return None
                row = conn.execute('SELECT expires, v FROM cache WHERE k=?', (blob,)).fetchone()
                if row is None:
                    return None
                if row[0] <= self._clock():
                    conn.execute('DELETE FROM cache WHERE k=?', (blob,))
                    conn.commit()
                    return None
                return json.loads(row[1])
        except Exception:
            self._broken = True
            return None

    def set(self, key, value, ttl):
        """Persiste ``value`` por ``ttl`` segundos; valores não-JSON são ignorados."""
        try:
            blob = self._dump(key)
            payload = json.dumps(value, ensure_ascii=False, separators=(',', ':'))
        except (TypeError, ValueError):
            return  # valor não persistível; o disco continua saudável
        try:
            expires = self._clock() + ttl
            with self._lock:
                conn = self._connect()
                if conn is None:
                    return
                conn.execute('INSERT OR REPLACE INTO cache VALUES (?,?,?)',
                             (blob, expires, payload))
                count = conn.execute('SELECT COUNT(*) FROM cache').fetchone()[0]
                if count > MAX_ENTRIES:
                    conn.execute(
                        'DELETE FROM cache WHERE k NOT IN '
                        '(SELECT k FROM cache ORDER BY expires DESC LIMIT ?)',
                        (MAX_ENTRIES,))
                conn.commit()
        except Exception:
            self._broken = True
