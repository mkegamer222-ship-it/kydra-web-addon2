"""Limites locais por processo; não substituem proteção distribuída na borda."""
import ipaddress
import math
import threading
import time
from collections import OrderedDict, deque


class RateLimiter:
    def __init__(self, clock=time.monotonic, max_clients=10000):
        self.clock = clock
        self.max_clients = max_clients
        self._lock = threading.Lock()
        self._requests = OrderedDict()
        self._global = deque()

    def allow(self, address, scope, limit, global_limit=240, window=60):
        return self.allow_with_retry(address, scope, limit, global_limit, window)[0]

    def allow_with_retry(self, address, scope, limit, global_limit=240, window=60):
        """Admite atomicamente e informa em quantos segundos tentar de novo."""
        key = (address, scope)
        with self._lock:
            # Ordenação dos timestamps precisa acompanhar a ordem da fila.
            now = self.clock()
            while self._global and self._global[0] <= now - window:
                self._global.popleft()
            entries = self._requests.get(key)
            if entries is not None:
                while entries and entries[0] <= now - window:
                    entries.popleft()
            waits = []
            if global_limit and len(self._global) >= global_limit:
                waits.append(self._global[len(self._global) - global_limit] + window - now)
            if entries is not None and len(entries) >= limit:
                waits.append(entries[len(entries) - limit] + window - now)
            if waits:
                return False, max(1, math.ceil(max(waits)))
            if entries is None:
                # Não expulsar usuários ativos sob ataque: limitar novas chaves até expirarem.
                if len(self._requests) >= self.max_clients:
                    stale = [k for k, v in self._requests.items() if not v or v[-1] <= now - window]
                    for old in stale:
                        del self._requests[old]
                if len(self._requests) >= self.max_clients:
                    # Não remover entradas ativas; aguardar o primeiro cliente
                    # sair da janela antes de aceitar uma nova chave.
                    retry = min(v[-1] + window - now for v in self._requests.values())
                    return False, max(1, math.ceil(retry))
                entries = deque()
                self._requests[key] = entries
            entries.append(now)
            if global_limit:
                self._global.append(now)
            return True, 0


def normalize_address(value):
    try:
        ip = ipaddress.ip_address(value or '')
        # Alguns servidores representam IPv4 como IPv6 mapeado.
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        return str(ip)
    except ValueError:
        return 'unknown'


def client_address(request):
    """Conexão direta ou REMOTE_ADDR normalizado pelo ProxyFix configurado."""
    return normalize_address(request.remote_addr)


def connection_info(request, proxy_hops):
    """Diagnóstico sem usar cabeçalhos fornecidos pelo cliente como prova de identidade."""
    original = request.environ.get('werkzeug.proxy_fix.orig') or {}
    peer = normalize_address(original.get('REMOTE_ADDR', request.environ.get('REMOTE_ADDR')))
    client = client_address(request)
    forwarded = request.environ.get('HTTP_X_FORWARDED_FOR', '')
    # ProxyFix só aplica a cadeia quando contém pelo menos o número configurado.
    parts = [part.strip() for part in forwarded.split(',') if part.strip()]
    if not proxy_hops:
        source = 'direct'
    elif len(parts) >= proxy_hops and client != 'unknown':
        source = 'forwarded'
    else:
        source = 'unavailable'
    return {'client': client, 'peer': peer, 'source': source, 'proxy_hops': proxy_hops,
            'ignored_forwarding': bool(forwarded) and not proxy_hops}
