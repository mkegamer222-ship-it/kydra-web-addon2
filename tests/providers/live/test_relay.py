import unittest

from app.providers.live.relay import (
    RelayPayloadError,
    RelayUpstreamError,
    allowed_media_url,
    allowed_redirect_url,
    decode_payload,
    encode_payload,
    relay_content,
    relay_path,
    rewrite_playlist,
)


class FakeResponse:
    def __init__(self, body, content_type='', status=200, final_url=''):
        self._body = body
        self._url = final_url
        self.status = status
        self.headers = {'Content-Type': content_type} if content_type else {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, limit=-1):
        return self._body if limit < 0 else self._body[:limit]

    def geturl(self):
        return self._url


class LiveRelayTest(unittest.TestCase):
    def test_payload_roundtrip_and_paths(self):
        url = 'http://zuply.top/user/pass/100.m3u8?token=abc'
        payload = encode_payload(url)
        self.assertEqual(decode_payload(payload), url)
        self.assertEqual(relay_path(url), f'/hls/seg/{payload}')
        self.assertEqual(relay_path(url, playlist=True), f'/hls/{payload}.m3u8')

    def test_payload_and_url_validation(self):
        self.assertTrue(allowed_media_url('http://186.233.119.226/hls/token'))
        for value in ('***', 'not_valid', 'a' * 9000):
            with self.assertRaises(RelayPayloadError):
                decode_payload(value)
        for url in (
            'https://example.com/video.m3u8',
            'http://127.0.0.1/video.m3u8',
            'http://zuply.top:8080/video.m3u8',
            'http://user:pass@zuply.top/video.m3u8',
            'javascript:alert(1)',
        ):
            self.assertFalse(allowed_media_url(url))
            with self.assertRaises(RelayPayloadError):
                encode_payload(url)

    def test_playlist_rewrites_variants_segments_and_uri_attributes(self):
        text = '\n'.join([
            '#EXTM3U',
            '#EXT-X-STREAM-INF:BANDWIDTH=1000',
            'variant.m3u8',
            '#EXT-X-KEY:METHOD=AES-128,URI="key.bin"',
            '#EXTINF:4.0,',
            'segment.ts',
        ])
        rewritten = rewrite_playlist(text, 'http://zuply.top/user/pass/master.m3u8')
        lines = rewritten.splitlines()
        self.assertTrue(lines[2].startswith('/hls/seg/'))
        self.assertIn('URI="/hls/seg/', lines[3])
        self.assertTrue(lines[5].startswith('/hls/seg/'))
        self.assertIn('zuply.top', decode_payload(lines[2].rsplit('/', 1)[1]))

    def test_relay_content_rewrites_playlists(self):
        url = 'http://zuply.top/user/pass/master.m3u8'
        body = b'#EXTM3U\n#EXTINF:4.0,\nsegment.ts\n'
        response = FakeResponse(body, 'application/vnd.apple.mpegurl', final_url=url)
        content, content_type, cache = relay_content(
            encode_payload(url), lambda request, timeout: response)
        self.assertIn(b'/hls/seg/', content)
        self.assertEqual(content_type, 'application/vnd.apple.mpegurl')
        self.assertEqual(cache, 'no-store')

    def test_relay_content_returns_segments(self):
        url = 'http://zuply.top/user/pass/segment.ts'
        body = b'\x47' + b'\x00' * 187
        response = FakeResponse(body, 'video/mp2t', final_url=url)
        content, content_type, cache = relay_content(
            encode_payload(url), lambda request, timeout: response)
        self.assertEqual(content, body)
        self.assertEqual(content_type, 'video/mp2t')
        self.assertEqual(cache, 'public, max-age=14400')

    def test_upstream_failures_are_wrapped(self):
        url = 'http://zuply.top/user/pass/master.m3u8'
        response = FakeResponse(b'', status=403, final_url=url)
        with self.assertRaises(RelayUpstreamError):
            relay_content(encode_payload(url), lambda request, timeout: response)

    def test_public_ip_redirect_is_allowed_and_used_as_playlist_base(self):
        url = 'http://zuply.top/user/pass/master.m3u8'
        response = FakeResponse(b'#EXTM3U\n#EXTINF:4.0,\n/hls/token\n',
                                'application/vnd.apple.mpegurl',
                                final_url='http://186.233.119.226/auth/token')
        self.assertTrue(allowed_redirect_url('http://186.233.119.226/auth/token'))
        content, _, _ = relay_content(encode_payload(url), lambda request, timeout: response)
        segment_path = content.decode().splitlines()[-1]
        self.assertTrue(segment_path.startswith('/hls/seg/'))
        self.assertEqual(decode_payload(segment_path.rsplit('/', 1)[1]),
                         'http://186.233.119.226/hls/token')

    def test_disallowed_redirect_is_rejected(self):
        url = 'http://zuply.top/user/pass/master.m3u8'
        response = FakeResponse(b'#EXTM3U\n', 'application/vnd.apple.mpegurl',
                                final_url='http://127.0.0.1/master.m3u8')
        self.assertFalse(allowed_redirect_url('http://127.0.0.1/master.m3u8'))
        with self.assertRaises(RelayUpstreamError):
            relay_content(encode_payload(url), lambda request, timeout: response)


if __name__ == '__main__':
    unittest.main()
