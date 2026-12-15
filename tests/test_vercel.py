import json
from pathlib import Path
import tomllib

from app import create_app


def test_vercel_entrypoint_and_configuration():
    config = json.loads(Path('vercel.json').read_text())
    pyproject = tomllib.loads(Path('pyproject.toml').read_text())
    assert pyproject['tool']['vercel']['entrypoint'] == 'wsgi:app'
    requirements = Path('requirements.txt').read_text().splitlines()
    assert set(pyproject['project']['dependencies']) == set(requirements)
    assert 'rewrites' not in config
    assert config['functions']['wsgi.py']['includeFiles'] == 'app/**'
    from wsgi import app
    assert app is not None


def test_public_static_matches_flask_assets():
    source = Path('app/static')
    public = Path('public/static')
    for path in source.rglob('*'):
        if path.is_file():
            assert (public / path.relative_to(source)).read_bytes() == path.read_bytes()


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
    assert client.get('/not-a-route', headers=headers).status_code == 404
