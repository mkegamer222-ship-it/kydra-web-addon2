import base64
import unittest
from unittest.mock import Mock

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from app.providers.zapptv.client import AES_KEY, ZappTV
from app.providers.zapptv.reference import zapptv_pb2 as pb


class Response:
    status = 200

    def __init__(self, body):
        self.body = body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class ZappTVClientTest(unittest.TestCase):
    def test_raw_uses_the_injected_pooled_http_opener(self):
        client = ZappTV()
        client.timeout = 6
        client.token = 'session-token'
        client.guest_id = 'guest-id'
        opener = Mock(return_value=Response(b'body'))
        client._open = opener

        status, body, url = client.raw('video/detail?id=123')

        self.assertEqual((status, body), (200, b'body'))
        self.assertTrue(url.endswith('/video/detail?id=123'))
        request, = opener.call_args.args
        self.assertEqual(opener.call_args.kwargs['timeout'], 6)
        self.assertEqual(request.get_header('Token'), 'session-token')
        self.assertEqual(request.get_header('Guestid'), 'guest-id')

    def test_api_decrypts_and_parses_the_protobuf_response(self):
        login = pb.LoginResponse(token='token-value', refreshtoken='refresh-value')
        plaintext = login.SerializeToString()
        padder = padding.PKCS7(128).padder()
        padded = padder.update(plaintext) + padder.finalize()
        encryptor = Cipher(algorithms.AES(AES_KEY), modes.ECB()).encryptor()
        ciphertext = encryptor.update(padded) + encryptor.finalize()
        response = pb.Response(
            code=200, message='OK', data=base64.b64encode(ciphertext), sign='response-signature')

        client = ZappTV()
        client.raw = Mock(return_value=(200, response.SerializeToString(), 'https://api.example/'))
        result = client.api('guest/login', 'LoginResponse')

        self.assertEqual(result['code'], 200)
        self.assertEqual(result['data'].token, 'token-value')
        self.assertEqual(result['data'].refreshtoken, 'refresh-value')

    def test_playback_parser_keeps_all_quality_tracks(self):
        client = ZappTV()
        client.api = Mock(return_value={
            'http': 200, 'code': 200, 'message': 'OK',
            'data': pb.Playback(streams=[
                pb.Playback_StreamTrack(url='https://example.com/master.m3u8',
                                       quality='720p', label='Auto', language='pt_BR'),
                pb.Playback_StreamTrack(url='https://example.com/master.m3u8',
                                       quality='1080p', label='Auto', language='pt_BR'),
            ]),
        })

        info = client.playback_info('123', audio='pt_BR')

        self.assertEqual([stream['quality'] for stream in info['streams']], ['720p', '1080p'])
        self.assertEqual([stream['language'] for stream in info['streams']], ['pt_BR', 'pt_BR'])
        self.assertEqual(len(info['streams']), 2)
        self.assertIn('audioLang=pt_BR', client.api.call_args.args[0])

    def test_client_does_not_expose_media_url_signing_or_segment_fetching(self):
        client = ZappTV()
        self.assertFalse(hasattr(client, 'sign_media_url'))
        self.assertFalse(hasattr(client, 'fetch_media'))


if __name__ == '__main__':
    unittest.main()
