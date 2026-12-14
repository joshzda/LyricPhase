"""QQ 的音量和模式必须走配对及播放器代次校验，不能暴露任意菜单。"""

import io
import unittest
from unittest.mock import Mock, patch

from bridge_fixture import playback, server


class QQSettingsTests(unittest.TestCase):
    selected = ('qq', 'q')

    def request(self, method, name, body=b'', answer='ok', selections=None, **headers):
        handler = server.Handler.__new__(server.Handler)
        handler.path = ('/api/control/' if method == 'POST' else '/api/') + name
        handler.headers = {
            'Cookie': 'grain=test',
            'X-Grain-Request': '1',
            'X-LyricPhase-Target': 'q',
            'Content-Length': str(len(body)),
            **headers,
        }
        handler.rfile, handler.reply = io.BytesIO(body), Mock()
        with (
            patch.object(playback, 'target', return_value=self.selected, side_effect=selections),
            patch.object(playback, 'press', return_value=answer) as send,
        ):
            getattr(handler, 'do_' + method)()
            self.sent = [c.args for c in send.call_args_list]
        handler.reply.assert_called_once()
        return handler.reply.call_args.args

    def test_volume_requires_exact_readback(self):
        self.assertEqual(self.request('GET', 'volume', answer='59'), (200, {'volume': 59}))
        self.assertEqual(self.sent, [('q', 'volume')])
        self.assertEqual(self.request('POST', 'volume', b'41', '41'), (200, {'volume': 41}))
        self.assertEqual(self.sent, [('q', 'volume 41')])
        self.assertEqual(self.request('POST', 'volume', b'41', '39')[0], 409)
        for v in ('0', '1', '9', '10', '11', '52', '99', '100'):
            self.assertEqual(self.request('POST', 'volume', v.encode(), v), (200, {'volume': int(v)}))

    def test_delayed_mode_only_rechecks_never_resends(self):
        with patch.object(server.time, 'sleep') as sleep:
            self.assertEqual(
                self.request(
                    'POST', 'mode', b'single', 'pending', [self.selected, self.selected, ('netease', 'other')]
                )[0],
                409,
            )
            self.assertEqual(self.sent, [('q', 'mode single')])
            sleep.assert_called_once()
        calls = []

        def respond(generation, command):
            self.assertFalse(playback.control_lock.locked())
            self.assertFalse(playback.qq_setting_locks['volume'].locked())
            calls.append(command)
            return ['pending', 'order', 'single'][len(calls) - 1]

        h = server.Handler.__new__(server.Handler)
        h.headers = {'Content-Length': '6'}
        h.rfile, h.reply = io.BytesIO(b'single'), Mock()
        with (
            patch.object(playback, 'target', return_value=self.selected),
            patch.object(playback, 'press', side_effect=respond),
        ):
            h.qq_setting(self.selected, 'mode', True)
        h.reply.assert_called_once_with(200, {'mode': 'single'})
        self.assertEqual(calls, ['mode single', 'mode', 'mode'])

    def test_mode_is_explicit_and_confirmed(self):
        for value in ('order', 'single', 'shuffle'):
            self.assertEqual(self.request('GET', 'mode', answer=value), (200, {'mode': value}))
            self.assertEqual(self.sent, [('q', 'mode')])
            self.assertEqual(self.request('POST', 'mode', value.encode(), value), (200, {'mode': value}))
            self.assertEqual(self.sent, [('q', 'mode ' + value)])
        self.assertEqual(self.request('POST', 'mode', b'single', 'order')[0], 409)
        self.assertEqual(self.sent, [('q', 'mode single')])

    def test_only_allowed_settings_and_values(self):
        for name in ('volume', 'mode'):
            for data in (b'', b'001', b'-1', b'101', b'12.5', b'play', b'0\n', b'seek 9', b'next', b'\xff'):
                self.assertEqual(self.request('POST', name, data)[0], 400)
                self.assertFalse(self.sent)
        self.assertEqual(self.request('POST', 'mode-next')[0], 404)
        self.assertFalse(self.sent)

    def test_unpaired_stale_or_missing_header(self):
        for name in ('volume', 'mode'):
            for method in ('GET', 'POST'):
                self.assertEqual(self.request(method, name, Cookie='')[0], 401)
                self.assertFalse(self.sent)
                self.assertEqual(self.request(method, name, **{'X-LyricPhase-Target': 'old'})[0], 409)
                self.assertFalse(self.sent)
            self.assertEqual(self.request('POST', name, **{'X-Grain-Request': ''})[0], 403)
            self.assertFalse(self.sent)

    def test_switch_during_request(self):
        netease = ('netease', 'n')
        self.assertEqual(self.request('POST', 'volume', b'30', '30', [self.selected, netease])[0], 409)
        self.assertFalse(self.sent)
        self.assertEqual(self.request('GET', 'mode', selections=[self.selected, self.selected, netease])[0], 409)
        self.assertEqual(self.sent, [('q', 'mode')])

    def test_unavailable_does_not_fall_back_to_media_or_keys(self):
        error = '请在 Mac 的 LyricPhase 菜单中授权 QQ 音量和播放模式'
        self.assertEqual(self.request('POST', 'volume', b'20', error), (409, {'error': error}))
        self.assertEqual(self.sent, [('q', 'volume 20')])
        self.assertEqual(self.request('GET', 'mode', answer='无法读取 QQ 播放模式')[0], 409)
        self.assertEqual(self.sent, [('q', 'mode')])
