"""Admissão de carga: portões limitados, medição de saturação e corte rápido.

O backend roda num worker único com poucas threads. Quando a procura passa da
capacidade, há dois desfechos possíveis: ou o excesso **espera** (filas crescem,
a latência vai a dezenas de segundos e o cliente desiste — "lentidão extrema"),
ou o excesso é **recusado na hora** com 503 + ``Retry-After`` (o Stremio tenta
de novo, e quem entrou continua rápido). Este módulo implementa o segundo, com
três ajustes que o tornam aceitável na prática:

1. **Espera curta e limitada** (``wait``) em vez de recusa imediata: rajadas de
   poucas centenas de ms — o caso mais comum — são absorvidas sem erro.
2. **Cache antes do portão**: as rotas consultam o cache primeiro e só pedem
   permissão quando haverá I/O externo. Respostas prontas nunca são recusadas
   por falta de slot, o que aumenta muito a vazão útil sob pressão.
3. **Corte progressivo**: a ``Admission`` mede ocupação dos portões e a latência
   EWMA das requisições caras. Quando o sistema já está saturado, a espera dos
   portões vai a zero (falha imediata, sem prender thread) e o limite global de
   requisições aperta — o serviço se recupera sozinho em vez de colapsar.
"""
import threading
import time

EWMA_ALPHA = 0.2


class SourceBusy(RuntimeError):
    """A fonte está ocupada com outra requisição; fica de fora desta resposta.

    É corte de carga, não falha: a rota responde com as outras fontes em vez de
    registrar aviso ou devolver erro ao cliente.
    """


class Gate:
    """Portão de permissões com espera limitada e fila de espera limitada.

    Duas proteções combinadas: a **espera** absorve rajadas curtas (uma vaga que
    libera em 40 ms atende quem acabou de chegar, em vez de recusá-lo) e o
    **teto de esperadores** impede que a fila cresça — acima dele, a recusa é
    imediata. É isso que mantém a latência de quem entrou previsível: o tempo
    máximo de fila é ``wait``, não ``chegadas / capacidade``.
    """

    def __init__(self, semaphore, name, capacity, wait=0.0, max_waiters=None,
                 saturated_wait=0.05, clock=time.monotonic):
        self.semaphore = semaphore
        self.name = name
        self.capacity = capacity
        self.wait = max(0.0, float(wait))
        self.saturated_wait = max(0.0, float(saturated_wait))
        # Esperadores ocupam threads WSGI: o teto é curto de propósito para
        # sobrar thread para /health mesmo com todos os portões cheios.
        self.max_waiters = max(1, capacity // 2) if max_waiters is None else max(0, int(max_waiters))
        self._clock = clock
        self._lock = threading.Lock()
        self.in_flight = 0
        self.waiting = 0
        self.admitted = 0
        self.denied = 0
        self.waited = 0.0

    def acquire(self, wait=None):
        limit = self.wait if wait is None else max(0.0, float(wait))
        with self._lock:
            if limit > 0 and self.waiting >= self.max_waiters:
                self.denied += 1
                return False
            if limit > 0:
                self.waiting += 1
        try:
            started = self._clock()
            # ``Semaphore.acquire(timeout=0)`` levanta ValueError: sem espera, não bloqueia.
            taken = (self.semaphore.acquire(blocking=False) if limit <= 0
                     else self.semaphore.acquire(blocking=True, timeout=limit))
            waited = self._clock() - started
        finally:
            with self._lock:
                if limit > 0:
                    self.waiting -= 1
        with self._lock:
            self.waited += waited
            if taken:
                self.in_flight += 1
                self.admitted += 1
            else:
                self.denied += 1
        return taken

    def release(self):
        with self._lock:
            if self.in_flight:
                self.in_flight -= 1
        self.semaphore.release()

    @property
    def busy(self):
        with self._lock:
            return self.in_flight >= self.capacity

    def utilization(self):
        with self._lock:
            return (self.in_flight / self.capacity) if self.capacity else 0.0

    def snapshot(self):
        with self._lock:
            return {
                'capacity': self.capacity,
                'in_flight': self.in_flight,
                'waiting': self.waiting,
                'max_waiters': self.max_waiters,
                'admitted': self.admitted,
                'denied': self.denied,
                'wait_seconds': round(self.waited, 2),
            }


class SerialGate:
    """Uma chamada por vez para fontes que se serializam internamente.

    Algumas fontes seguram um lock próprio durante chamadas de rede. Sem este
    portão, cada requisição concorrente ocupa um worker do pool **apenas
    esperando o lock** — o pool esvazia e as demais fontes deixam de ser
    consultadas. Aqui a espera é curta: ou a fonte libera logo, ou ela fica de
    fora desta resposta (as outras entram).
    """

    def __init__(self, name='', wait=0.2, clock=time.monotonic):
        self.name = name
        self.wait = max(0.0, float(wait))
        self._clock = clock
        self._semaphore = threading.BoundedSemaphore(1)
        self._lock = threading.Lock()
        self.in_flight = 0
        self.admitted = 0
        self.busy_skips = 0
        self.waited = 0.0

    def enter(self, wait=None):
        limit = self.wait if wait is None else max(0.0, float(wait))
        started = self._clock()
        taken = (self._semaphore.acquire(blocking=False) if limit <= 0
                 else self._semaphore.acquire(blocking=True, timeout=limit))
        waited = self._clock() - started
        with self._lock:
            self.waited += waited
            if taken:
                self.in_flight += 1
                self.admitted += 1
            else:
                self.busy_skips += 1
        return taken

    def leave(self):
        with self._lock:
            if self.in_flight:
                self.in_flight -= 1
        self._semaphore.release()

    def snapshot(self):
        with self._lock:
            return {
                'in_flight': self.in_flight,
                'admitted': self.admitted,
                'busy_skips': self.busy_skips,
                'wait_seconds': round(self.waited, 2),
            }


class Admission:
    """Conjunto de portões + leitura de pressão (ocupação e latência)."""

    def __init__(self, slow_seconds=4.0, clock=time.monotonic):
        self.slow_seconds = float(slow_seconds)
        self._clock = clock
        self._lock = threading.Lock()
        self._gates = {}
        self._ewma = 0.0
        self._samples = 0
        self._peak = 0.0
        self._started = clock()
        self.expensive_requests = 0

    def register(self, gate):
        with self._lock:
            self._gates[gate.name] = gate
        return gate

    def now(self):
        return self._clock()

    def gate(self, name):
        with self._lock:
            return self._gates.get(name)

    def enter(self, name, wait=None):
        gate = self.gate(name)
        if gate is None:
            return True
        if wait is None:
            wait = self.wait_for(gate)
        return gate.acquire(wait)

    def wait_for(self, gate):
        """Espera proporcional ao que o processo consegue drenar.

        Com as requisições rápidas (EWMA dentro do alvo), uma vaga libera em
        dezenas de milissegundos e vale a pena esperar por ela: recusar quem
        caberia em 100 ms é desperdiçar capacidade. Com o processo já lento,
        esperar só acumula threads paradas; o corte passa a ser imediato, e é
        isso que impede a fila de virar timeout (e morte) do worker.
        """
        with self._lock:
            fast = self._ewma <= self.slow_seconds
        return gate.wait if fast else gate.saturated_wait

    def release(self, name):
        gate = self.gate(name)
        if gate is not None:
            gate.release()

    def observe(self, seconds):
        """Alimenta a latência EWMA das requisições caras (chamado no teardown)."""
        seconds = float(seconds)
        with self._lock:
            self._samples += 1
            self.expensive_requests += 1
            self._ewma = seconds if self._samples == 1 else (
                EWMA_ALPHA * seconds + (1 - EWMA_ALPHA) * self._ewma)
            if seconds > self._peak:
                self._peak = seconds

    @property
    def latency(self):
        with self._lock:
            return round(self._ewma, 3)

    def occupancy(self):
        """Maior razão in_flight/capacity entre os portões (0..1)."""
        with self._lock:
            gates = list(self._gates.values())
            ewma = self._ewma
        worst = 0.0
        for gate in gates:
            worst = max(worst, gate.utilization())
        if self.slow_seconds > 0 and ewma > self.slow_seconds:
            worst = max(worst, min(1.0, ewma / (self.slow_seconds * 2)))
        return worst

    @property
    def saturated(self):
        """Ocupação total ou latência acima do alvo: hora de cortar carga."""
        return self.occupancy() >= 1.0

    def global_limit(self, idle, busy):
        """Limite global efetivo por minuto: frouxo saudável, apertado saturado."""
        if not idle:
            return busy
        return busy if self.saturated else max(idle, busy)

    def snapshot(self):
        with self._lock:
            gates = {name: gate.snapshot() for name, gate in self._gates.items()}
            ewma, peak, samples = round(self._ewma, 3), round(self._peak, 3), self._samples
            uptime = round(self._clock() - self._started, 1)
        return {
            'gates': gates,
            'latency_ewma_seconds': ewma,
            'latency_peak_seconds': peak,
            'expensive_requests': samples,
            'occupancy': round(self.occupancy(), 3),
            'saturated': self.saturated,
            'uptime_seconds': uptime,
        }
