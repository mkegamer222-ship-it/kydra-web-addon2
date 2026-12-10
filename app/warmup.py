"""Aquecimento opcional do processo no boot (``KYDRA_WARMUP=1``).

Elimina a latência do primeiro usuário: sessão da fonte ZapZap, playlist de
canais ao vivo e conexão/TLS do Cinemeta passam a existir antes da primeira
requisição real. Desligado por padrão — nenhum teste liga a rede.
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
            # 1) Cinemeta: resolve DNS + handshake TLS e popula o cache lru.
            try:
                cinemeta.lookup('movie', 'tt0133093')
            except Exception:
                logger.info('Warm-up do Cinemeta ignorado')
            # 2) Fontes: sessão ZapZap e playlist de canais.
            for source in app.config.get('SOURCES', ()):
                if getattr(source, 'supports_tv', False) and callable(getattr(source, 'catalog', None)):
                    try:
                        source.catalog('tv')
                    except Exception:
                        logger.info('Warm-up da playlist de canais ignorado')
                if hasattr(source, '_get_client'):
                    try:
                        source._get_client()
                    except Exception:
                        logger.info('Warm-up da sessão da fonte ignorado')
        except Exception:
            logger.exception('Warm-up falhou (não crítico)')

    thread = threading.Thread(target=run, daemon=True, name='kydra-warmup')
    thread.start()
    return thread
