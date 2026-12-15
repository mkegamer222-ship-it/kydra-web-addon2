import base64
import json
import time
import unittest
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from app.providers.carnavalflicks.client import (
    APP_MARKET, CHANNEL, DEFAULT_LANGUAGE_ID, HOSTS, PACKAGE_NAME,
    PLAYBACK_FALLBACK_RESOLUTION, PLAYBACK_RESOLUTION, CarnavalClient,
    _derive_aes_key, decrypt_response,
)


SECURITY_KEY = base64.b64encode(b'0123456789').decode('ascii')


class Response:
    status = 200

    def __init__(self, body):
        self.body = body

    def read(self, size=-1):
        return self.body if size < 0 else self.body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def encrypted_json(payload):
    key = _derive_aes_key(SECURITY_KEY)
    plain = json.dumps(payload, separators=(',', ':')).encode('utf-8')
    padder = padding.PKCS7(128).padder()
    padded = padder.update(plain) + padder.finalize()
    encryptor = Cipher(algorithms.AES(key), modes.CBC(key)).encryptor()
    ciphertext = encryptor.update(padded) + encryptor.finalize()
    return base64.b64encode(ciphertext)


class CarnavalClientTest(unittest.TestCase):
    def test_decrypts_plain_json_and_aes_encrypted_json(self):
        payload = {'code': 200, 'msg': 'OK', 'data': {'name': 'Exemplo'}}
        self.assertEqual(decrypt_response(json.dumps(payload).encode(), SECURITY_KEY), payload)
        self.assertEqual(decrypt_response(encrypted_json(payload), SECURITY_KEY), payload)

    def test_rejects_unapproved_hosts(self):
        with self.assertRaises(ValueError):
            CarnavalClient(host='https://untrusted.example')

    def test_request_sends_common_query_headers_and_encrypted_post_body(self):
        payload = {'code': 200, 'msg': 'OK', 'data': {'videoUrl': 'https://example.com/free.m3u8'}}
        opener = Mock(return_value=Response(encrypted_json(payload)))
        client = CarnavalClient(host=HOSTS[0], opener=opener)
        client._security_keys[HOSTS[0]] = (SECURITY_KEY, time.monotonic())

        result = client.request('POST', 'test/play', query={'contentLang': 'en-US'},
                                body={'movieId': '123', 'resolution': '2'})

        self.assertEqual(result, payload)
        opener.assert_called_once()
        request = opener.call_args.args[0]
        self.assertEqual(opener.call_args.kwargs['timeout'], client.timeout)
        self.assertEqual(request.get_method(), 'POST')
        query = parse_qs(urlsplit(request.full_url).query)
        self.assertEqual(query['clientType'], ['1'])
        self.assertEqual(query['packageName'], [PACKAGE_NAME])
        self.assertEqual(query['channel'], [CHANNEL])
        self.assertEqual(query['lang'], ['en-US'])
        self.assertEqual(query['contentLang'], ['en-US'])
        self.assertEqual(request.get_header('Version'), '2.1.3')
        self.assertEqual(request.get_header('Channel'), CHANNEL)
        self.assertEqual(request.get_header('Content-type'), 'application/json')
        self.assertTrue(request.get_header('Timestamp').isdigit())
        self.assertTrue(request.get_header('Nonce'))
        self.assertEqual(json.loads(request.data), {'movieId': '123', 'resolution': '2'})

    def test_security_key_is_cached_and_search_accepts_movie_rows(self):
        client = CarnavalClient(host=HOSTS[0])
        client.request = Mock(return_value={
            'code': 200,
            'data': {'movies': [{'id': 123, 'title': 'Exemplo'}]},
        })

        rows = client.search_items('Exemplo', count=8)

        self.assertEqual(rows, [{'id': 123, 'title': 'Exemplo'}])
        path, = client.request.call_args.args[1:2]
        self.assertEqual(path, 'film-api/v2.1.2/movie/searchByKeyword')
        self.assertEqual(client.request.call_args.kwargs['query']['size'], '8')
        self.assertEqual(client.request.call_args.kwargs['query']['appMarket'], APP_MARKET)

    def test_playback_prefers_1080p_and_accepts_720p_fallback(self):
        client = CarnavalClient(host=HOSTS[0])
        client.request = Mock(return_value={'code': 200, 'data': {'videoUrl': 'https://example.com/a.m3u8'}})

        client.playback_info('123', '456', language_id='1024')
        preferred_body = client.request.call_args.kwargs['body']
        self.assertEqual(preferred_body['resolution'], PLAYBACK_RESOLUTION)
        self.assertEqual(preferred_body['resolution'], '3')

        client.playback_info(
            '123', '456', language_id='1024', resolution=PLAYBACK_FALLBACK_RESOLUTION)

        args, kwargs = client.request.call_args
        self.assertEqual(args, ('POST', 'film-api/v2.0.7/movie/getVideo2'))
        body = kwargs['body']
        self.assertEqual(body['movieId'], '123')
        self.assertEqual(body['episodeId'], '456')
        self.assertEqual(body['resolution'], PLAYBACK_FALLBACK_RESOLUTION)
        self.assertEqual(body['resolution'], '2')
        self.assertEqual(body['languageId'], '1024')
        self.assertEqual(body['useVipCdn'], 'false')
        self.assertEqual(body['woolUser'], 'false')
        self.assertEqual(body['isNewUser'], 'false')
        self.assertEqual(DEFAULT_LANGUAGE_ID, '1024')

    def test_playback_rejects_unknown_resolution(self):
        client = CarnavalClient(host=HOSTS[0])
        client.request = Mock()

        with self.assertRaises(ValueError):
            client.playback_info('123', '456', resolution='2160')

        client.request.assert_not_called()

    def test_playback_rejects_non_numeric_source_ids(self):
        client = CarnavalClient(host=HOSTS[0])
        with self.assertRaises(ValueError):
            client.playback_info('123', 'not-an-id')


if __name__ == '__main__':
    unittest.main()
