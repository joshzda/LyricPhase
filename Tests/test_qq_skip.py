"""同向连点只允许从已核对的起始行一次直达，不得逐首补发。"""

import io
import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

from bridge_fixture import playback, server
from music import MUSIC, QueueArchive, Song


class QQSkipTests(unittest.TestCase):
    def setUp(self):
        self.target = ('qq', 'g')
        self.tracks = tuple(Song(str(i), 60, '歌手', '', str(i), '') for i in range(6))
        self.queue = QueueArchive((), self.tracks, -1, 'a' * 32, tuple(range(100, 106)))
        self.before = self.track(1)
        self.mode = 'order'
        self.clock = 0
        self.sent = []
        for name, value in [('qq_rows', playback.RowRequests()), ('last_qq_skip', None)]:
            op = patch.object(playback, name, value)
            op.start()
            self.addCleanup(op.stop)
        self.data = dict(key='1' * 32, index=1, revision=self.queue.revision, delta=3)
        for obj, name, fn in (
            (playback, 'target', lambda: self.target),
            (playback, 'press', self.press),
            (playback.player, 'state', lambda *a, **kw: self.before.copy()),
            (MUSIC['qq'], 'queue', lambda gen: self.queue),
            (server.time, 'monotonic', lambda: self.clock),
            (server.time, 'sleep', lambda dt: setattr(self, 'clock', self.clock + dt)),
        ):
            op = patch.object(obj, name, side_effect=fn)
            op.start()
            self.addCleanup(op.stop)

    def track(self, i):
        return dict(
            title=str(i),
            key=str(i) * 32,
            mid=str(i),
            duration=60,
            position=0,
            playing=True,
            controls=['previous', 'next'],
        )

    def press(self, generation, action):
        self.assertEqual(generation, 'g')
        if action == 'mode':
            self.assertTrue(playback.qq_setting_locks['mode'].locked())
            return self.mode
        self.assertTrue(playback.control_lock.locked())
        if action.startswith('queue-play '):
            self.assertTrue(playback.qq_setting_locks['mode'].locked())
        self.sent.append(action)
        if action.startswith('queue-play '):
            self.before = self.track(int(action.split()[1]) - 100)
        return 'ok'

    def request(self, overrides=None, action='skip', **headers):
        body = json.dumps({**self.data, **(overrides or {})}).encode() if action == 'skip' else b''
        h = server.Handler.__new__(server.Handler)
        h.path = '/api/control/' + action
        h.headers = {
            'X-Grain-Request': '1',
            'X-LyricPhase-Target': 'g',
            'Cookie': 'grain=test',
            'Content-Length': str(len(body)),
            **headers,
        }
        h.rfile, h.reply = io.BytesIO(body), Mock()
        h.do_POST()
        h.reply.assert_called_once()
        return h.reply.call_args.args[0]

    def test_immediate_step_and_inflight_jump_share_origin(self):
        headers = {server.SKIP_HEADER: 'first-1'}
        for landed in (False, True):
            with self.subTest(landed=landed):
                self.before = self.track(1)
                self.sent.clear()
                playback.last_qq_skip = None
                dispatched = threading.Event()

                def send(gen, command, start=self.clock, landed=landed, dispatched=dispatched):
                    if command == 'next':
                        self.assertEqual(self.clock, start)
                        if landed:
                            self.before = self.track(2)
                        dispatched.set()
                    return self.press(gen, command)

                with patch.object(playback, 'press', side_effect=send), ThreadPoolExecutor(2) as pool:
                    first = pool.submit(self.request, action='next', **headers)
                    self.assertTrue(dispatched.wait(1))
                    self.assertEqual(self.request(**{server.SKIP_HEADER: 'wrong-2'}), 409)
                    self.assertEqual(self.request(dict(delta=-2), **headers), 409)
                    self.assertEqual(self.request(Cookie='', **headers), 401)
                    self.assertFalse(playback.qq_rows.step.continued.is_set())
                    self.assertEqual(self.request(**headers), 200)
                    self.assertEqual(first.result(1), 202)
                self.assertEqual(self.request(**headers), 409)
                self.assertEqual(self.sent, ['next', 'queue-play 104'])

    def test_step_must_match_actual_origin_and_only_one_adjacent_row(self):
        for current, mode, key, age in [
            (3, 'order', '1', 0),
            (2, 'shuffle', '1', 0),
            (1, 'order', 'b', 0),
            (2, 'order', '1', 6),
        ]:
            step = playback.SkipStep(self.target, 'next', 'group-1')
            step.origin = self.track(1)
            playback.qq_rows.step = step
            self.before = self.track(current)
            self.mode = mode
            self.clock += age
            self.assertEqual(self.request(dict(key=key * 32), **{server.SKIP_HEADER: 'group-1'}), 409)
        self.assertEqual(self.sent, [])

    def test_confirmed_previous_uses_initial_position_even_after_first_response(self):
        step = playback.SkipStep(self.target, 'previous', 'group-2')
        step.origin = self.track(4)
        playback.qq_rows.step = step
        self.before = self.track(3)
        self.assertEqual(
            self.request(dict(index=4, delta=-3, key='4' * 32), **{server.SKIP_HEADER: 'group-2'}), 200
        )
        self.assertEqual(self.sent, ['queue-play 101'])

    def test_rejected_single_cannot_be_extended(self):
        headers = {server.SKIP_HEADER: 'first-1'}
        with patch.object(playback, 'press', return_value='投递失败'):
            self.assertEqual(self.request(action='next', **headers), 409)
        self.assertEqual(self.request(**headers), 409)
        self.assertEqual(self.request(action='next', **{server.SKIP_HEADER: 'invalid'}), 400)
        self.assertFalse(self.sent)

    def test_three_taps_each_direction_one_link_each(self):
        self.assertEqual(self.request(), 200)
        self.assertEqual(self.sent, ['queue-play 104'])
        self.assertEqual(self.request(dict(delta=-3, index=4, key='4' * 32)), 200)
        self.assertEqual(self.sent, ['queue-play 104', 'queue-play 101'])
        self.assertGreaterEqual(self.clock, 2 * playback.QQ_TRACK_SETTLE_SECONDS)

    def test_reject_unsupported_mode_stale_origin_and_bounds(self):
        for self.mode in ('single', 'shuffle', '无法读取播放模式'):
            self.assertEqual(self.request(), 409)
        self.mode = 'order'
        for update in (dict(key='b' * 32), dict(index=2), dict(revision='c' * 32), dict(delta=-2), dict(delta=5)):
            self.assertEqual(self.request(update), 409)
        self.before['controls'] = ['previous']
        self.assertEqual(self.request(), 409)
        self.assertFalse(self.sent)

    def test_no_fallback_when_row_is_ambiguous(self):
        for ids in ((100, 101, 102, 103, 0, 105), (100, 101, 102, 103, 105, 105), (101, 101, 102, 103, 104, 105)):
            self.queue = self.queue._replace(qq_ids=ids)
            self.assertEqual(self.request(), 409)
        self.assertFalse(self.sent)

    def test_unpaired_stale_target_and_invalid_body(self):
        for value in (True, 0, 1, -1, 3.0, '3', None):
            self.assertEqual(self.request(dict(delta=value)), 400)
        self.assertEqual(self.request(dict(index=True)), 400)
        self.assertEqual(self.request(dict(key='')), 400)
        self.assertEqual(self.request(Cookie=''), 401)
        self.assertEqual(self.request(**{'X-Grain-Request': ''}), 403)
        self.assertEqual(self.request(**{'X-LyricPhase-Target': 'old'}), 409)
        self.target = ('netease', 'g')
        self.assertEqual(self.request(), 404)
        self.assertFalse(self.sent)

    def test_failed_delivery_is_not_retried(self):
        with patch.object(playback, 'press', side_effect=['order', '投递失败']) as send:
            self.assertEqual(self.request(), 409)
            self.assertEqual([call.args[1] for call in send.call_args_list], ['mode', 'queue-play 104'])

    def test_target_changed_before_link(self):
        with patch.object(playback, 'target', side_effect=[self.target, self.target, ('netease', 'n')]):
            self.assertEqual(self.request(), 409)
        self.assertFalse(self.sent)
