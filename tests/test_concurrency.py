"""Regressão: uma chamada lenta não deve impedir o health de responder."""
import importlib.util
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen


@unittest.skipUnless(importlib.util.find_spec('gunicorn'), 'Gunicorn não instalado')
class ConcurrentServerTest(unittest.TestCase):
    def test_threaded_worker_serves_health_while_source_is_blocked(self):
        root = Path(__file__).resolve().parents[1]
        render_yaml = (root / 'render.yaml').read_text()
        # O teste guarda o essencial: gthread, um worker e tempo por
        # requisição definido.
        self.assertIn('--worker-class gthread --workers 1 --threads 16 --timeout 60', render_yaml)
        self.assertIn('--worker-tmp-dir /dev/shm', render_yaml)
        self.assertIn('--keep-alive 65', render_yaml)
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            # A fonte só termina quando o teste libera o marcador: sem rede externa.
            (tmp / 'fixture_app.py').write_text('''
import os, time
from pathlib import Path
from app import create_app
class SlowSource:
    prefix = None
    def streams_for_id(self, kind, identifier):
        Path(os.environ["HOLD_STARTED"]).touch()
        deadline = time.monotonic() + 10
        while not Path(os.environ["HOLD_RELEASE"]).exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        return []
app = create_app([SlowSource()])
''')
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', 0))
                port = sock.getsockname()[1]
            env = {**os.environ, 'PYTHONPATH': str(root), 'HOLD_STARTED': str(tmp / 'started'),
                   'HOLD_RELEASE': str(tmp / 'release'), 'TRUST_PROXY_HOPS': '0'}
            proc = subprocess.Popen([sys.executable, '-m', 'gunicorn', '--bind', f'127.0.0.1:{port}',
                                     '--worker-class', 'gthread', '--workers', '1', '--threads', '6',
                                     'fixture_app:app'], cwd=directory, env=env,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                base = f'http://127.0.0.1:{port}'
                deadline = time.monotonic() + 10
                while True:
                    try:
                        with urlopen(base + '/health', timeout=1) as response:
                            self.assertEqual(response.status, 200)
                        break
                    except (URLError, OSError):
                        if time.monotonic() >= deadline or proc.poll() is not None:
                            self.fail('Gunicorn não iniciou')
                        time.sleep(0.02)
                errors = []
                def slow_request():
                    try:
                        with urlopen(base + '/stream/movie/tt123.json', timeout=12) as response:
                            response.read()
                    except Exception as exc:
                        errors.append(exc)
                thread = threading.Thread(target=slow_request)
                thread.start()
                deadline = time.monotonic() + 5
                while not (tmp / 'started').exists():
                    if time.monotonic() >= deadline:
                        self.fail('Fonte lenta não iniciou')
                    time.sleep(0.01)
                # O stream continua bloqueado enquanto a requisição leve conclui.
                with urlopen(base + '/health', timeout=2) as response:
                    self.assertEqual(response.status, 200)
                self.assertTrue(thread.is_alive())
                (tmp / 'release').touch()
                thread.join(timeout=5)
                self.assertFalse(thread.is_alive())
                self.assertFalse(errors)
            finally:
                (tmp / 'release').touch()
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
