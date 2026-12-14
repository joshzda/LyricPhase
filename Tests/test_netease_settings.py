"""网易云设置只允许可达音量与经过回读的单档模式按钮。"""

import io
import sqlite3
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, patch

import netease_settings as settings
from bridge_fixture import playback, server


class NeteaseSettingsTests(unittest.TestCase):
    selected = ('netease', 'gen')

    def request(self, name='volume', data=None, readings=(63,), selections=None, press_results=None, **headers):
        handler = server.Handler.__new__(server.Handler)
        handler.path = ('/api/' if data is None else '/api/control/') + name
        body = data or b''
        handler.headers = {
            'Cookie': 'grain=test',
            'X-Grain-Request': '1',
            'X-LyricPhase-Target': 'gen',
            'Content-Length': str(len(body)),
            **headers,
        }
        handler.rfile, handler.reply = io.BytesIO(body), Mock()
        if name == 'volume':
            readings = [(v, None) if type(v) is int else v for v in readings]
        with ExitStack() as stack:
            stack.enter_context(
                patch.object(playback, 'target', return_value=self.selected, side_effect=selections)
            )
            stack.enter_context(patch.object(settings, 'read', side_effect=readings))
            self.press = stack.enter_context(
                patch.object(playback, 'press', return_value='ok', side_effect=press_results)
            )
            stack.enter_context(patch.object(server.time, 'sleep'))
            getattr(handler, 'do_GET' if data is None else 'do_POST')()
        handler.reply.assert_called_once()
        return handler.reply.call_args.args

    def test_version_and_readback(self):
        self.assertEqual(self.request(), (200, {'volume': 63}))
        self.assertEqual(
            self.request('mode', readings=[('cycle', True)]), (200, {'mode': 'cycle', 'canAdvance': True})
        )
        self.press.assert_called_once_with('gen', 'netease-settings')
        self.assertEqual(self.request(data=b'63'), (200, {'volume': 63}))
        self.press.assert_called_once_with('gen', 'netease-settings')

    def test_only_exact_levels_and_explicit_modes(self):
        for value in (b'02', b'1.5', b'-2', b'101', b'5\n', b''):
            self.assertEqual(self.request(data=value)[0], 400)
            self.press.assert_not_called()
        for name in ('netease-order', 'shuffle'):
            self.assertEqual(self.request(name, b'order')[0], 404)
            self.press.assert_not_called()
        self.assertEqual(self.request(data=b'61', readings=[63, 61]), (200, {'volume': 61}))
        self.assertEqual(self.request(data=b'63', readings=[None])[0], 409)
        self.press.assert_called_once_with('gen', 'netease-settings')

    def test_mode_button_requires_exact_origin_and_verified_readback(self):
        for initial, desired in settings.NEXT_MODE.items():
            old, new = (initial, True), (desired, True)
            self.assertEqual(
                self.request('mode', desired.encode(), [old, old, None, new]),
                (200, {'mode': desired, 'canAdvance': True}),
            )
            self.assertEqual(
                [c.args[1] for c in self.press.call_args_list], ['netease-settings', 'netease-advance-' + initial]
            )
            self.assertEqual(self.request('mode', desired.encode(), [new])[0], 200)
            self.press.assert_called_once_with('gen', 'netease-settings')
        for raw in [b'', b'list', b'cycle\n', b'playAi', b'order ', b'single\xff']:
            self.assertEqual(self.request('mode', raw)[0], 400)
            self.press.assert_not_called()
        for origin in [('order', True), ('cycle', False), None]:
            self.assertEqual(self.request('mode', b'single', [origin])[0], 409)
            self.press.assert_called_once_with('gen', 'netease-settings')
        self.assertEqual(self.request('mode', b'single', [('cycle', True), ('shuffle', True)])[0], 409)
        self.assertEqual(self.press.call_count, 2)
        self.assertEqual(
            self.request('mode', b'single', [('cycle', True)], [self.selected] * 3 + [('qq', 'next')])[0], 409
        )
        self.assertEqual(self.press.call_count, 2)

    def test_batch_press_count_and_late_confirmation(self):
        self.assertEqual(self.request(data=b'48', readings=[63, 63, 58, None, 48]), (200, {'volume': 48}))
        self.assertEqual(
            [c.args[1] for c in self.press.call_args_list], ['netease-settings'] + ['netease-quieter'] * 3
        )
        self.assertEqual(self.request(data=b'100', readings=[98, 100]), (200, {'volume': 100}))
        self.assertEqual(self.press.call_args_list[-1].args, ('gen', 'netease-louder'))

    def test_mute_and_native_restore_require_one_verified_action_each(self):
        silent = (0, 63)
        self.assertEqual(
            self.request(data=b'0', readings=[63, 63, None, silent]), (200, {'volume': 0, 'restoreVolume': 63})
        )
        self.assertEqual([c.args[1] for c in self.press.call_args_list], ['netease-settings', 'netease-mute'])
        self.assertEqual(self.request(data=b'63', readings=[silent, silent, 63]), (200, {'volume': 63}))
        self.assertEqual([c.args[1] for c in self.press.call_args_list], ['netease-settings', 'netease-unmute'])
        for stale in [(0, 62), (0, None)]:
            self.assertEqual(self.request(data=b'63', readings=[stale, 63]), (200, {'volume': 63}))
            self.assertNotIn('netease-unmute', [c.args[1] for c in self.press.call_args_list])
        self.assertEqual(self.request(data=b'10', readings=[silent, 10]), (200, {'volume': 10}))
        self.assertEqual(
            [c.args[1] for c in self.press.call_args_list], ['netease-settings'] + ['netease-louder'] * 2
        )

    def test_mode_timeout_does_not_press_again(self):
        with patch.object(server.time, 'monotonic', side_effect=[0, 0, 3]):
            self.assertEqual(self.request('mode', b'single', [('cycle', True), ('cycle', True)])[0], 409)
        self.assertEqual(
            [c.args[1] for c in self.press.call_args_list], ['netease-settings', 'netease-advance-cycle']
        )

    def test_no_replay_on_timeout(self):
        with patch.object(server.time, 'monotonic', side_effect=[0, 0, 0, 4]):
            self.assertEqual(self.request(data=b'58', readings=[63, 63])[0], 409)
        self.assertEqual([c.args[1] for c in self.press.call_args_list], ['netease-settings', 'netease-quieter'])

    def test_stale_request_and_switch_during_adjustment(self):
        for headers, code in [
            ({'Cookie': ''}, 401),
            ({'X-Grain-Request': ''}, 403),
            ({'X-LyricPhase-Target': 'old'}, 409),
        ]:
            self.assertEqual(self.request(data=b'58', **headers)[0], code)
            self.press.assert_not_called()
        self.assertEqual(self.request(data=b'48', selections=[self.selected] * 3 + [('qq', 'other')])[0], 409)
        self.assertEqual([c.args[1] for c in self.press.call_args_list], ['netease-settings', 'netease-quieter'])

    def test_all_integer_volume_targets_and_bounds(self):
        for start in range(101):
            for end in range(101):
                plan = settings.volume_plan(start, end)
                self.assertLessEqual(len(plan), 21)
                if start and end == 0:
                    self.assertEqual(plan, ('mute',))
                    self.assertEqual(settings.volume_plan(0, start, start), ('unmute',))
                    continue
                value = start
                for step in plan:
                    value = min(100, value + settings.VOLUME_STEPS[step])
                    self.assertGreater(value, 0)
                    self.assertLessEqual(value, max(8, start + 2, end + 2))
                self.assertEqual(value, end)
        for value in (-1, 101, True, 5.5):
            with self.assertRaises(ValueError):
                settings.volume_plan(63, value)

    def test_precise_volume_verified_and_never_replayed(self):
        self.assertEqual(self.request(data=b'62', readings=[63, 63, 65, 62]), (200, {'volume': 62}))
        self.assertEqual(
            [c.args[1] for c in self.press.call_args_list],
            ['netease-settings', 'netease-fine-down', 'netease-louder', 'netease-fine-down'],
        )
        self.assertEqual(self.request(data=b'47', readings=[63, 47]), (200, {'volume': 47}))
        self.assertEqual(self.press.call_args_list[1].args[1], 'netease-check-rail')
        self.assertEqual(
            self.request(data=b'62', readings=[63], selections=[self.selected] * 3 + [('qq', 'other')])[0], 409
        )
        self.assertEqual([c.args[1] for c in self.press.call_args_list], ['netease-settings', 'netease-fine-down'])

    def test_obscured_volume_track_rejects_before_first_menu_action(self):
        self.assertEqual(self.request(data=b'47', readings=[63], press_results=['ok', '音量条被挡住'])[0], 409)
        self.assertEqual(
            [c.args[1] for c in self.press.call_args_list], ['netease-settings', 'netease-check-rail']
        )

    def test_only_playing_info_is_decoded_and_malformed_data_fails_closed(self):
        with tempfile.TemporaryDirectory() as root, patch.object(settings, 'ROOT', Path(root)):
            db = sqlite3.connect(Path(root) / 'localstorage.sqlite3')
            db.execute('CREATE TABLE ItemTable(key TEXT, value BLOB)')
            db.executemany(
                'INSERT INTO ItemTable VALUES(?,?)', [('setting', b'other'), ('playingInfo', b'malformed')]
            )
            db.commit()
            db.close()
            self.assertIsNone(settings.read('volume'))
            with patch.object(
                settings, 'decode', return_value={'playingVolume': 0.629999999, 'playingMode': 'playRandom'}
            ) as decode:
                self.assertEqual(settings.read_settings(), {'volume': 63, 'mode': 'shuffle'})
                decode.assert_called_once_with(b'malformed')
            for original, expected in [
                (0.62999999, 63),
                (True, None),
                (-1, None),
                (0, None),
                (float('nan'), None),
            ]:
                sample = dict(resourceType='track', playingVolume=0, muteVolume=original)
                with patch.object(settings, 'decode', return_value=sample):
                    self.assertEqual(settings.read('volumeInfo'), (0, expected))
                    sample.update(isPlayingVideo=True)
                    self.assertEqual(settings.read('volumeInfo'), (0, None))
            for heartbeat in (False, True, None):
                sample = dict(
                    playingMode='playCycle',
                    isCanHeartBeat=heartbeat,
                    resourceType='track',
                    playingState=2,
                    resourceTrackId=123,
                )
                with patch.object(settings, 'decode', return_value=sample):
                    self.assertEqual(settings.read('modeInfo'), ('cycle', heartbeat is False))
                    self.assertEqual(settings.read('transport'), ('123', True))
                    self.assertIsNone(settings.read('navigation'))
                    sample.update(
                        isPlayingVideo=False, curPlaying=dict(resourceType='track', resourceId='123', trackId=123)
                    )
                    self.assertEqual(settings.read('navigation'), ('cycle', '123', True))
                    sample['curPlaying']['trackId'] = 124
                    self.assertIsNone(settings.read('navigation'))
            with patch.object(settings, 'decode', return_value={'playingVolume': True, 'playingMode': 'playAi'}):
                self.assertEqual(settings.read_settings(), {})
