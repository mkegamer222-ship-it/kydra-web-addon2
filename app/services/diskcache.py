"""Cache em disco (SQLite) que sobrevive a reinícios do processo.

Habilitado com ``KYDRA_DISK_CACHE=1`` (ativo no Render via ``render.yaml``) e
desligado por padrão — os testes nunca tocam o disco. O caminho pode ser
ajustado com ``KYDRA_DISK_CACHE_PATH`` (padrão ``/tmp/kydra_cache.sqlite3``,
disco efêmero do Render: vale para a vida da instância e apaga no deploy).

Só persistem aqui os caches de **busca e metadados** (títulos, IDs, posters,
episódios — dados estáveis). URLs de stream e playlists ficam de fora: os
tokens expiram em minutos. Qualquer falha de disco degrada silenciosamente
para o cache em memória — a requisição nunca quebra por causa do arquivo.

Com 0,1 CPU disponível, o custo do disco precisa ser quase nulo no caminho
crítico: uma conexão por processo, ``WAL`` (leitura não espera escrita),
índice em ``expires``, poda a cada ``PRUNE_EVERY`` escritas (não a cada
escrita — o ``COUNT(*)`` por gravação era uma varredura completa da tabela) e
recusa de valores acima de ``MAX_VALUE_BYTES``.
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
MAX_VALUE_BYTES = 524_288
PRUNE_EVERY = 64
SCHEMA = (
    'CREATE TABLE IF NOT EXISTS cache (k TEXT PRIMARY KEY, expires REAL, v TEXT NOT NULL)',
    'CREATE INDEX IF NOT EXISTS cache_expires ON cache(expires)',
)


def disk_cache_enabled():
    return os.environ.get(ENABLED_ENV, '').strip().lower() in ('1', 'true', 'yes', 'on')


class DiskCache:
    """``get(key)`` / ``set(key, value, ttl)`` com expiração por entrada.

    Uma única conexão por processo, serializada por lock (os caches em
    memória já acoplam as chamadas; o volume é baixo: uma escrita por
    resultado novo, uma leitura só quando a memória perdeu a entrada).
    """

    def __init__(self, path=None, clock=time.time, prune_every=PRUNE_EVERY):
        self._path = path or os.environ.get(PATH_ENV) or DEFAULT_PATH
        self._clock = clock
        self._prune_every = max(1, int(prune_every))
        self._lock = threading.Lock()
        self._conn = None
        self._broken = False
        self._writes = 0
        self.hits = self.misses = self.writes = self.skipped = 0

    @staticmethod
    def _dump(key):
        return json.dumps(key, ensure_ascii=False, separators=(',', ':'))

    def _connect(self):
        if self._broken:
            return None
        if self._conn is None:
            conn = sqlite3.connect(self._path, timeout=5, check_same_thread=False)
            conn.execute('PRAGMA synchronous=NORMAL')
            # WAL: escritores não bloqueiam leitores — importa porque o lock do
            # Python já serializa, mas o sistema de arquivos não precisa.
            try:
                conn.execute('PRAGMA journal_mode=WAL')
            except sqlite3.Error:
                pass
            for statement in SCHEMA:
                conn.execute(statement)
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
                    self.misses += 1
                    return None
                if row[0] <= self._clock():
                    conn.execute('DELETE FROM cache WHERE k=?', (blob,))
                    conn.commit()
                    self.misses += 1
                    return None
                self.hits += 1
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
        if len(payload) > MAX_VALUE_BYTES:
            # Corpo gigante no disco custaria CPU de JSON a cada acerto e
            # incharia o arquivo; a memória já recusa valores assim.
            self.skipped += 1
            return
        try:
            expires = self._clock() + ttl
            with self._lock:
                conn = self._connect()
                if conn is None:
                    return
                conn.execute('INSERT OR REPLACE INTO cache VALUES (?,?,?)',
                             (blob, expires, payload))
                self._writes += 1
                self.writes += 1
                if self._writes % self._prune_every == 0:
                    self._prune(conn)
                conn.commit()
        except Exception:
            self._broken = True

    def _prune(self, conn):
        """Remove expirados e, se ainda passar do teto, os mais antigos."""
        now = self._clock()
        conn.execute('DELETE FROM cache WHERE expires<=?', (now,))
        count = conn.execute('SELECT COUNT(*) FROM cache').fetchone()[0]
        if count > MAX_ENTRIES:
            conn.execute(
                'DELETE FROM cache WHERE k NOT IN '
                '(SELECT k FROM cache ORDER BY expires DESC LIMIT ?)',
                (MAX_ENTRIES,))

    def stats(self):
        with self._lock:
            entries = 0
            broken = self._broken
            if not broken and self._conn is not None:
                try:
                    entries = self._conn.execute('SELECT COUNT(*) FROM cache').fetchone()[0]
                except Exception:
                    broken = True
            return {
                'enabled': True,
                'entries': entries,
                'hits': self.hits,
                'misses': self.misses,
                'writes': self.writes,
                'skipped_oversize': self.skipped,
                'degraded': broken,
            }
