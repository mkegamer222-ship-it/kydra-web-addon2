"""Vídeos de série observados: cache SQLite próprio do adaptador Poseidon.

O envelope ``meta`` do Stremio pede a lista de episódios, mas a API do
FilmoQuiz só a entrega por ``/Detail`` — uma chamada autenticada e cara. Em vez
de gastar rede (e thread WSGI) em cada abertura de ficha, o adaptador guarda o
que já descobriu:

* a rota ``/stream`` é quem consulta ``/Detail`` (a URL de reprodução só pode
  ser montada com dados frescos: ``down_url`` e resolução mudam);
* os episódios e o título vistos nessa consulta são persistidos aqui;
* o ``/meta`` seguinte responde do SQLite, sem tocar a API.

O arquivo é o mesmo mecanismo de cache em disco do addon (``KYDRA_DISK_CACHE``),
em tabela própria para não disputar espaço nem chaves com o cache de respostas.
Sem disco configurado, o overlay fica em memória do processo. Qualquer falha de
armazenamento degrada para "sem vídeos" — a rota nunca quebra por causa do banco.
"""
import json
import os
import sqlite3
import threading
import time

ENABLED_ENV = "KYDRA_DISK_CACHE"
PATH_ENV = "KYDRA_DISK_CACHE_PATH"
DEFAULT_PATH = "/tmp/kydra_cache.sqlite3"
DEFAULT_TTL = 48 * 3600
MAX_EPISODES = 2000
MAX_ROWS = 4000
PRUNE_EVERY = 32


def disk_cache_enabled():
    return os.environ.get(ENABLED_ENV, "").strip().lower() in ("1", "true", "yes", "on")


class EpisodeOverlay:
    """``vod_id → {title, kind, year, poster, backdrop, description, videos}``."""

    def __init__(self, path=None, ttl=DEFAULT_TTL, clock=time.time, persistent=None):
        self.ttl = float(ttl)
        self._clock = clock
        self._lock = threading.Lock()
        self._memory = {}
        self._writes = 0
        self._broken = False
        self._conn = None
        self.persistent = disk_cache_enabled() if persistent is None else bool(persistent)
        self.path = path or os.environ.get(PATH_ENV) or DEFAULT_PATH
        if self.persistent:
            self._schema = (
                "CREATE TABLE IF NOT EXISTS poseidon_titles ("
                "vod_id TEXT PRIMARY KEY, expires REAL, payload TEXT NOT NULL)",
            )

    # -- banco --------------------------------------------------------------

    def _connect(self):
        if self._broken:
            return None
        if self._conn is None:
            conn = sqlite3.connect(self.path, timeout=5, check_same_thread=False)
            conn.execute("PRAGMA synchronous=NORMAL")
            try:
                conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.Error:
                pass
            for statement in self._schema:
                conn.execute(statement)
            conn.commit()
            self._conn = conn
        return self._conn

    def _read(self, vod_id):
        try:
            with self._lock:
                conn = self._connect()
                if conn is None:
                    return None
                row = conn.execute(
                    "SELECT expires, payload FROM poseidon_titles WHERE vod_id=?",
                    (str(vod_id),)).fetchone()
                if row is None:
                    return None
                if row[0] <= self._clock():
                    conn.execute("DELETE FROM poseidon_titles WHERE vod_id=?", (str(vod_id),))
                    conn.commit()
                    return None
                return json.loads(row[1])
        except Exception:
            self._broken = True
            return None

    def _prune(self, conn):
        now = self._clock()
        conn.execute("DELETE FROM poseidon_titles WHERE expires<=?", (now,))
        count = conn.execute("SELECT COUNT(*) FROM poseidon_titles").fetchone()[0]
        if count > MAX_ROWS:
            conn.execute(
                "DELETE FROM poseidon_titles WHERE vod_id NOT IN "
                "(SELECT vod_id FROM poseidon_titles ORDER BY expires DESC LIMIT ?)",
                (MAX_ROWS,))

    def _write(self, vod_id, payload):
        blob = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        try:
            with self._lock:
                conn = self._connect()
                if conn is None:
                    return False
                conn.execute(
                    "INSERT OR REPLACE INTO poseidon_titles VALUES (?,?,?)",
                    (str(vod_id), self._clock() + self.ttl, blob))
                self._writes += 1
                if self._writes % PRUNE_EVERY == 0:
                    self._prune(conn)
                conn.commit()
            return True
        except Exception:
            self._broken = True
            return False

    # -- API do adaptador ---------------------------------------------------

    def get(self, vod_id):
        """Registro ainda válido para ``vod_id``, ou ``None``."""
        key = str(vod_id)
        now = self._clock()
        with self._lock:
            entry = self._memory.get(key)
        if entry is not None and entry[0] > now:
            return entry[1]
        if entry is not None:
            with self._lock:
                self._memory.pop(key, None)
        payload = self._read(key)
        if payload is not None:
            with self._lock:
                if len(self._memory) >= MAX_ROWS:
                    self._memory.pop(next(iter(self._memory)), None)
                self._memory[key] = (now + self.ttl, payload)
        return payload

    def put(self, vod_id, payload):
        """Guarda o registro (memória sempre; disco quando habilitado)."""
        if not isinstance(payload, dict):
            return
        key = str(vod_id)
        with self._lock:
            if len(self._memory) >= MAX_ROWS:
                self._memory.pop(next(iter(self._memory)), None)
            self._memory[key] = (self._clock() + self.ttl, payload)
        if self.persistent:
            self._write(key, payload)

    def put_videos(self, vod_id, videos):
        """Atualiza só a lista de vídeos, preservando os metadados já vistos."""
        videos = [dict(row) for row in videos[:MAX_EPISODES] if isinstance(row, dict)]
        if not videos:
            return
        existing = self.get(vod_id) or {}
        merged = {**existing, "videos": videos, "updated": int(self._clock())}
        self.put(vod_id, merged)

    def stats(self):
        with self._lock:
            entries = len(self._memory)
        return {"enabled": True, "persistent": self.persistent,
                "memory_entries": entries, "degraded": self._broken}

    def close(self):
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                except Exception:
                    pass
                self._conn = None
