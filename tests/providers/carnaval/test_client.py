import base64
import io
import json
import unittest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.padding import PKCS7
from app.providers.carnaval.client import Client, _decode


class ClientTest(unittest.TestCase):
    def test_real_protocol_decrypt(self):
        key = b'0123456789T!BgJB'
        raw = json.dumps({'code': 200, 'data': {'rows': []}}).encode()
        p = PKCS7(128).padder(); padded = p.update(raw) + p.finalize()
        cipher = Cipher(algorithms.AES(key), modes.CBC(key)).encryptor()
        self.assertEqual(_decode(base64.b64encode(cipher.update(padded) + cipher.finalize()), key)['code'], 200)
        self.assertEqual(_decode(b'{"code":200}', key)['code'], 200)

    def test_requests_and_key_reuse(self):
        calls = []
        def opener(req, timeout):
            calls.append((req, timeout))
            if req.full_url.endswith('/getSecurityKey/1'):
                return io.BytesIO(json.dumps({'code': 200, 'data': base64.b64encode(b'0123456789').decode()}).encode())
            if 'searchByKeyword' in req.full_url:
                return io.BytesIO(b'{"code":200,"data":{"rows":[{"id":1}]}}')
            if 'getVideo2' in req.full_url:
                return io.BytesIO(b'{"code":200,"data":{"videoUrl":"https://example.com/v"}}')
            return io.BytesIO(b'{"code":200,"data":{"id":1}}')
        client = Client(opener)
        self.assertEqual(client.search('Filme')[0]['id'], 1)
        self.assertEqual(client.detail(1)['id'], 1)
        self.assertEqual(client.play(1, 2, 2, 1024)['videoUrl'], 'https://example.com/v')
        self.assertEqual(len(calls), 4)
        self.assertEqual(calls[-1][0].get_method(), 'POST')
        self.assertEqual(json.loads(calls[-1][0].data)['useVipCdn'], 'false')

    def test_cooldown_on_failure(self):
        calls = []
        def opener(req, timeout):
            calls.append(req)
            raise OSError('offline')
        client = Client(opener, clock=lambda: 100)
        with self.assertRaises(RuntimeError): client.search('Filme')
        self.assertEqual(len(calls), 6)
        with self.assertRaises(RuntimeError): client.search('Filme')
        self.assertEqual(len(calls), 6)
