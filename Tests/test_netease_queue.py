"""网易云定向点歌。测试使用模拟的本地播放器，不能以此替代客户端验收。"""

import hashlib
import io
import json
import plistlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from bridge_fixture import playback, server
from music import MUSIC, QueueArchive, Song, read_netease_queue


class NeteaseQueueFixture(unittest.TestCase):
    def setUp(self):
        self.selection = ('netease', 'g')
        self.songs = tuple(Song(str(i), 99, '歌手', '', str(i + 10), '') for i in range(6))
        self.queue = QueueArchive(self.songs, self.songs, -1, 'a' * 32, netease_random=(3, 1, 4, 5, 0, 2))
        self.active = 1
        self.clock = 0
        self.sent = []
        self.mode = 'cycle'
        self.can_land = True
        self.direct = 'ok'
        self.mute = None
        self.capability = 'quiet'
        self.header = {server.SKIP_HEADER: 'tap-123'}
        for obj, field, value in [
            (playback, 'netease_rows', playback.RowRequests()),
            (playback, 'target', lambda: self.selection),
            (playback, 'press', self.send),
            (MUSIC['netease'], 'queue', lambda generation: self.queue),
            (playback.player, 'state', lambda *args, **kw: self.snapshot(self.active)),
            (server.netease, 'read', self.native),
            (server.time, 'monotonic', lambda: self.clock),
            (server.time, 'sleep', lambda sec: setattr(self, 'clock', self.clock + sec)),
        ]:
            p = patch.object(obj, field, value)
            p.start()
            self.addCleanup(p.stop)

    def native(self, field):
        if field == 'navigation':
            return self.mode, self.songs[self.active].mid, True
        if field == 'transport':
            return self.songs[self.active].mid, True
        return self.mode

    def snapshot(self, i):
        return dict(
            key=str(i + 1) * 32,
            title=str(i),
            mid=str(i + 10),
            artist='歌手',
            duration=99,
            playing=True,
            position=1,
            controls=['previous', 'next'],
        )

    def send(self, generation, command):
        self.assertEqual(generation, 'g')
        self.sent.append(command)
        if command == 'netease-navigation':
            return self.capability
        if command.startswith('netease-silence '):
            self.assertIsNone(self.mute)
            self.mute = command.split()[1]
            return 'ok'
        if command.startswith('netease-release '):
            self.assertEqual(self.mute, command.split()[1])
            self.mute = None
            return 'ok'
        if command.startswith('quiet-step '):
            self.assertEqual(self.mute, command.split()[1])
            command = command.split()[2]
        if command.startswith('netease-rows '):
            return 'rows 1,3,4'
        if command.startswith('netease-direct '):
            self.assertTrue(playback.control_lock.locked())
            self.assertTrue(playback.netease_setting_locks['mode'].locked())
            if self.direct != 'ok':
                return self.direct
            if self.can_land:
                self.active = int(command.split()[2])
        elif command in ('next', 'previous'):
            if self.can_land:
                order = self.queue.netease_random if self.mode == 'shuffle' else range(len(self.songs))
                self.active = order[(order.index(self.active) + (1 if command == 'next' else -1)) % len(order)]
        else:
            self.fail('未知命令 ' + command)
        return 'ok'

    def request(self, path='queue', overrides=None, headers=None):
        if path == 'skip':
            payload = dict(index=1, delta=3, revision='a' * 32, key='2' * 32)
        else:
            payload = dict(index=4, revision='a' * 32, client='test-client', sequence=2)
        body = json.dumps(dict(payload, **(overrides or {}))).encode() if path in ('queue', 'skip') else b''
        handler = server.Handler.__new__(server.Handler)
        handler.path = '/api/control/' + path
        handler.headers = {
            'Cookie': 'grain=test',
            'X-Grain-Request': '1',
            'X-LyricPhase-Target': 'g',
            'Content-Length': str(len(body)),
            **(headers or {}),
        }
        handler.rfile, handler.reply = io.BytesIO(body), Mock()
        handler.do_POST()
        handler.reply.assert_called_once()
        return handler.reply.call_args.args[0]


class NeteaseReleaseTests(NeteaseQueueFixture):
    def query(self):
        handler = server.Handler.__new__(server.Handler)
        handler.reply = Mock()
        handler.queue(self.selection, '')
        status, data = handler.reply.call_args.args
        self.assertEqual(status, 200)
        return data

    def test_no_native_order_keeps_read_only(self):
        self.queue = self.queue._replace(netease_random=None)
        self.assertEqual(self.request(), 409)
        self.assertEqual(self.request('skip', headers=self.header), 409)
        data = self.query()
        self.assertFalse(data['canSelect'])
        self.assertEqual(data['selectableRows'], [])
        self.assertEqual(len(data['tracks']), 6)
        self.assertEqual(self.sent, [])

    def test_capability_is_specific_to_current_mac(self):
        self.assertTrue(server.allows_queue_selection('qq'))
        self.assertTrue(server.allows_queue_selection('netease'))
        self.assertFalse(server.allows_queue_selection('waiting'))
        self.assertEqual(self.query()['selectableRows'], list(range(6)))
        self.assertEqual(self.sent, ['netease-navigation'])
        self.capability = 'panel'
        self.assertEqual(self.query()['selectableRows'], [1, 3, 4])
        self.capability = 'unavailable'
        self.assertFalse(self.query()['canSelect'])
        with patch.object(server.netease, 'read', return_value=('cycle', '1000', True)):
            self.assertFalse(self.query()['canSelect'])


class NeteaseQueueTests(NeteaseQueueFixture):
    def test_rows_and_ordered_digest(self):
        digest = hashlib.sha256(b'10,11,12,13,14,15').hexdigest()
        self.assertEqual(playback.netease_visible(self.selection, self.queue), {1, 3, 4})
        self.assertEqual(self.sent, ['netease-rows ' + digest])
        for invalid in ('rows 99', 'rows 0,1,', 'rows -1', 'ok', 'rows '):
            with patch.object(playback, 'press', return_value=invalid):
                self.assertEqual(playback.netease_visible(self.selection, self.queue), set())
        self.assertEqual(playback.netease_visible(('qq', 'q'), self.queue), set())
        self.assertEqual(playback.netease_digest(self.queue._replace(tracks=(None,))), '')

    def test_reject_queue_replaced_during_scan(self):
        handler = server.Handler.__new__(server.Handler)
        handler.reply = Mock()
        changed = self.queue._replace(revision='b' * 32)
        with patch.object(MUSIC['netease'], 'queue', side_effect=[self.queue, changed]):
            handler.queue(self.selection, '')
        status, result = handler.reply.call_args.args
        self.assertEqual(status, 409)
        self.assertNotIn('selectableRows', result)

    def test_regular_state_never_scans_window(self):
        handler = server.Handler.__new__(server.Handler)
        handler.path = '/api/state'
        handler.headers = {'Cookie': 'grain=test'}
        handler.reply = Mock()
        with patch.object(playback, 'press', return_value='ok') as send:
            handler.do_GET()
        send.assert_called_once_with('g', 'netease-settings')
        status, result = handler.reply.call_args.args
        self.assertEqual(status, 200)
        self.assertTrue(result['queue']['merge'])

    def test_direct_once_and_old_sequence(self):
        self.assertEqual(self.request(), 200)
        self.assertEqual(self.active, 4)
        self.assertEqual(self.request(overrides=dict(index=2, sequence=1)), 202)
        self.assertEqual(self.sent, ['netease-direct ' + playback.netease_digest(self.queue) + ' 4'])

    def test_no_relative_fallback_or_replay(self):
        self.can_land = False
        self.assertEqual(self.request(), 409)
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(self.sent[0].startswith('netease-direct '))

    def test_reject_stale_unauthorized_and_ambiguous(self):
        for headers, expected in [
            ({'Cookie': ''}, 401),
            ({'X-Grain-Request': ''}, 403),
            ({'X-LyricPhase-Target': 'old'}, 409),
        ]:
            self.assertEqual(self.request(headers=headers), expected)
        for payload, expected in [
            ({'index': True}, 400),
            ({'index': 7}, 409),
            ({'revision': 'b' * 32}, 409),
            ({'sequence': 0}, 400),
            ({'client': []}, 400),
        ]:
            self.assertEqual(self.request(overrides=payload), expected)
        self.queue = self.queue._replace(tracks=self.songs + (self.songs[4],))
        self.assertEqual(self.request(), 409)
        self.assertFalse(self.sent)

    def test_three_presses_only_first_and_direct_target(self):
        self.assertEqual(self.request('next', headers=self.header), 200)
        self.assertEqual(self.sent, ['next'])
        self.assertEqual(self.request('skip', headers=self.header), 200)
        self.assertEqual(self.active, 4)
        self.assertEqual(self.sent, ['next', 'netease-direct ' + playback.netease_digest(self.queue) + ' 4'])
        self.assertEqual(self.request('skip', headers=self.header), 409)
        self.assertEqual(len(self.sent), 2)

    def test_native_selection_can_precede_media_metadata(self):
        step = playback.NeteaseStep(self.selection, 'next', 'tap-123')
        step.origin = self.snapshot(1)
        playback.netease_rows.step = step

        # 媒体会话仍为起点，客户端只读设置已经证实下一首。
        def ahead(field):
            if field == 'navigation' and self.active == 1:
                return 'cycle', '12', True
            return self.native(field)

        with patch.object(server.netease, 'read', side_effect=ahead):
            self.assertEqual(self.request('skip', headers=self.header), 200)
        self.assertEqual(self.active, 4)
        self.assertEqual(self.sent, ['netease-direct ' + playback.netease_digest(self.queue) + ' 4'])

    def test_media_can_precede_native_selection_without_duplicate_press(self):
        self.assertEqual(self.request('next', headers=self.header), 200)
        until = self.clock + 0.35

        def behind(field):
            if field == 'navigation' and self.clock < until:
                return 'cycle', '11', False
            return self.native(field)

        with patch.object(server.netease, 'read', side_effect=behind):
            self.assertEqual(self.request('skip', headers=self.header), 200)
        self.assertEqual(self.active, 4)
        self.assertEqual(self.sent, ['next', 'netease-direct ' + playback.netease_digest(self.queue) + ' 4'])

    def test_late_native_selection_must_not_change_mode_or_remain_stale(self):
        for failed in [('order', '12', True), ('cycle', '11', True), ('cycle', '14', True)]:
            self.sent.clear()
            self.active = 1
            self.assertEqual(self.request('next', headers=self.header), 200)
            until = self.clock + 0.1

            def behind(field, until=until, failed=failed):
                if field == 'navigation':
                    return ('cycle', '11', True) if self.clock < until else failed
                return self.native(field)

            with patch.object(server.netease, 'read', side_effect=behind):
                self.assertEqual(self.request('skip', headers=self.header), 409)
            self.assertEqual(self.sent, ['next'])

    def test_no_early_handoff_without_adjacent_native_track(self):
        step = playback.NeteaseStep(self.selection, 'next', 'tap-123')
        step.origin = self.snapshot(1)
        self.assertTrue(step.prepare(self.queue, 1, step.origin['key'], 3))
        for transport in [None, ('11', True), ('12', False), ('14', True)]:
            with patch.object(server.netease, 'read', return_value=transport):
                self.assertFalse(step.native_arrived(self.snapshot(1)))
        with patch.object(server.netease, 'read', return_value=('12', True)):
            self.assertFalse(step.native_arrived(self.snapshot(5)))
            self.assertFalse(step.native_arrived(dict(self.snapshot(5), mid='')))
            self.assertTrue(step.native_arrived(dict(key='', mid='')))
            self.assertTrue(step.native_arrived(self.snapshot(1)))
        self.assertFalse(step.prepare(self.queue, 1, step.origin['key'], 5))
        duplicate = self.queue._replace(tracks=self.songs + (self.songs[2],))
        self.assertFalse(step.prepare(duplicate, 1, step.origin['key'], 3))

    def test_superseded_request_never_reads_or_sends(self):
        old = playback.netease_rows.register(self.selection, 'test-page', 1)
        playback.netease_rows.register(self.selection, 'test-page', 2)
        with patch.object(playback.player, 'state') as sample:
            self.assertEqual(
                playback.select_netease_row(self.selection, self.queue.revision, 2, old), playback.ROW_SUPERSEDED
            )
            sample.assert_not_called()
        self.assertFalse(self.sent)

    def test_native_shuffle_and_wrong_origin_do_not_jump(self):
        for mode in ('shuffle', 'single', None, 'order'):
            self.active = 1
            self.mode = mode
            self.sent.clear()
            self.assertEqual(self.request('next', headers=self.header), 200)
            overrides = dict(key='7' * 32) if mode == 'order' else None
            self.assertEqual(self.request('skip', overrides, self.header), 409)
            self.assertEqual(self.sent, ['next'])

    def test_no_window_quiet_navigation_and_duplicate_request(self):
        self.direct = 'unavailable'
        self.assertEqual(self.request(), 200)
        self.assertEqual(self.active, 4)
        self.assertIsNone(self.mute)
        self.assertEqual(
            [x.split()[0] for x in self.sent],
            ['netease-direct', 'netease-silence'] + ['quiet-step'] * 3 + ['netease-release'],
        )
        self.assertEqual(self.request(), 202)
        self.assertEqual(len(self.sent), 6)
        self.assertIsNone(playback.netease_rows.progress)

    def test_cycle_wrap_and_no_fake_random_order(self):
        route = playback.netease_route
        self.assertEqual(route(self.queue, 1, 5, 'cycle'), ('previous', [0, 5]))
        self.assertEqual(route(self.queue, 1, 5, 'order'), ('next', [2, 3, 4, 5]))
        self.assertEqual(route(self.queue, 4, 2, 'single'), ('previous', [3, 2]))
        self.assertEqual(route(self.queue, 1, 5, 'shuffle'), ('next', [4, 5]))
        self.assertIsNone(route(self.queue._replace(netease_random=()), 1, 5, 'shuffle'))
        self.assertIsNone(route(self.queue, 1, 5, 'fm'))
        self.direct = 'unavailable'
        self.mode = 'shuffle'
        self.assertEqual(self.request(overrides={'index': 5}), 200)
        self.assertEqual(self.active, 5)
        self.assertIsNone(self.mute)

    def test_cycle_merged_press_wraps_and_order_does_not(self):
        for mode, expected in [('cycle', 200), ('order', 409)]:
            self.mode, self.active = mode, 5
            self.assertEqual(self.request('next', headers=self.header), 200)
            self.assertEqual(self.request('skip', {'key': '6' * 32, 'index': 5}, self.header), expected)
            self.assertEqual(self.active, 2 if mode == 'cycle' else 0)

    def test_unconfirmed_click_or_timeout_never_falls_back(self):
        self.direct = 'Mac 控制超时'
        self.assertEqual(self.request(), 409)
        self.assertEqual(len(self.sent), 1)

    def test_mute_must_be_confirmed_before_moving(self):
        self.direct = 'unavailable'

        def refused(gen, command):
            if command.startswith('netease-silence'):
                return '无法静音'
            return self.send(gen, command)

        with patch.object(playback, 'press', side_effect=refused):
            self.assertEqual(self.request(), 409)
        self.assertEqual(self.active, 1)

    def test_failed_release_is_not_reported_as_a_successful_selection(self):
        self.direct = 'unavailable'

        def release_error(gen, command):
            result = self.send(gen, command)
            return '静音状态未知' if command.startswith('netease-release') else result

        with patch.object(playback, 'press', side_effect=release_error):
            self.assertEqual(self.request(), 503)
        self.assertIsNone(playback.netease_rows.progress)

    def test_stop_on_change_or_cancellation_and_release(self):
        for i, change in enumerate(['target', 'queue', 'mode', 'cancel', 'read_error', 'unexpected']):
            with self.subTest(change=change):
                self.active, self.mode = 1, 'cycle'
                self.sent.clear()
                self.direct = 'unavailable'
                self.queue = self.queue._replace(revision='a' * 32)
                target = Mock(return_value=self.selection)

                def changed(gen, command, change=change, target=target):
                    result = self.send(gen, command)
                    if command.startswith('quiet-step'):
                        if change == 'target':
                            target.return_value = 'qq', 'new'
                        elif change == 'queue':
                            self.queue = self.queue._replace(revision='b' * 32)
                        elif change == 'mode':
                            self.mode = 'shuffle'
                        elif change == 'cancel':
                            playback.netease_rows.cancel(self.selection)
                        elif change == 'read_error':
                            raise OSError()
                        elif change == 'unexpected':
                            self.active = 0
                    return result

                with (
                    patch.object(playback, 'press', side_effect=changed),
                    patch.object(playback, 'target', target),
                ):
                    self.assertEqual(
                        self.request(overrides={'sequence': i + 1}),
                        {'read_error': 503, 'cancel': 202}.get(change, 409),
                    )
                self.assertEqual(sum(cmd.startswith('quiet-step') for cmd in self.sent), 1)
                self.assertIsNone(self.mute)
                self.assertIsNone(playback.netease_rows.progress)

    def test_navigation_without_confirmation_never_repeats(self):
        self.direct = 'unavailable'
        self.can_land = False
        self.assertEqual(self.request(), 409)
        self.assertEqual(sum(cmd.startswith('quiet-step') for cmd in self.sent), 3)
        self.assertIsNone(self.mute)

    def test_real_file_shape_orders_by_display_and_invalidates_old_revision(self):
        rows = [
            dict(
                resourceType='track',
                displayOrder=i,
                trackId=str(i + 1),
                resourceId=str(i + 1),
                randomOrder=order,
                track=dict(id=str(i + 1), name=str(i), duration=30000),
            )
            for i, order in enumerate([7, 9, 4])
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'queue'

            def read():
                path.write_bytes(plistlib.dumps({'$objects': ['', json.dumps({'list': rows[::-1]})]}))
                return read_netease_queue(path, path.read_bytes())

            first = read()
            self.assertEqual(first.netease_random, (2, 0, 1))
            self.assertEqual([x.mid for x in first.tracks], ['1', '2', '3'])
            rows[0]['randomOrder'] = 1
            self.assertNotEqual(read().revision, first.revision)
            rows[1]['randomOrder'] = 1
            self.assertEqual(read().netease_random, ())
            rows[1]['resourceId'] = '10'
            self.assertIsNone(read().netease_random)
            rows[1]['resourceId'] = '2'
            rows[1]['displayOrder'] = 0
            self.assertIsNone(read().netease_random)
