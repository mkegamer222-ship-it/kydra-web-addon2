"""Benchmark de sobrecarga do backend (sem rede externa).

Uso: ``python scripts/overload.py [cenário]``

Mede o que importa quando a procura passa da capacidade do plano (1 worker,
8 threads, 0,1 CPU): latência de ponta a ponta, distribuição de status, se o
``/health`` continua rápido e se uma fonte lenta/fora do ar arrasta o resto.

Cenários:

* ``rajada``     — 40 clientes simultâneos com fontes saudáveis (~40 ms).
* ``lenta``      — idem, com uma fonte que responde em ~1,5 s no meio.
* ``queda``      — idem, com uma fonte que falha sempre (disjuntor deve abrir
                   e as respostas seguintes devem voltar a ser rápidas).
* ``serializada``— fonte que segura lock próprio por 2 s: o portão de uma vaga
                   deve impedir que o pool fique preso esperando esse lock.

Em todos, uma thread separada martela ``/health`` e ``/meta`` já aquecido para
mostrar que rotas baratas não são afetadas pela fila das rotas caras.
"""
import os
import sys
import threading
import time

from app import create_app


def _rss_mb():
    try:
        with open('/proc/self/statm', 'rb') as handle:
            resident = int(handle.read().split()[1])
        return resident * os.sysconf('SC_PAGE_SIZE') / 1_048_576
    except Exception:
        return 0.0


class HealthySource:
    prefix = 'fake'
    display_name = 'Saudável'

    def __init__(self, delay=0.04):
        self.delay = delay

    def streams_for_id(self, kind, identifier):
        time.sleep(self.delay)
        return [{'url': 'https://example.com/a.mp4', 'title': '1080p · Dublado'}]

    def meta(self, kind, identifier):
        videos = [{'id': f'fake:{identifier}:1:{n}', 'title': f'Episódio {n}',
                   'season': 1, 'episode': n} for n in range(1, 101)]
        return {'id': f'fake:{identifier}', 'type': kind, 'name': 'Título',
                'description': 'Descrição ' * 40, 'videos': videos}

    def search(self, kind, query):
        time.sleep(self.delay)
        return [{'id': f'fake:{n}', 'type': kind, 'name': f'{query} {n}'} for n in range(20)]


class SlowSource(HealthySource):
    prefix = None
    display_name = 'Lenta'

    def __init__(self):
        super().__init__(delay=1.5)


class DeadSource(HealthySource):
    prefix = None
    display_name = 'Fora do ar'

    def streams_for_id(self, kind, identifier):
        time.sleep(0.2)
        raise OSError('origem fora do ar')

    def search(self, kind, query):
        time.sleep(0.2)
        raise OSError('origem fora do ar')


class LockedSource(HealthySource):
    """Segura um lock próprio durante I/O, como as fontes serializadas reais."""

    prefix = None
    display_name = 'Com lock'
    serialized = True

    def __init__(self):
        super().__init__(delay=0.05)
        self._lock = threading.RLock()

    def streams_for_id(self, kind, identifier):
        with self._lock:
            time.sleep(2.0)
            return [{'url': 'https://example.com/locked.mp4', 'title': '720p'}]


def percentile(times, fraction):
    if not times:
        return 0.0
    ordered = sorted(times)
    return ordered[max(0, min(len(ordered) - 1, int(len(ordered) * fraction) - 1))]


def run_scenario(name, sources, clients=40, rounds=4, stagger=0.0):
    app = create_app(sources)
    # O limite por IP não é o objeto deste teste: quem deve cortar carga aqui é
    # a admissão (portões + disjuntores), não o rate limit local.
    app.config.update(STREAM_RATE_LIMIT=10_000_000, METADATA_RATE_LIMIT=10_000_000,
                      GLOBAL_RATE_LIMIT=10_000_000,
                      GLOBAL_RATE_LIMIT_IDLE=10_000_000)
    # Aquecimento: deixa uma meta em cache para provar que acerto não entra na fila.
    warm = app.test_client()
    warm.get('/meta/movie/fake:1.json')
    warm.get('/manifest.json')

    latencies = {'stream': [], 'meta_cached': [], 'health': []}
    statuses = {}
    lock = threading.Lock()
    stop = threading.Event()
    rss_before = _rss_mb()
    # ``admission``/``/status.json`` existem na versão com proteção de carga;
    # o script também roda na anterior para permitir a comparação antes/depois.
    admission = app.extensions.get('admission')
    samples = {'peak': 0.0, 'saturated': 0, 'total': 0}

    def sampler():
        # Ocupação medida *durante* a carga (o /status do fim já está ocioso).
        while not stop.is_set():
            value = admission.occupancy()
            samples['total'] += 1
            samples['peak'] = max(samples['peak'], value)
            if admission.saturated:
                samples['saturated'] += 1
            time.sleep(0.005)

    sampler_thread = (threading.Thread(target=sampler, daemon=True)
                      if admission is not None else None)
    if sampler_thread is not None:
        sampler_thread.start()

    def probe():
        client = app.test_client()
        while not stop.is_set():
            for label, path in (('health', '/health'), ('meta_cached', '/meta/movie/fake:1.json')):
                start = time.perf_counter()
                response = client.get(path)
                elapsed = (time.perf_counter() - start) * 1000
                with lock:
                    latencies[label].append(elapsed)
                    statuses[f'{label}:{response.status_code}'] = \
                        statuses.get(f'{label}:{response.status_code}', 0) + 1
            # Sonda cadenciada (~50 req/s): sem isso ela mesma vira a carga e a
            # comparação entre versões mede o loop da sonda, não o backend.
            time.sleep(0.02)

    def worker(index):
        client = app.test_client()
        if stagger:
            # Tráfego real não chega todo no mesmo milissegundo: o escalonamento
            # mostra a diferença entre rajada pura e procura espalhada.
            time.sleep(index * stagger)
        for round_index in range(rounds):
            path = f'/stream/movie/tt{1000 + index + round_index}.json'
            start = time.perf_counter()
            response = client.get(path)
            elapsed = (time.perf_counter() - start) * 1000
            with lock:
                latencies['stream'].append(elapsed)
                statuses[f'stream:{response.status_code}'] = \
                    statuses.get(f'stream:{response.status_code}', 0) + 1

    prober = threading.Thread(target=probe, daemon=True)
    started = time.perf_counter()
    prober.start()
    threads = [threading.Thread(target=worker, args=(index,)) for index in range(clients)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    wall = time.perf_counter() - started
    stop.set()
    prober.join(5)
    if sampler_thread is not None:
        sampler_thread.join(5)

    status_response = app.test_client().get('/status.json')
    snapshot = status_response.json if status_response.status_code == 200 else None
    total = sum(count for key, count in statuses.items() if key.startswith('stream:'))
    refused = statuses.get('stream:503', 0)
    print(f'\n== {name} ==')
    print(f'  requisições de /stream     : {total} em {wall:.2f}s ({total / wall:.1f}/s)')
    print('  status                     : '
          + ', '.join(f'{key.split(":")[1]}={count}' for key, count in sorted(statuses.items())
                      if key.startswith('stream:')))
    print(f'  /stream  p50/p95/max       : {percentile(latencies["stream"], .5):7.1f} / '
          f'{percentile(latencies["stream"], .95):7.1f} / {max(latencies["stream"], default=0):7.1f} ms')
    print(f'  /health  p50/p95/max       : {percentile(latencies["health"], .5):7.1f} / '
          f'{percentile(latencies["health"], .95):7.1f} / {max(latencies["health"], default=0):7.1f} ms')
    print(f'  /meta cacheado p95/max     : {percentile(latencies["meta_cached"], .95):7.1f} / '
          f'{max(latencies["meta_cached"], default=0):7.1f} ms  '
          f'(200={statuses.get("meta_cached:200", 0)}, 503={statuses.get("meta_cached:503", 0)})')
    print(f'  recusas sob pressão        : {refused}/{total} '
          f'({(refused / total * 100 if total else 0):.1f}%) — 503 + Retry-After, sem fila')
    if snapshot is None:
        print('  telemetria                 : indisponível nesta versão (sem /status.json)')
        print(f'  RSS                        : {rss_before:.0f} → {_rss_mb():.0f} MB')
        return None
    saturated_share = samples['saturated'] / samples['total'] * 100 if samples['total'] else 0
    print(f'  ocupação durante a carga   : pico {samples["peak"]:.2f} | '
          f'{saturated_share:.0f}% do tempo saturado | latência EWMA {snapshot["latency"]["ewma_seconds"]}s')
    print('  fila nos portões           : ' + ', '.join(
        f'{key}: esperando={value["waiting"]}/{value["max_waiters"]}'
        for key, value in snapshot['gates'].items()))
    print('  portões                    : ' + ', '.join(
        f'{key}={value["in_flight"]}/{value["capacity"]} '
        f'(admitidos={value["admitted"]}, negados={value["denied"]})'
        for key, value in snapshot['gates'].items()))
    print('  pools                      : ' + ', '.join(
        f'{key.split("_")[0]}={value["in_flight"]} (rejeitados={value["rejected"]})'
        for key, value in snapshot['pools'].items()))
    open_breakers = {key: value for key, value in snapshot['breakers'].items()
                     if value['state'] != 'closed' or value['shed']}
    print(f'  disjuntores                : {open_breakers or "todos fechados"}')
    print(f'  RSS                        : {rss_before:.0f} → {_rss_mb():.0f} MB')
    return snapshot


SCENARIOS = {
    'rajada': lambda: [HealthySource(), HealthySource(), HealthySource()],
    # 40 clientes chegando ao longo de ~4 s (~10 chegadas/s): o padrão de uso
    # real. Aqui a expectativa é atender quase tudo, não recusar.
    'espalhada': (lambda: [HealthySource(), HealthySource(), HealthySource()],
                  {'stagger': 0.1}),
    'lenta': lambda: [HealthySource(), SlowSource(), HealthySource()],
    'queda': lambda: [HealthySource(), DeadSource(), HealthySource()],
    'serializada': lambda: [HealthySource(), LockedSource(), HealthySource()],
}


def main():
    wanted = sys.argv[1] if len(sys.argv) > 1 else None
    names = [wanted] if wanted in SCENARIOS else list(SCENARIOS)
    print('== sobrecarga: 40 clientes simultâneos, 4 requisições cada ==')
    for name in names:
        entry = SCENARIOS[name]
        factory, options = entry if isinstance(entry, tuple) else (entry, {})
        run_scenario(name, factory(), **options)


if __name__ == '__main__':
    main()
