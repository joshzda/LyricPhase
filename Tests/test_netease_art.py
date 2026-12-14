"""用内存中的图片响应检查网易云高清封面、离线恢复和曲目隔离。"""

import base64
import hashlib
import io
import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from types import SimpleNamespace
from unittest.mock import Mock, patch

import music
from bridge_fixture import playback, server


class ArtworkTests(unittest.TestCase):
    player = music.MUSIC['netease']
    url = 'http://p3.music.126.net/test/example.jpg?param=100y100'
    jpeg = b'\xff\xd8\xffalbum\xff\xd9'
    png = b'\x89PNG\r\n\x1a\ncoverIEND\xaeB\x60\x82'
    small = b'\xff\xd8\xffmedia\xff\xd9'

    def setUp(self):
        self.player._fetch_cover.cache_clear()
        server.media_cover.cache_clear()
        self.addCleanup(self.player._fetch_cover.cache_clear)
        self.addCleanup(server.media_cover.cache_clear)
        self.song = SimpleNamespace(mid='42', image_url=self.url)
        self.songs = [self.song]
        self.record = dict(title='歌曲', duration=99, artworkData=base64.b64encode(self.small).decode())
        self.key = music.track_key('netease', self.record, '42')
        self.state = dict(key=self.key, mid='42', albumMid='')
        self.media = self.replace(self.player, 'media', return_value=self.record)
        self.replace(self.player, 'match', return_value=('42', ''))
        self.replace(self.player, 'queue', return_value=SimpleNamespace(songs=self.songs))
        self.fetch = self.replace(music.urllib.request, 'urlopen', return_value=io.BytesIO(self.jpeg))

    def replace(self, obj, name, **args):
        op = patch.object(obj, name, **args)
        self.addCleanup(op.stop)
        return op.start()

    def cover(self):
        return server.cover('netease', self.key, '', '42')

    def test_existing_tab_switches_art_url_only_for_netease(self):
        def old_key(platform):
            return hashlib.sha256(json.dumps([platform, 'mid', '42']).encode()).hexdigest()[:32]

        self.assertNotEqual(old_key('netease'), self.key)
        self.assertEqual(self.key, music.track_key('netease', dict(self.record, playing=True), '42'))
        self.assertEqual(old_key('qq'), music.track_key('qq', self.record, '42'))

    def test_large_cover_before_media_and_shared_album_hit(self):
        self.assertEqual(self.cover(), ('image/jpeg', self.jpeg))
        self.songs.append(SimpleNamespace(mid='43', image_url=self.url))
        self.assertEqual(self.player.album_cover('43'), ('image/jpeg', self.jpeg))
        self.fetch.assert_called_once()
        self.assertEqual(
            self.fetch.call_args.args[0].full_url, 'https://p3.music.126.net/test/example.jpg?param=1024y1024'
        )
        self.media.assert_not_called()

    def test_network_recovery_replaces_thumbnail(self):
        self.fetch.side_effect = [TimeoutError(), io.BytesIO(self.png)]
        self.assertEqual(self.cover(), ('image/jpeg', self.small))
        self.assertEqual(self.cover(), ('image/png', self.png))
        self.assertEqual(self.fetch.call_count, 2)

    def test_invalid_or_oversize_data_never_cached(self):
        for b in [
            b'<html>',
            self.jpeg[:-2],
            self.png[:-1],
            self.jpeg[:3] + b'0' * (4 * 1024 * 1024) + self.jpeg[-2:],
        ]:
            self.fetch.return_value = io.BytesIO(b)
            self.assertEqual(self.cover(), ('image/jpeg', self.small))
        self.assertEqual(self.fetch.call_count, 4)

    def test_wrong_album_unknown_track_or_external_host_never_fetched(self):
        for url in [
            'https://p3.music.126.net.example.org/cover',
            'file:///cover',
            'https://example.net/cover',
            'https://p3.music.126.net@localhost/name',
            '',
        ]:
            self.song.image_url = url
            self.assertEqual(self.cover(), ('image/jpeg', self.small))
        self.song.image_url = self.url
        self.songs.append(SimpleNamespace(mid='42', image_url=self.url.replace('example', 'different')))
        with self.assertRaises(LookupError):
            self.player.album_cover('42')
        with self.assertRaises(LookupError):
            self.player.album_cover('')
        self.fetch.assert_not_called()

    def test_no_stale_system_thumbnail(self):
        self.fetch.side_effect = OSError()
        self.replace(self.player, 'match', return_value=('43', ''))
        with self.assertRaises(LookupError):
            self.cover()

    def request(self, authenticated=True):
        h = server.Handler.__new__(server.Handler)
        h.headers = {'Cookie': 'grain=test'} if authenticated else {}
        h.path = '/art/' + self.key + '?size=1024'
        h.send_data = Mock()
        h.do_GET()
        return h.send_data.call_args

    def test_auth_and_late_responses(self):
        sel = ('netease', 'n')
        self.assertEqual(self.request(False).args[0], 401)
        self.fetch.assert_not_called()
        with (
            patch.object(playback, 'target', side_effect=[sel, ('qq', 'q')]),
            patch.object(playback.player, 'state', return_value=self.state),
        ):
            self.assertEqual(self.request().args[0], 404)
        with (
            patch.object(playback, 'target', return_value=sel),
            patch.object(playback.player, 'state', side_effect=[self.state, dict(key='changed')]),
        ):
            self.assertEqual(self.request().args[0], 404)
        with (
            patch.object(playback, 'target', return_value=sel),
            patch.object(playback.player, 'state', return_value=self.state),
        ):
            r = self.request()
            self.assertEqual(r.args[:3], (200, self.jpeg, 'image/jpeg'))
            self.assertEqual(r.kwargs['cache'], 'no-store')

    def test_qq_keeps_media_artwork(self):
        qq = music.MUSIC['qq']
        key = music.track_key('qq', self.record, '42')
        with (
            patch.object(qq, 'media', return_value=self.record),
            patch.object(qq, 'match', return_value=('42', '')),
        ):
            self.assertEqual(server.cover('qq', key, '', '42'), ('image/jpeg', self.small))
        self.fetch.assert_not_called()
        self.media.assert_not_called()

    def test_netease_lyrics_recheck_track_and_target_after_loading(self):
        selected = 'netease', 'n'
        for other, key, status in [
            (('qq', 'q'), self.key, 404),
            (selected, 'new', 404),
            (selected, self.key, 200),
        ]:
            handler = server.Handler.__new__(server.Handler)
            handler.path = '/lyrics/netease/42'
            handler.headers = {'Cookie': 'grain=test'}
            handler.reply = Mock()
            with (
                patch.object(playback, 'target', side_effect=[selected, other]),
                patch.object(playback.player, 'state', side_effect=[self.state, dict(self.state, key=key)]),
                patch.object(server, 'lyrics', return_value=[[1, '当前句']]) as load,
            ):
                handler.do_GET()
                load.assert_called_once_with('netease', '42')
            handler.reply.assert_called_once_with(status, [[1, '当前句']] if status == 200 else {})

    def test_next_during_slow_download_rejects_previous_image(self):
        started, release = threading.Event(), threading.Event()
        state = dict(self.state, controls=['next'], duration=180, playing=True)

        def slow_image(*args, **kwargs):
            started.set()
            if not release.wait(4):
                raise TimeoutError
            return io.BytesIO(self.jpeg)

        def next_track(generation, command):
            state.update(mid='43', key='new')
            return 'ok'

        self.fetch.side_effect = slow_image
        self.replace(playback, 'target', return_value=('netease', 'n'))
        self.replace(playback.player, 'state', side_effect=lambda *args, **kwargs: state.copy())
        press = self.replace(playback, 'press', side_effect=next_track)
        with server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler) as service:

            def request(method, path):
                conn = HTTPConnection(*service.server_address, timeout=2)
                try:
                    conn.request(
                        method,
                        path,
                        headers={'Cookie': 'grain=test', 'X-Grain-Request': '1', 'X-LyricPhase-Target': 'n'},
                    )
                    response = conn.getresponse()
                    response.read()
                    return response.status
                finally:
                    conn.close()

            with ThreadPoolExecutor(2) as pool:
                loop = pool.submit(service.serve_forever, 0.02)
                art = pool.submit(request, 'GET', '/art/' + self.key + '?size=1024')
                try:
                    self.assertTrue(started.wait(1))
                    self.assertEqual(request('POST', '/api/control/next'), 200)
                    press.assert_called_once_with('n', 'next')
                    self.assertFalse(art.done())
                    release.set()
                    self.assertEqual(art.result(timeout=2), 404)
                finally:
                    release.set()
                    service.shutdown()
                    loop.result(timeout=2)
