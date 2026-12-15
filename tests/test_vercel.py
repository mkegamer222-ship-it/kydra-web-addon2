import importlib
import json
from pathlib import Path

from app import create_app


def test_vercel_entrypoint_and_configuration():
    config = json.loads(Path('vercel.json').read_text())
    assert config['rewrites'] == [{'source': '/(.*)', 'destination': '/api/index'}]
    assert config['functions']['api/index.py']['includeFiles'] == 'app/**'
    assert importlib.import_module('api.index').app is not None


def test_vercel_routes_and_https_links(monkeypatch):
    monkeypatch.setenv('VERCEL', '1')
    monkeypatch.delenv('RENDER_EXTERNAL_URL', raising=False)
    app = create_app(sources=[])
    client = app.test_client()
    headers = {'Host': 'example.vercel.app', 'X-Forwarded-Proto': 'https'}
    assert client.get('/health', headers=headers).status_code == 200
    assert client.get('/', headers=headers).status_code == 200
    assert client.get('/static/css/home.css', headers=headers).status_code == 200
    manifest = client.get('/manifest.json', headers=headers)
    assert manifest.status_code == 200
    assert manifest.json['logo'].startswith('https://example.vercel.app/')
