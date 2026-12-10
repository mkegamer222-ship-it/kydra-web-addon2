"""Limites locais por processo; não substituem proteção distribuída na borda."""
import ipaddress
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
        now = self.clock()
        key = (address, scope)
        with self._lock:
            while self._global and self._global[0] <= now - window:
                self._global.popleft()
            entries = self._requests.get(key)
            if entries is not None:
                while entries and entries[0] <= now - window:
                    entries.popleft()
            if (global_limit and len(self._global) >= global_limit) or (entries is not None and len(entries) >= limit):
                return False
            if entries is None:
                # Não expulsar usuários ativos sob ataque: limitar novas chaves até expirarem.
                if len(self._requests) >= self.max_clients:
                    stale = [k for k, v in self._requests.items() if not v or v[-1] <= now - window]
                    for old in stale:
                        del self._requests[old]
                if len(self._requests) >= self.max_clients:
                    return False
                entries = deque()
                self._requests[key] = entries
            entries.append(now)
            if global_limit:
                self._global.append(now)
            return True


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
