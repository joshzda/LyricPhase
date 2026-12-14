"""运行 uv run python -m unittest discover -s Tests。所有播放器数据均为测试数据。"""

import io
import json
import unittest
from unittest.mock import Mock, patch

from bridge_fixture import playback, server
from music import MUSIC, NETEASE_BUNDLE, VERIFIED_COMMANDS, Player, QueueArchive, Song


class MediaControlTests(unittest.TestCase):
    selected = ('netease', 'test-generation')

    def setUp(self):
        op = patch.object(playback, 'last_qq_skip', None)
        op.start()
        self.addCleanup(op.stop)
        self.clock = 0
        self.active = self.selected
        self.current = dict(
            key='a', playing=False, position=5, duration=200, controls=list(VERIFIED_COMMANDS['netease'])
        )
        self.on_send = lambda action: None
        self.sent = []
        for obj, name, callback in (
            (server.time, 'monotonic', lambda: self.clock),
            (server.time, 'sleep', self.tick),
            (playback, 'target', lambda: self.active),
            (playback, 'press', self.send),
            (playback.player, 'state', self.sample),
        ):
            p = patch.object(obj, name, side_effect=callback)
            self.addCleanup(p.stop)
            p.start()

    def sample(self, platform, generation, fresh):
        self.assertTrue(fresh)
        return self.current.copy()

    def tick(self, dt):
        self.clock += dt
        if self.current['playing']:
            self.current['position'] += dt

    def send(self, generation, action):
        self.assertEqual(generation, self.active[1])
        self.sent.append(action)
        self.on_send(action)
        return 'ok'

    def test_pause_and_resume_confirmed(self):
        self.on_send = lambda a: self.current.update(playing=(a == 'play'))
        self.assertEqual(playback.media_control(self.selected, 'play'), 'ok')
        self.assertEqual(playback.media_control(self.selected, 'pause'), 'ok')
        self.assertEqual(self.sent, ['play', 'pause'])

    def test_play_no_effect_not_repeated(self):
        self.assertIn('未确认', playback.media_control(self.selected, 'play'))
        self.assertEqual(self.sent, ['play'])

    def test_next_and_previous_once(self):
        for action in ('next', 'previous'):
            self.on_send = lambda a: self.current.update(key=a)
            self.assertEqual(playback.media_control(self.selected, action), 'ok')
        self.assertEqual(self.sent, ['next', 'previous'])

    def test_skip_without_change_is_not_retried(self):
        self.assertIn('未确认', playback.media_control(self.selected, 'next'))
        self.assertEqual(self.sent, ['next'])

    def test_netease_incomplete_metadata_does_not_finish_a_skip(self):
        self.current.update(mid='A', playing=True)
        self.on_send = lambda _: self.current.update(key='partial', mid='', duration=0)

        def tick(seconds):
            self.tick(seconds)
            if self.clock > 0.8:
                self.current.update(key='b', mid='B', duration=180)

        with patch.object(server.time, 'sleep', side_effect=tick):
            self.assertEqual(playback.media_control(self.selected, 'next'), 'ok')
        self.assertTrue(0.8 <= self.clock < 0.9)
        self.assertEqual(self.sent, ['next'])

    def test_netease_frozen_timestamp_during_resume(self):
        self.on_send = lambda action: self.current.update(playing=action == 'play')
        with patch.object(server.time, 'sleep', side_effect=lambda dt: setattr(self, 'clock', self.clock + dt)):
            self.assertEqual(playback.media_control(self.selected, 'play'), 'ok')
            self.assertTrue(0.15 <= self.clock < 0.21)
            self.assertEqual(playback.media_control(self.selected, 'pause'), 'ok')
        self.assertEqual(self.sent, ['play', 'pause'])

    def test_fast_qq_skips_use_new_progress_and_keep_order(self):
        self.active = ('qq', 'qq-generation')
        self.current.update(playing=True, mid='A')
        dispatched = []

        def change(action):
            dispatched.append(self.clock)
            mid = 'B' if action == 'next' else 'A'
            self.current.update(key=mid.lower(), mid=mid, position=0)

        self.on_send = change
        for action in ('next', 'previous'):
            self.assertEqual(playback.media_control(self.active, action), 'ok')
            self.assertGreaterEqual(self.clock - dispatched[-1], 0.075)
            self.assertLess(self.clock - dispatched[-1], 0.2)
        self.assertEqual(dispatched, [0, playback.QQ_SKIP_INTERVAL])
        self.assertEqual(self.sent, ['next', 'previous'])

    def test_qq_resume_does_not_wait_for_next_whole_second_to_pause(self):
        self.active = ('qq', 'qq-generation')
        self.on_send = lambda action: self.current.update(playing=action == 'play')
        with patch.object(server.time, 'sleep', side_effect=lambda dt: setattr(self, 'clock', self.clock + dt)):
            self.assertEqual(playback.media_control(self.active, 'play'), 'ok')
            self.assertGreaterEqual(self.clock, 0.15)
            self.assertLess(self.clock, 0.22)
            self.assertEqual(playback.media_control(self.active, 'pause'), 'ok')
        self.assertEqual(self.sent, ['play', 'pause'])

    def test_one_playing_sample_cannot_confirm_qq_play(self):
        self.active = ('qq', 'qq-generation')
        self.on_send = lambda _: self.current.update(playing=True)

        def tick(seconds):
            self.current.update(playing=False)
            self.tick(seconds)

        with patch.object(server.time, 'sleep', side_effect=tick):
            self.assertIn('未确认', playback.media_control(self.active, 'play'))
        self.assertEqual(self.sent, ['play'])

    def test_qq_skip_gap_is_target_specific_and_does_not_delay_pause(self):
        self.active = ('qq', 'qq-generation')
        self.current.update(playing=True)
        playback.last_qq_skip = ('qq-generation', self.clock)
        self.on_send = lambda _: self.current.update(playing=False)
        self.assertEqual(playback.media_control(self.active, 'pause'), 'ok')
        self.assertEqual(self.clock, 0)
        playback.last_qq_skip = ('other', self.clock)
        self.on_send = lambda _: self.current.update(key='b')
        self.assertEqual(playback.media_control(self.active, 'previous'), 'ok')
        self.assertLess(self.clock, playback.QQ_SKIP_INTERVAL)

    def test_qq_target_change_during_minimum_gap_cancels_skip(self):
        self.active = ('qq', 'qq-generation')
        playback.last_qq_skip = ('qq-generation', self.clock)
        with patch.object(server.time, 'sleep', side_effect=lambda _: setattr(self, 'active', self.selected)):
            self.assertEqual(playback.media_control(self.active, 'next'), playback.STALE_TARGET)
        self.assertEqual(self.sent, [])

    def test_qq_partial_metadata_or_no_progress_still_waits(self):
        self.active = ('qq', 'qq-generation')
        for mid, playing, start in (('', True, 0), ('B', False, 0), ('B', True, 50)):
            self.current.update(key='a', mid='A', playing=True)

            def update(action, mid=mid, playing=playing, start=start):
                self.current.update(key='b', mid=mid, playing=playing, position=start)

            self.on_send = update
            sent_at = self.clock
            self.assertEqual(playback.media_control(self.active, 'next'), 'ok')
            self.assertGreaterEqual(self.clock - sent_at, playback.QQ_TRACK_SETTLE_SECONDS)
        self.assertEqual(self.sent, ['next'] * 3)

    def test_qq_transient_track_never_confirms_or_retries(self):
        self.active = ('qq', 'qq-generation')
        self.current.update(mid='A', playing=True)
        original = self.current.copy()
        self.on_send = lambda _: self.current.update(key='b', mid='B', position=0)

        def tick(seconds):
            self.tick(seconds)
            if self.clock > 0.05:
                self.current.update(original)

        with patch.object(server.time, 'sleep', side_effect=tick):
            self.assertIn('未确认', playback.media_control(self.active, 'next'))
        self.assertEqual(self.sent, ['next'])

    def test_stale_target_rejected_before_or_after_dispatch(self):
        self.active = ('qq', 'new')
        self.assertEqual(playback.media_control(self.selected, 'next'), playback.STALE_TARGET)
        self.assertFalse(self.sent)
        self.active = self.selected
        self.on_send = lambda _: setattr(self, 'active', ('qq', 'new'))
        self.assertEqual(playback.media_control(self.selected, 'next'), playback.STALE_TARGET)
        self.assertEqual(self.sent, ['next'])

    def test_seek_and_resume(self):
        self.on_send = lambda a: (
            self.current.update(position=40) if a.startswith('seek ') else self.current.update(playing=True)
        )
        self.assertEqual(playback.media_control(self.selected, 'seek', 'a', 40, True), 'ok')
        self.assertEqual(self.sent, ['seek 40', 'play'])

    def test_seek_not_confirmed_does_not_resume(self):
        self.assertIn('未确认', playback.media_control(self.selected, 'seek', 'a', 40, True))
        self.assertEqual(self.sent, ['seek 40'])

    def test_netease_short_seek_waits_for_actual_position_before_play(self):
        self.current.update(position=70.54)

        def tick(dt):
            self.tick(dt)
            if not self.current['playing']:
                self.current['position'] = 71.54 if self.clock >= 0.14 else 70.68

        def send(action):
            if action == 'play':
                self.assertGreaterEqual(self.clock, 0.14)
                self.assertAlmostEqual(self.current['position'], 71.54)
                self.current['playing'] = True

        self.on_send = send
        with patch.object(server.time, 'sleep', side_effect=tick):
            self.assertEqual(playback.media_control(self.selected, 'seek', 'a', 71.54, True), 'ok')
        self.assertEqual(self.sent, ['seek 71.54', 'play'])

    def test_paused_near_miss_never_starts_playback(self):
        self.assertIn('未确认', playback.media_control(self.selected, 'seek', 'a', 5.8, True))
        self.assertEqual(self.sent, ['seek 5.8'])

    def test_paused_exact_position_requires_a_measured_origin(self):
        self.current.update(pausedAt=5, mediaAnchor=(None, None))
        self.assertEqual(playback.media_control(self.selected, 'seek', 'a', 5), 'ok')
        self.assertFalse(self.sent)
        self.on_send = lambda a: self.current.update(playing=True)
        self.assertEqual(playback.media_control(self.selected, 'seek', 'a', 5, True), 'ok')
        self.assertEqual(self.sent, ['play'])

    def test_paused_missing_time_does_not_make_zero_an_idempotent_seek(self):
        self.current.update(pausedAt=None, position=0, mediaAnchor=(None, None))
        self.assertIn('未确认', playback.media_control(self.selected, 'seek', 'a', 0))
        self.assertEqual(self.sent, ['seek 0'])

    def test_netease_natural_progress_past_seek_target_is_not_confirmation(self):
        self.current.update(playing=True, mediaAnchor=(2, 'old'))
        self.assertIn('未确认', playback.media_control(self.selected, 'seek', 'a', 6))
        self.assertEqual(self.sent, ['seek 6'])

    def test_netease_playing_seek_waits_for_new_media_anchor(self):
        self.current.update(playing=True, position=102.54, mediaAnchor=(101.55, 'old'))

        def tick(dt):
            self.tick(dt)
            if self.clock > 0.55:
                self.current.update(position=101.58, mediaAnchor=(101.55, 'new'))

        with patch.object(server.time, 'sleep', side_effect=tick):
            self.assertEqual(playback.media_control(self.selected, 'seek', 'a', 101.55), 'ok')
        self.assertTrue(0.55 <= self.clock <= 0.57)
        self.assertEqual(self.sent, ['seek 101.55'])

    def test_netease_same_second_replay_requires_real_rewind(self):
        self.current.update(playing=True, position=20.66, mediaAnchor=(20, 'same'))

        def tick(dt):
            self.tick(dt)
            if self.clock > 0.1:
                self.current.update(position=20.01)

        with patch.object(server.time, 'sleep', side_effect=tick):
            self.assertEqual(playback.media_control(self.selected, 'seek', 'a', 20), 'ok')
        self.assertGreater(self.clock, 0.1)
        self.assertEqual(self.sent, ['seek 20'])

    def test_missing_progress_cannot_confirm_zero(self):
        self.on_send = lambda _: self.current.update(position=0, mediaAnchor=(None, None))
        self.assertIn('未确认', playback.media_control(self.selected, 'seek', 'a', 0, True))
        self.assertEqual(self.sent, ['seek 0'])

    def test_no_seek_to_changed_song_or_out_of_range(self):
        for key, seconds in [('b', 20), ('a', 201)]:
            self.assertNotEqual(playback.media_control(self.selected, 'seek', key, seconds), 'ok')
        self.assertFalse(self.sent)

    def test_already_paused_is_idempotent(self):
        self.assertEqual(playback.media_control(self.selected, 'pause'), 'ok')
        self.assertFalse(self.sent)

    def test_missing_capability_or_readonly_player(self):
        self.current['controls'] = []
        self.assertNotEqual(playback.media_control(self.selected, 'play'), 'ok')
        self.assertNotEqual(playback.media_control(('waiting', 'q'), 'play'), 'ok')
        self.assertFalse(self.sent)


class CapabilitiesTests(unittest.TestCase):
    def test_cold_paused_session_recovers_only_verified_metadata(self):
        record = dict(
            bundleIdentifier=NETEASE_BUNDLE,
            processIdentifier=42,
            playing=False,
            supportedCommands=[{'id': 0, 'enabled': True}, {'id': 24, 'enabled': True}],
        )
        song = Song('样曲', 228.5, '歌手', '专辑', '1024', '')
        queue = QueueArchive((song,), (song,), -1, 'revision')
        confirm = Mock(return_value=True)
        player = Player(confirm_paused_session=confirm)
        with (
            patch.object(MUSIC['netease'], 'media', return_value=record),
            patch.object(MUSIC['netease'], 'queue', return_value=queue),
            patch('music.netease_settings.read', return_value=('1024', 228)),
        ):
            result = player.state('netease', 'g', fresh=True)
            confirm.assert_called_once_with('g', 42)
            self.assertEqual(result['controls'], ['play', 'seek'])
            self.assertEqual(result['mid'], '1024')
            self.assertIs(result['positionKnown'], False)
            self.assertIsNone(result['pausedAt'])
            self.assertFalse(playback.netease_seek_landed(result, result, 0))
            player.before_shuffle('g')
            self.assertIsNone(player.shuffle_origin)
            record.update(title=song.title, duration=song.duration, elapsedTime=83.2)
            after = player.state('netease', 'g', fresh=True)
            self.assertEqual(after['key'], result['key'])
            self.assertNotIn('positionKnown', after)
            self.assertEqual(after['pausedAt'], 83.2)

    def test_incomplete_or_wrong_cold_session_stays_unavailable(self):
        record = dict(
            bundleIdentifier=NETEASE_BUNDLE,
            processIdentifier=42,
            playing=False,
            supportedCommands=[{'id': 0, 'enabled': True}],
        )
        song = Song('样曲', 228.5, '歌手', '专辑', '1024', '')
        for changes, verified, matches, metadata in [
            ({}, False, 1, ('1024', 228)),
            ({}, True, 2, ('1024', 228)),
            ({}, True, 1, ('1024', 225)),
            ({}, True, 1, ('1000', 228)),
            ({'playing': True}, True, 1, ('1024', 228)),
            ({'supportedCommands': []}, True, 1, ('1024', 228)),
            ({'bundleIdentifier': 'other'}, True, 1, ('1024', 228)),
            ({'processIdentifier': 0}, True, 1, ('1024', 228)),
        ]:
            queue = QueueArchive((song,), (song,) * matches, -1, 'rev')
            with (
                self.subTest(changes=changes, verified=verified, matches=matches, metadata=metadata),
                patch.object(MUSIC['netease'], 'media', return_value=dict(record, **changes)),
                patch.object(MUSIC['netease'], 'queue', return_value=queue),
                patch('music.netease_settings.read', return_value=metadata),
            ):
                result = Player(confirm_paused_session=lambda g, pid, ok=verified: ok).state('netease', 'g')
                self.assertEqual(result['controls'], [])
                self.assertEqual(result['key'], '')

    def test_only_netease_exposes_reported_clock_rate(self):
        for platform, rate, expected in [
            ('netease', 0, 0),
            ('netease', 1.5, 1.5),
            ('qq', 0, None),
            ('netease', None, None),
            ('netease', float('nan'), None),
        ]:
            sample = dict(title='片段', playing=True, playbackRate=rate, elapsedTimeNow=9, duration=60)
            with (
                patch.object(MUSIC[platform], 'media', return_value=sample),
                patch.object(MUSIC[platform], 'match', return_value=('1', '')),
            ):
                state = Player().state(platform, 'g')
                self.assertEqual(state.get('playbackRate'), expected)

    def test_netease_anchor_stays_private_and_poll_gets_new_position(self):
        player = Player()
        record = dict(title='片段', duration=60, elapsedTime=10, timestamp='first')
        with (
            patch('music.netease_reader', object()),
            patch('music.time.monotonic', return_value=1) as now,
            patch.object(MUSIC['netease'], 'media', return_value=record),
            patch.object(MUSIC['netease'], 'match', return_value=('1', '')),
        ):
            confirmed = player.state('netease', 'g', fresh=True)
            self.assertEqual(confirmed['mediaAnchor'], (10, 'first'))
            self.assertNotIn('mediaAnchor', player.state('netease', 'g'))
            self.assertNotIn('pausedAt', player.state('netease', 'g'))
            record.update(elapsedTime=11, timestamp='second')
            now.return_value = 1.11
            state = player.state('netease', 'g')
            self.assertNotIn('mediaAnchor', state)
            self.assertEqual(state['position'], 11)

    def test_shuffle_withdraws_metadata_only_same_native_song_can_continue(self):
        for playing in (True, False):
            player = Player()
            record = dict(title='片段', duration=60, elapsedTime=10, elapsedTimeNow=10, playing=playing)
            with (
                patch('music.time.monotonic', return_value=1) as now,
                patch.object(MUSIC['netease'], 'media', return_value=record),
                patch.object(MUSIC['netease'], 'match', return_value=('1', '')),
                patch('music.netease_settings.read', return_value=('1', playing)) as native,
            ):
                before = player.state('netease', 'g', fresh=True)
                player.before_shuffle('g')
                record.clear()
                record.update(supportedCommands=[{'id': 24, 'enabled': True}])
                now.return_value = 3
                after = player.state('netease', 'g', fresh=True)
                self.assertEqual(after['key'], before['key'])
                self.assertEqual(after['position'], 12 if playing else 10)
                self.assertEqual(after['mediaAnchor'], (None, None))
                self.assertEqual(after['pausedAt'], None if playing else 10)
                self.assertFalse(playback.netease_seek_landed(before, after, after['position']))
                native.return_value = ('2', playing)
                self.assertEqual(player.state('netease', 'g', fresh=True)['key'], '')

    def test_missing_title_cannot_reuse_unrelated_or_stale_playback(self):
        for case in (
            'no_change',
            'different_generation',
            'different_play_state',
            'no_session',
            'late',
            'restored',
        ):
            with self.subTest(case=case):
                player = Player()
                record = dict(title='片段', duration=60, elapsedTime=10, playing=False)
                with (
                    patch('music.time.monotonic', return_value=1) as now,
                    patch.object(MUSIC['netease'], 'media', return_value=record),
                    patch.object(MUSIC['netease'], 'match', return_value=('1', '')),
                    patch('music.netease_settings.read', return_value=('1', case == 'different_play_state')),
                ):
                    player.state('netease', 'g', fresh=True)
                    if case != 'no_change':
                        player.before_shuffle('g')
                    record.clear()
                    if case != 'no_session':
                        record.update(supportedCommands=[{'id': 24, 'enabled': True}])
                    if case == 'restored':
                        self.assertTrue(player.state('netease', 'g', fresh=True)['key'])
                        record.update(title='片段', duration=60, elapsedTime=13)
                        self.assertEqual(player.state('netease', 'g', fresh=True)['position'], 13)
                        del record['title']
                    now.return_value = 5 if case == 'late' else 2
                    generation = 'h' if case == 'different_generation' else 'g'
                    result = player.state('netease', generation, fresh=True)
                    self.assertEqual(result['key'], '')
                    self.assertIsNone(result['pausedAt'])
                    self.assertEqual(result['controls'], [])

    def test_advertised_and_verified_intersection(self):
        sample = dict(
            title='样曲',
            duration=60,
            supportedCommands=[
                {'id': 0, 'enabled': True},
                {'id': 1, 'enabled': False},
                {'id': 24, 'enabled': True},
                {'id': 99, 'enabled': True},
            ],
        )
        for platform, controls in [('netease', ['play', 'seek']), ('qq', ['play', 'seek'])]:
            with (
                patch.object(MUSIC[platform], 'media', return_value=sample),
                patch.object(MUSIC[platform], 'match', return_value=('', '')),
            ):
                state = Player().state(platform, 'gen')
            self.assertEqual(state['controls'], controls)
            self.assertEqual(state['canSeek'], 'seek' in controls)

    def test_expired_session_has_no_controls(self):
        player = Player()
        with patch.object(MUSIC['netease'], 'media', return_value={}):
            self.assertEqual(player.state('netease', 'gen', fresh=True)['controls'], [])


class RouteTests(unittest.TestCase):
    def call(self, method, path, body=b'', **headers):
        h = server.Handler.__new__(server.Handler)
        h.headers = {
            'Cookie': 'grain=test',
            'X-Grain-Request': '1',
            'X-LyricPhase-Target': 'g',
            'Content-Length': str(len(body)),
            **headers,
        }
        h.path, h.rfile, h.reply = path, io.BytesIO(body), Mock()
        with (
            patch.object(playback, 'target', return_value=('netease', 'g')),
            patch.object(playback, 'press') as send,
        ):
            getattr(h, 'do_' + method)()
            send.assert_not_called()
        return h.reply.call_args.args[0]

    def test_removed_routes_are_inaccessible(self):
        for action in ('toggle', 'quieter', 'netease-order', 'mode-next'):
            self.assertEqual(self.call('POST', '/api/control/' + action), 404)
        for action in ('volume', 'mode'):
            self.assertEqual(self.call('POST', '/api/control/' + action), 400)
            self.assertEqual(self.call('GET', '/api/' + action, Cookie=''), 401)
            self.assertEqual(self.call('GET', '/api/' + action, **{'X-LyricPhase-Target': 'old'}), 409)

    def test_authentication_and_old_targets(self):
        self.assertEqual(self.call('POST', '/api/control/play', Cookie=''), 401)
        self.assertEqual(self.call('GET', '/api/queue', Cookie=''), 401)
        self.assertEqual(self.call('POST', '/api/control/play', **{'X-LyricPhase-Target': 'old'}), 409)
        self.assertEqual(self.call('POST', '/api/control/play', **{'X-Grain-Request': ''}), 403)

    def test_invalid_seek_rejected(self):
        for v in (-1, True, '7', float('nan')):
            body = json.dumps(dict(key='a' * 32, position=v)).encode()
            self.assertEqual(self.call('POST', '/api/control/seek', body), 400)
