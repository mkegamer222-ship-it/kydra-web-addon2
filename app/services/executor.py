"""Executores limitados e coalescência de tarefas idênticas em andamento por processo."""
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor
from threading import BoundedSemaphore, RLock


class BoundedExecutor:
    def __init__(self, workers=8, capacity=16):
        self._executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix='kydra-source')
        self._slots = BoundedSemaphore(capacity)
        self._shared_lock = RLock()
        self._shared = {}

    def submit(self, fn, *args):
        if not self._slots.acquire(blocking=False):
            return None
        try:
            future = self._executor.submit(fn, *args)
        except BaseException:
            self._slots.release()
            raise
        future.add_done_callback(lambda _: self._slots.release())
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
