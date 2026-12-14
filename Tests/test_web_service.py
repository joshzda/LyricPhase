"""在独立回环端口验证 Safari 资源和配对边界，不连接真实播放器。"""

import unittest
from http.client import HTTPConnection
from threading import Thread
from unittest.mock import patch

from bridge_fixture import playback, server


class WebServiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.service = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        cls.worker = Thread(target=cls.service.serve_forever, args=(0.02,))
        cls.worker.start()

    @classmethod
    def tearDownClass(cls):
        cls.service.shutdown()
        cls.service.server_close()
        cls.worker.join()

    def request(self, path, headers=None, body=None):
        conn = HTTPConnection(*self.service.server_address, timeout=2)
        try:
            conn.request('GET' if body is None else 'POST', path, body, headers or {})
            response = conn.getresponse()
            return response.status, response.headers, response.read()
        finally:
            conn.close()

    def test_remote_page_and_static_assets(self):
        for path, filename in [
            ('/', 'index.html'),
            ('/player.js', 'player.js'),
            ('/style.css', 'style.css'),
            ('/grain.png', 'grain.png'),
            ('/icon.png', 'icon.png'),
        ]:
            status, headers, data = self.request(path)
            self.assertEqual(status, 200)
            self.assertEqual(data, (server.WEB / filename).read_bytes())
            self.assertEqual(headers['Cache-Control'], 'no-store')

    def test_safari_awake_video_range_requests(self):
        video = (server.WEB / 'awake.mp4').read_bytes()
        for header, first, last in [
            ('bytes=0-1', 0, 1),
            ('bytes=4-', 4, len(video) - 1),
            ('bytes=-10', len(video) - 10, len(video) - 1),
        ]:
            status, headers, data = self.request('/awake.mp4', {'Range': header})
            self.assertEqual(status, 206)
            self.assertEqual(headers['Content-Range'], f'bytes {first}-{last}/{len(video)}')
            self.assertEqual(data, video[first : last + 1])
        status, headers, data = self.request('/awake.mp4', {'Range': 'bytes=20-2'})
        self.assertEqual((status, data), (416, b''))
        self.assertEqual(headers['Content-Range'], f'bytes */{len(video)}')

    def test_pairing_before_any_player_lookup(self):
        with patch.object(playback, 'target') as target:
            for path in ['/api/state', '/api/queue', '/api/mode', '/art/key', '/lyrics/qq/42']:
                self.assertEqual(self.request(path)[0], 401)
            self.assertEqual(self.request('/api/control/next', body=b'')[0], 403)
            headers = {'X-Grain-Request': '1'}
            self.assertEqual(self.request('/api/control/queue', headers, b'{}')[0], 401)
            self.assertEqual(self.request('/api/pair', headers, b'999999')[0], 403)
            status, response, data = self.request('/api/pair', headers, server.PIN.encode())
            self.assertEqual((status, data), (200, b'{}'))
            self.assertIn('HttpOnly', response['Set-Cookie'])
            self.assertIn('SameSite=Strict', response['Set-Cookie'])
            target.assert_not_called()
            target.return_value = ('waiting', 'new')
            cookie = response['Set-Cookie'].split(';')[0]
            self.assertEqual(self.request('/api/state', {'Cookie': cookie})[0], 200)

    def test_qq_lyrics_and_art_check_for_a_player_switch(self):
        with (
            patch.object(playback.player, 'state', return_value=dict(key='song', mid='42', albumMid='1')),
            patch.object(server, 'lyrics', return_value=[[0, '旧歌词']]),
            patch.object(server, 'cover', return_value=('image/jpeg', b'old')),
        ):
            for path in ('/lyrics/qq/42', '/art/song'):
                with patch.object(playback, 'target', side_effect=[('qq', 'q'), ('netease', 'n')]):
                    status, _, data = self.request(path, {'Cookie': 'grain=test'})
                    self.assertEqual((status, data), (404, b'{}'))
