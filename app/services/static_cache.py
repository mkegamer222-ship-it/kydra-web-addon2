"""URLs de ativos conhecidos com versão derivada do conteúdo."""
import hashlib
from pathlib import Path

from flask import request, url_for

# Somente arquivos usados na página; URLs antigas continuam funcionando.
ASSETS = ('css/home.css', 'js/home.js', 'img/hero-green.webp', 'img/kydra-icon-192.png')
IMMUTABLE_MAX_AGE = 365 * 24 * 60 * 60


def install_static_cache(app):
    root = Path(app.static_folder)
    versions = {name: hashlib.sha256((root / name).read_bytes()).hexdigest()[:20]
                for name in ASSETS}
    app.extensions['static_asset_versions'] = versions

    @app.template_global()
    def versioned_static(filename):
        return url_for('static', filename=filename, v=versions[filename])

    @app.after_request
    def cache_versioned_static(response):
        if (request.endpoint == 'static' and request.method in ('GET', 'HEAD')
                and response.status_code in (200, 304)):
            filename = (request.view_args or {}).get('filename')
            values = request.args.getlist('v')
            # Nunca dar TTL longo a uma versão errada ou a caminhos arbitrários.
            if filename in versions and values == [versions[filename]]:
                response.headers['Cache-Control'] = f'public, max-age={IMMUTABLE_MAX_AGE}, immutable'
        return response
