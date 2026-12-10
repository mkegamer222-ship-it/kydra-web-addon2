"""Benchmark local dos endpoints do Kydra (sem acesso a fontes externas).

Uso: python scripts/benchmark.py [etiqueta]
Roda a suíte de rotas contra um app com fontes falsas e imprime latências
p50/p95 em milissegundos, mais a contagem de conexões aceitas por um
servidor local usado pelo teste de pooling (quando aplicável).
"""
import statistics
import sys
import time

from app import create_app


class BenchSource:
    prefix = 'kydra1'
    display_name = '⚡ ZapZap ⚡'

    def meta(self, kind, identifier):
        videos = [{'id': f'kydra1:{identifier}:1:{n}', 'title': f'Episódio {n}',
                   'season': 1, 'episode': n} for n in range(1, 101)]
        return {'id': f'kydra1:{identifier}', 'type': kind, 'name': 'Título de Teste',
                'poster': 'https://example.com/p.jpg', 'releaseInfo': '2024',
                'description': 'Descrição ' * 40, **({'videos': videos} if kind == 'series' else {})}

    def streams(self, kind, resid, season=None, episode=None):
        return [{'name': 'Kydra', 'title': '1080p', 'url': 'https://example.com/v.mp4'}]

    def search(self, kind, query):
        return [{'id': f'kydra1:{n}', 'type': kind, 'name': f'{query} {n}'} for n in range(1, 21)]


def measure(client, path, count, headers=None):
    times = []
    for _ in range(count):
        start = time.perf_counter()
        response = client.get(path, headers=headers or {})
        assert response.status_code == 200, (path, response.status_code)
        times.append((time.perf_counter() - start) * 1000)
    times.sort()
    p50 = statistics.median(times)
    p95 = times[max(0, int(len(times) * 0.95) - 1)]
    return p50, p95


def main():
    label = sys.argv[1] if len(sys.argv) > 1 else 'atual'
    app = create_app([BenchSource()])
    app.config['ENABLE_CATALOGS'] = True
    # O rate limit local existente (30 streams/min) não faz sentido no bench.
    app.config.update(STREAM_RATE_LIMIT=100000, METADATA_RATE_LIMIT=100000,
                      GLOBAL_RATE_LIMIT=100000, MEDIA_RATE_LIMIT=100000)
    client = app.test_client()

    scenarios = [
        ('GET /manifest.json', '/manifest.json', 200, None),
        ('GET / (home)', '/', 100, None),
        ('GET /health', '/health', 200, None),
        ('GET /meta/series (100 eps)', '/meta/series/kydra1:123.json', 100, None),
        ('GET /stream/movie (id)', '/stream/movie/kydra1:123.json', 100, None),
        ('GET /catalog busca', '/catalog/movie/kydra-search/search=Teste.json', 100, None),
        ('GET /manifest.json gzip', '/manifest.json', 200, {'Accept-Encoding': 'gzip'}),
        ('GET /meta/series gzip', '/meta/series/kydra1:123.json', 100, {'Accept-Encoding': 'gzip'}),
    ]
    print(f'== benchmark ({label}) ==')
    for name, path, count, headers in scenarios:
        # aquecimento
        client.get(path, headers=headers or {})
        p50, p95 = measure(client, path, count, headers)
        sample = client.get(path, headers=headers or {})
        print(f'{name:34s} p50={p50:7.3f}ms  p95={p95:7.3f}ms  '
              f'bytes={len(sample.data):7d}  enc={sample.headers.get("Content-Encoding", "-")}')


if __name__ == '__main__':
    main()
