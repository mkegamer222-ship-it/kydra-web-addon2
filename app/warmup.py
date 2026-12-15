"""Aquecimento opcional do processo no boot (``KYDRA_WARMUP=1``).

Elimina parte da latência do primeiro usuário: prepara Cinemeta e as conexões
externas de adaptadores que tenham sido explicitamente configurados. Desligado
por padrão — nenhum teste liga a rede.
"""
import logging
import os
import threading

logger = logging.getLogger(__name__)


def warmup_enabled():
    return os.environ.get('KYDRA_WARMUP', '').strip().lower() in ('1', 'true', 'yes', 'on')


def start_warmup(app):
    if not warmup_enabled():
        return None

    def run():
        try:
            from .services import cinemeta
            # Resolve DNS/TLS e aquece o cache IMDb antes da primeira requisição.
            try:
                cinemeta.lookup('movie', 'tt0133093')
            except Exception:
                logger.info('Warm-up do Cinemeta ignorado')
            # Adaptadores explícitos podem preparar uma sessão própria.
            for source in app.config.get('SOURCES', ()):
                initializer = getattr(source, 'warmup', None)
                if callable(initializer):
                    try:
                        initializer()
                    except Exception:
                        logger.info('Warm-up do adaptador ignorado')
                elif hasattr(source, '_get_client'):
                    try:
                        source._get_client()
                    except Exception:
                        logger.info('Warm-up do adaptador ignorado')
            # Disponibilidade inicial de cada fonte (mesma checagem barata do
            # /status.json), registrada no log para o deploy já nascer legível.
            health = getattr(app, 'extensions', {}).get('source_health')
            if callable(health):
                for row in health():
                    logger.info('Fonte %s: %s (%s) em %d ms',
                                row['name'], 'disponível' if row['available']
                                else 'indisponível' if row['available'] is False
                                else 'sem checagem',
                                row['detail'] or '-', row['checked_ms'])
        except Exception:
            logger.exception('Warm-up falhou (não crítico)')

    thread = threading.Thread(target=run, daemon=True, name='kydra-warmup')
    thread.start()
    return thread
