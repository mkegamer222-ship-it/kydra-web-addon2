import os

PLAYLIST_URL = 'https://textdb.online/1jD0sA9uE2gW8iO5nP7rT4kx9vK7mQ2pL8zN5wR4tY6bH3c'
DEFAULT_UA = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
    '(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36'
)
MAX_PLAYLIST_BYTES = 2_000_000
MAX_RELAY_BYTES = 16_000_000
RELAY_TIMEOUT = 12
PAGE_SIZE = 200
CACHE_TTL = 300


def _allowed_hosts():
    values = os.environ.get('LIVE_RELAY_ALLOWED_HOSTS', 'zuply.top')
    return {value.strip().lower().rstrip('.') for value in values.split(',') if value.strip()}


RELAY_ALLOWED_HOSTS = _allowed_hosts()
