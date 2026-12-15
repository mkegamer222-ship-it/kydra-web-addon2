"""Utilitários dos testes do adaptador Poseidon (nenhuma chamada externa)."""
import base64
import json

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from app.providers.poseidon.client import AES_IV, AES_KEY


def encrypted_json(payload):
    """Envelope de sucesso: JSON -> AES-256-CBC/PKCS7 -> Base64."""
    plain = json.dumps(payload, separators=(',', ':')).encode('utf-8')
    padder = padding.PKCS7(128).padder()
    padded = padder.update(plain) + padder.finalize()
    encryptor = Cipher(algorithms.AES(AES_KEY), modes.CBC(AES_IV)).encryptor()
    return base64.b64encode(encryptor.update(padded) + encryptor.finalize())


def plain_response(payload):
    """Envelope de erro da API (JSON puro), na interface de resposta urllib."""
    raw = json.dumps(payload).encode('utf-8')

    class Response:
        status = 200

        def read(self, size=-1):
            return raw if size < 0 else raw[:size]

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False
    return Response()


def plain_response_encrypted(payload):
    """Envelope de sucesso, na interface de resposta urllib."""
    raw = encrypted_json(payload)

    class Response:
        status = 200

        def read(self, size=-1):
            return raw if size < 0 else raw[:size]

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False
    return Response()


def plain_response_bytes(raw):
    """Resposta já serializada, na interface de resposta urllib."""
    class Response:
        status = 200

        def read(self, size=-1):
            return raw if size < 0 else raw[:size]

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False
    return Response()
