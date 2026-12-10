"""Cache em memória limitado com coalescência de chamadas iguais por worker."""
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
                 max_value_bytes=0, disk=None, disk_ttl=86400, disk_ns=''):
        self.ttl, self.capacity, self.wait, self.clock = ttl, capacity, wait, clock
        self.max_value_bytes = max_value_bytes
        # Camada opcional de disco (ver diskcache.py): memória primeiro,
        # disco só quando a memória perdeu a entrada — sem custo no acerto.
        self.disk, self.disk_ttl, self.disk_ns = disk, disk_ttl, disk_ns
        self._lock = threading.Lock()
        self._items = OrderedDict()
        self._pending = {}

    def _disk_key(self, key):
        return (self.disk_ns,) + (key if isinstance(key, tuple) else (key,))

    def _store(self, key, stored):
        with self._lock:
            # Corpos grandes demais são devolvidos mas não retidos: o
            # cache não pode ocupar memória desproporcional (512 MB).
            if not (self.max_value_bytes and _approx_size(stored) > self.max_value_bytes):
                self._items[key] = (self.clock() + self.ttl, stored)
                self._items.move_to_end(key)
                while len(self._items) > self.capacity:
                    self._items.popitem(last=False)

    def get(self, key, loader):
        with self._lock:
            item = self._items.get(key)
            if item and item[0] > self.clock():
                self._items.move_to_end(key)
                cached = item[1]
                event = None
                leader = False
            else:
                self._items.pop(key, None)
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
        if event is None:
            # O objeto interno nunca é entregue diretamente nem alterado.
            return copy.deepcopy(cached)
        if not leader:
            if not event.wait(self.wait):
                raise TimeoutError('Busca em andamento')
            with self._lock:
                item = self._items.get(key)
                present = bool(item and item[0] > self.clock())
                cached = item[1] if present else None
            if present:
                return copy.deepcopy(cached)
            raise RuntimeError('Busca compartilhada falhou')
        try:
            if self.disk is not None:
                # Sobrevive a reinícios: acerto de disco não chama o loader.
                persisted = self.disk.get(self._disk_key(key))
                if persisted is not None:
                    self._store(key, copy.deepcopy(persisted))
                    return persisted
            value = loader()
            stored = copy.deepcopy(value)
            self._store(key, stored)
            if self.disk is not None and not (
                    self.max_value_bytes and _approx_size(stored) > self.max_value_bytes):
                self.disk.set(self._disk_key(key), stored, self.disk_ttl)
            return value
        finally:
            with self._lock:
                self._pending.pop(key, None)
                event.set()
