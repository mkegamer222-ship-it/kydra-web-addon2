"""Executores limitados e coalescência de tarefas idênticas em andamento.

A capacidade é finita de propósito: é ela que impede uma rajada de transformar
o worker em uma fila infinita (o caminho clássico para "lentidão extrema" e, no
limite, para o gunicorn matar o worker por timeout). Quando a capacidade acaba,
há duas saídas e ambas são usadas aqui:

* ``wait`` curto (padrão 0) — absorve rajadas de poucas centenas de milissegundos
  em vez de descartar trabalho que estava prestes a caber;
* recusa imediata — devolve ``None`` e a rota responde com o que já tem, sem
  prender thread. Pools isolados (fonte secundária, cota serializada) usam
  ``wait=0``: a função deles é justamente **não** acumular fila.
"""
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor
from threading import BoundedSemaphore, RLock
from time import monotonic


class BoundedExecutor:
    def __init__(self, workers=8, capacity=16, wait=0.0, name='pool'):
        self.name = name
        self.workers = workers
        self.capacity = capacity
        self.wait = max(0.0, float(wait))
        self._executor = ThreadPoolExecutor(max_workers=workers,
                                            thread_name_prefix=f'kydra-{name}')
        self._slots = BoundedSemaphore(capacity)
        self._shared_lock = RLock()
        self._shared = {}
        self._lock = RLock()
        self.in_flight = 0
        self.submitted = 0
        self.rejected = 0
        self.waited = 0.0

    def submit(self, fn, *args):
        started = monotonic()
        taken = (self._slots.acquire(blocking=False) if self.wait <= 0
                 else self._slots.acquire(blocking=True, timeout=self.wait))
        with self._lock:
            self.waited += monotonic() - started
            if not taken:
                self.rejected += 1
                return None
        try:
            future = self._executor.submit(fn, *args)
        except BaseException:
            self._slots.release()
            raise
        with self._lock:
            self.submitted += 1
            self.in_flight += 1

        def settle(_):
            self._slots.release()
            with self._lock:
                self.in_flight -= 1
        future.add_done_callback(settle)
        return future

    def submit_shared(self, key, fn, *args):
        """Compartilha apenas trabalho em execução, nunca guarda o resultado.

        Cada solicitante recebe um future separado; cancelar sua espera não
        cancela a operação compartilhada de outros solicitantes. Trabalho em fila
        é cancelado quando todos desistem; trabalho já iniciado segue limitado.
        """
        with self._shared_lock:
            entry = self._shared.get(key)
            if entry is None:
                task = self.submit(fn, *args)
                if task is None:
                    return None
                entry = {'task': task, 'listeners': set()}
                self._shared[key] = entry

                def forget(done):
                    with self._shared_lock:
                        if self._shared.get(key) is entry:
                            del self._shared[key]
                task.add_done_callback(forget)

            task = entry['task']
            listener = Future()
            entry['listeners'].add(listener)

            def unsubscribe(waiter):
                with self._shared_lock:
                    entry['listeners'].discard(waiter)
                    # Se ninguém espera, elimina trabalho que ainda não começou.
                    if waiter.cancelled() and not entry['listeners']:
                        task.cancel()
            listener.add_done_callback(unsubscribe)

            def complete(done):
                if not listener.set_running_or_notify_cancel():
                    return
                try:
                    listener.set_result(done.result())
                except CancelledError as exc:
                    listener.set_exception(exc)
                except BaseException as exc:
                    listener.set_exception(exc)
            task.add_done_callback(complete)
            return listener

    def stats(self):
        # Ordem de locks igual à de ``submit_shared`` (shared -> lock): o
        # diagnóstico nunca trava o pool que está medindo.
        with self._shared_lock:
            shared = len(self._shared)
            with self._lock:
                return {
                    'workers': self.workers,
                    'capacity': self.capacity,
                    'in_flight': self.in_flight,
                    'shared_in_flight': shared,
                    'submitted': self.submitted,
                    'rejected': self.rejected,
                    'wait_seconds': round(self.waited, 2),
                }
