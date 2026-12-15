"""Diagnóstico opcional de corpos HTTP por categoria, sem registrar URLs ou IPs."""
import threading
import time


class BandwidthMeter:
    def __init__(self, logger, interval=300, clock=time.monotonic):
        self.logger, self.interval, self.clock = logger, interval, clock
        self.started = clock()
        self.lock = threading.Lock()
        self.groups = {}

    @staticmethod
    def category(path):
        if path == '/':
            return 'home'
        if path == '/manifest.json':
            return 'manifest'
        # Nomes fixos apenas; nunca registrar caminhos ou nomes arbitrários.
        known_images = {'/static/img/kydra-logo.png': 'logo',
                        '/static/img/hero-green.webp': 'hero',
                        '/static/img/kydra-icon-192.png': 'icone'}
        if path in known_images:
            return known_images[path]
        for prefix, label in (('/static/img/', 'imagens'), ('/static/', 'estaticos'),
                              ('/meta/', 'meta'), ('/catalog/', 'catalogo'),
                              ('/stream/', 'stream')):
            if path.startswith(prefix):
                return label
        return 'outros'

    def record(self, path, method, response):
        # Content-Length conta o corpo depois da compressão, não cabeçalhos/TLS.
        # Não consumir iteradores/arquivos para não alterar a resposta.
        bodyless = method == 'HEAD' or response.status_code in (204, 304) or 100 <= response.status_code < 200
        length = 0 if bodyless else response.content_length
        with self.lock:
            counts = self.groups.setdefault(self.category(path), [0, 0, 0, 0, 0, 0, 0])
            counts[0] += 1
            counts[1] += max(0, length) if length is not None else 0
            counts[2] += length is None
            counts[3] += response.status_code == 304
            encoding = response.headers.get('Content-Encoding', '').lower()
            index = {'br': 4, 'gzip': 5}.get(encoding, 6)
            counts[index] += max(0, length) if length is not None else 0
            now = self.clock()
            if now - self.started < self.interval:
                return
            elapsed, groups = now - self.started, self.groups
            self.started, self.groups = now, {}
        details = ' '.join(f'{name}:req={v[0]},bytes={v[1]},sem_tamanho={v[2]},304={v[3]},'
                           f'br={v[4]},gzip={v[5]},outros={v[6]}'
                           for name, v in sorted(groups.items()))
        self.logger.warning('Banda HTTP estimada: periodo=%.0fs %s', elapsed, details)


def install_bandwidth_meter(app):
    meter = BandwidthMeter(app.logger)
    app.extensions['bandwidth_meter'] = meter

    @app.after_request
    def count_response(response):
        from flask import request
        meter.record(request.path, request.method, response)
        return response
