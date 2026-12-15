"""Disjuntores por dependência externa: falha rápida em quedas e lentidão.

Quando uma fonte cai — ou fica lenta sem cair — cada requisição que insiste
nela segura um slot do executor **e** uma thread WSGI pelo timeout completo
(6–25 s). O backend roda com 1 worker e 8 threads (Render Free, 0,1 CPU):
bastam poucas chamadas presas para o serviço inteiro parecer fora do ar, que é
exatamente o sintoma de "sobrecarga" que se quer evitar.

O disjuntor quebra esse ciclo. Após ``failures`` falhas seguidas (ou chamadas
que estouram ``slow_seconds``), o circuito **abre**: as chamadas seguintes
falham em microssegundos, sem tocar a rede, durante o cooldown. Um único
probe por vez é liberado quando o cooldown vence (half-open); se ele succeede,
o circuito fecha. O cooldown dobra a cada abertura consecutiva até
``max_cooldown``, para não martelar uma origem realmente morta.

Nada aqui substitui o limite de concorrência (``admission``) nem o orçamento
de tempo das rotas: o disjuntor é o que impede que uma dependência doente
consuma a capacidade que as saudáveis usariam.
"""
import threading
import time

CLOSED = 'closed'
OPEN = 'open'
HALF_OPEN = 'half-open'


class CircuitOpen(RuntimeError):
    """Dependência em cooldown; nenhuma chamada externa foi feita."""

    def __init__(self, name=''):
        super().__init__(f'Circuito aberto: {name}' if name else 'Circuito aberto')
        self.name = name


class Breaker:
    """Um disjuntor. Todas as operações são O(1) e protegidas por lock."""

    def __init__(self, name='', failures=3, cooldown=20.0, max_cooldown=180.0,
                 slow_seconds=0.0, clock=time.monotonic):
        self.name = name
        self.failures_threshold = max(1, int(failures))
        self.cooldown = max(0.5, float(cooldown))
        self.max_cooldown = max(self.cooldown, float(max_cooldown))
        self.slow_seconds = float(slow_seconds or 0.0)
        self._clock = clock
        self._lock = threading.Lock()
        self._failures = 0
        self._slow = 0
        self._opens = 0
        self._open_until = 0.0
        self._probing = False
        self._state = CLOSED
        # Métricas para diagnóstico (``/status.json``).
        self.tripped = 0
        self.shed = 0

    # -- estado ----------------------------------------------------------
    @property
    def state(self):
        with self._lock:
            return self._locked_state(self._clock())

    def _locked_state(self, now):
        if self._state == OPEN:
            return HALF_OPEN if now >= self._open_until else OPEN
        return self._state

    def enter(self):
        """``True`` quando a chamada pode ir à rede; ``False`` = fail-fast."""
        with self._lock:
            now = self._clock()
            if self._state == OPEN:
                if now < self._open_until:
                    self.shed += 1
                    return False
                self._state = HALF_OPEN
            if self._state == HALF_OPEN:
                # Só um probe por vez: enquanto ele não volta, os demais não
                # encostam na origem doente (é o que evita nova enxurrada).
                if self._probing:
                    self.shed += 1
                    return False
                self._probing = True
            return True

    def observe(self, seconds=0.0, ok=True):
        """Registra o desfecho de uma chamada (``ok=False`` também em timeout)."""
        with self._lock:
            now = self._clock()
            slow = bool(self.slow_seconds and seconds >= self.slow_seconds)
            was_probe = self._state == HALF_OPEN
            if ok and not slow:
                self._failures = 0
                self._slow = 0
                self._opens = 0
                self._probing = False
                self._state = CLOSED
                return
            if ok:
                # Chamada lenta mas bem-sucedida: pesa menos que uma falha.
                self._slow += 1
                self._probing = False
                if self._slow < self.failures_threshold:
                    # Probe lento mas vivo: fecha para não ficar preso em
                    # HALF_OPEN descartando as outras requisições. A contagem
                    # de lentidão segue e volta a abrir se persistir.
                    if was_probe:
                        self._state = CLOSED
                    return
                strikes = self._slow
            else:
                self._failures += 1
                self._slow = 0
                self._probing = False
                if self._failures < self.failures_threshold:
                    # Probe falhou: reabre com cooldown. Ficar em HALF_OPEN
                    # aqui liberaria um probe por requisição, sem backoff,
                    # contra uma origem ainda doente.
                    if was_probe:
                        self._trip_locked(now, self._failures, ok)
                    return
                strikes = self._failures
            self._trip_locked(now, strikes, ok)

    def _trip_locked(self, now, strikes, ok):
        self._opens += 1
        self._failures = 0
        self._slow = 0
        self._state = OPEN
        backoff = min(2 ** (self._opens - 1), 8)
        self._open_until = now + min(self.cooldown * backoff, self.max_cooldown)
        self.tripped += 1
        self.last_reason = 'slow' if ok else 'failure'
        self.last_strikes = strikes

    def reset(self):
        with self._lock:
            self._failures = self._slow = self._opens = 0
            self._open_until = 0.0
            self._probing = False
            self._state = CLOSED

    def note_shed(self):
        """Conta uma chamada descartada antes de chegar à rede."""
        with self._lock:
            self.shed += 1

    def snapshot(self):
        with self._lock:
            now = self._clock()
            state = self._locked_state(now)
            return {
                'state': state,
                'failures': self._failures,
                'slow': self._slow,
                'opens': self._opens,
                'retry_in': round(max(0.0, self._open_until - now), 1) if state == OPEN else 0,
                'shed': self.shed,
            }


class BreakerSet:
    """Disjuntores nomeados, criados sob demanda e limitados em quantidade."""

    def __init__(self, failures=3, cooldown=20.0, max_cooldown=180.0,
                 slow_seconds=0.0, clock=time.monotonic, capacity=64):
        self.failures = failures
        self.cooldown = cooldown
        self.max_cooldown = max_cooldown
        self.slow_seconds = slow_seconds
        self._clock = clock
        self._capacity = capacity
        self._lock = threading.Lock()
        self._breakers = {}

    def get(self, name):
        with self._lock:
            breaker = self._breakers.get(name)
            if breaker is None:
                breaker = Breaker(name, self.failures, self.cooldown,
                                  self.max_cooldown, self.slow_seconds, self._clock)
                if len(self._breakers) < self._capacity:
                    self._breakers[name] = breaker
                # Acima da capacidade o disjuntor é descartável: o serviço
                # segue sem proteção extra em vez de crescer memória sem fim.
            return breaker

    def snapshot(self):
        with self._lock:
            return {name: breaker.snapshot() for name, breaker in self._breakers.items()}

    def any_open(self):
        with self._lock:
            return any(breaker.state == OPEN for breaker in self._breakers.values())

    def reset(self):
        with self._lock:
            for breaker in self._breakers.values():
                breaker.reset()


def guarded(breaker, fn, *args, **kwargs):
    """Executa ``fn`` sob o disjuntor; levanta ``CircuitOpen`` quando aberto."""
    if breaker is None:
        return fn(*args, **kwargs)
    if not breaker.enter():
        raise CircuitOpen(breaker.name)
    started = time.monotonic()
    try:
        value = fn(*args, **kwargs)
    except CircuitOpen:
        raise
    except Exception:
        breaker.observe(time.monotonic() - started, ok=False)
        raise
    breaker.observe(time.monotonic() - started, ok=True)
    return value
