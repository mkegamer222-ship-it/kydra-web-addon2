"""Cache em memória limitado com coalescência e resiliência a falhas.

Três comportamentos importam para não cair nem ficar lento sob pressão:

* **Coalescência** — chamadas iguais simultâneas viram uma única busca; as
  demais esperam (até ``wait`` segundos) pelo mesmo resultado.
* **Serve obsoleto em falha** (``stale_ttl``) — quando a origem levanta erro ou
  o líder da busca não termina a tempo, a última versão conhecida é devolvida
  em vez de um erro. Dado velho vale mais que tela vazia durante uma queda, e
  evita que a indisponibilidade de uma fonte externa vire indisponibilidade do
  addon. Desligado por padrão: só os caches de dados estáveis (busca,
  metadados) o usam; URLs de stream e playlists, não.
* **``peek``** — leitura sem buscar, para as rotas responderem do cache sem
  gastar uma permissão dos portões de concorrência.
"""
import copy
import threading
import time
from collections import OrderedDict


def _approx_size(value, depth=0):
    """Tamanho aproximado (bytes) de estruturas simples de dados."""
    if isinstance(value, (bytes, bytearray, memoryview)):
        return len(value)
    if isinstance(value, str):
        return len(value)
    if depth >= 4:
        return 0
    if isinstance(value, dict):
        return sum(_approx_size(k, depth + 1) + _approx_size(v, depth + 1)
                   for k, v in value.items())
    if isinstance(value, (list, tuple, set, frozenset)):
        return sum(_approx_size(item, depth + 1) for item in value)
    return 0


class BoundedCache:
    def __init__(self, ttl=60, capacity=128, wait=5, clock=time.monotonic,
                 max_value_bytes=0, disk=None, disk_ttl=86400, disk_ns='',
                 stale_ttl=0):
        self.ttl, self.capacity, self.wait, self.clock = ttl, capacity, wait, clock
        self.max_value_bytes = max_value_bytes
        self.stale_ttl = float(stale_ttl or 0)
        # Camada opcional de disco (ver diskcache.py): memória primeiro,
        # disco só quando a memória perdeu a entrada — sem custo no acerto.
        self.disk, self.disk_ttl, self.disk_ns = disk, disk_ttl, disk_ns
        self._lock = threading.Lock()
        self._items = OrderedDict()
        self._stale = OrderedDict()
        self._pending = {}
        self.hits = self.misses = self.stale_hits = self.failures = self.coalesced = 0

    def _disk_key(self, key):
        return (self.disk_ns,) + (key if isinstance(key, tuple) else (key,))

    def _retainable(self, stored):
        return not (self.max_value_bytes and _approx_size(stored) > self.max_value_bytes)

    def _store(self, key, stored):
        with self._lock:
            # Corpos grandes demais são devolvidos mas não retidos: o
            # cache não pode ocupar memória desproporcional (512 MB).
            if self._retainable(stored):
                self._items[key] = (self.clock() + self.ttl, stored)
                self._items.move_to_end(key)
                while len(self._items) > self.capacity:
                    self._items.popitem(last=False)

    def _retire_locked(self, key, stored, expired_at=None):
        """Versão de ``_retire`` para quem já segura ``self._lock``.

        A janela obsoleta conta a partir da **expiração** da entrada (não do
        momento em que alguém a encontra): um dado esquecido no cache não pode
        ganhar uma segunda vida indefinida só porque ninguém o pediu antes.
        """
        if not self.stale_ttl or not self._retainable(stored):
            return
        base = self.clock() if expired_at is None else expired_at
        self._stale[key] = (base + self.stale_ttl, stored)
        self._stale.move_to_end(key)
        while len(self._stale) > self.capacity:
            self._stale.popitem(last=False)

    def _retire(self, key, stored, expired_at=None):
        """Guarda a versão expirada para servir durante uma falha da origem."""
        with self._lock:
            self._retire_locked(key, stored, expired_at)

    def _stale_value(self, key):
        if not self.stale_ttl:
            return None
        with self._lock:
            entry = self._stale.get(key)
            if entry is None:
                return None
            if entry[0] <= self.clock():
                self._stale.pop(key, None)
                return None
            self._stale.move_to_end(key)
            return copy.deepcopy(entry[1])

    def _forget_stale(self, key):
        if self.stale_ttl:
            with self._lock:
                self._stale.pop(key, None)

    def peek(self, key):
        """Valor ainda fresco (cópia) ou ``None`` — nunca dispara busca."""
        with self._lock:
            item = self._items.get(key)
            if item and item[0] > self.clock():
                self._items.move_to_end(key)
                return copy.deepcopy(item[1])
        return None

    def get(self, key, loader):
        with self._lock:
            item = self._items.get(key)
            if item and item[0] > self.clock():
                self._items.move_to_end(key)
                cached = item[1]
                event = None
                leader = False
                self.hits += 1
            else:
                expired = self._items.pop(key, None)
                if expired is not None:
                    # Aposentada dentro do lock: quem falhar a seguir a encontra.
                    self._retire_locked(key, expired[1], expired[0])
                cached = None
                event = self._pending.get(key)
                if event is None:
                    if len(self._pending) >= self.capacity:
                        raise RuntimeError('Limite de buscas simultâneas atingido')
                    event = threading.Event()
                    self._pending[key] = event
                    leader = True
                else:
                    leader = False
                    self.coalesced += 1
                self.misses += 1
        if event is None:
            # O objeto interno nunca é entregue diretamente nem alterado.
            return copy.deepcopy(cached)
        if not leader:
            if not event.wait(self.wait):
                fallback = self._stale_value(key)
                if fallback is not None:
                    self.stale_hits += 1
                    return fallback
                raise TimeoutError('Busca em andamento')
            with self._lock:
                item = self._items.get(key)
                present = bool(item and item[0] > self.clock())
                cached = item[1] if present else None
            if present:
                return copy.deepcopy(cached)
            fallback = self._stale_value(key)
            if fallback is not None:
                self.stale_hits += 1
                return fallback
            raise RuntimeError('Busca compartilhada falhou')
        try:
            if self.disk is not None:
                # Sobrevive a reinícios: acerto de disco não chama o loader.
                persisted = self.disk.get(self._disk_key(key))
                if persisted is not None:
                    self._store(key, copy.deepcopy(persisted))
                    self._forget_stale(key)
                    return persisted
            value = loader()
            stored = copy.deepcopy(value)
            self._store(key, stored)
            if self.disk is not None and stored is not None and self._retainable(stored):
                self.disk.set(self._disk_key(key), stored, self.disk_ttl)
            self._forget_stale(key)
            return value
        except Exception:
            self.failures += 1
            fallback = self._stale_value(key)
            if fallback is not None:
                # Dados obsoletos valem mais que erro: a origem volta sozinha e
                # o cache volta a atualizar no próximo acerto de janela.
                self.stale_hits += 1
                return fallback
            raise
        finally:
            with self._lock:
                self._pending.pop(key, None)
                event.set()

    def stats(self):
        with self._lock:
            return {
                'entries': len(self._items),
                'stale_entries': len(self._stale),
                'pending': len(self._pending),
                'hits': self.hits,
                'misses': self.misses,
                'coalesced': self.coalesced,
                'stale_served': self.stale_hits,
                'failures': self.failures,
            }
