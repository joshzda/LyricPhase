"""QQ 列表点歌的网络乱序、等待投递、加载交接和旧回执。"""

import io
import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

from bridge_fixture import playback, server
from music import MUSIC, QueueArchive, Song


class QueueOrderTests(unittest.TestCase):
    def setUp(self):
        self.selection = ('qq', 'g')
        tracks = tuple(Song(str(i), 60, '', '', str(i), '') for i in range(4))
        self.queue = QueueArchive((), tracks, -1, 'b' * 32, (100, 101, 102, 103))
        self.row = 0
        self.clock = 0
        self.sent = []
        self.start = self.last_send = 0
        self.before_sample = self.on_tick = lambda: None
        self.stuck = False
        for obj, name, value in (
            (playback, 'target', lambda: self.selection),
            (playback, 'qq_rows', playback.RowRequests()),
            (MUSIC['qq'], 'queue', lambda gen: self.queue),
            (playback.player, 'state', self.sample),
            (playback, 'press', self.press),
            (server.time, 'monotonic', lambda: self.clock),
            (server.time, 'sleep', self.tick),
        ):
            op = patch.object(obj, name, value)
            op.start()
            self.addCleanup(op.stop)

    def tick(self, dt):
        self.clock += dt
        self.on_tick()

    def sample(self, *args, **kw):
        self.before_sample()
        i = str(self.row)
        return dict(playing=True, position=self.clock - self.last_send, title=i, mid=i, key=i)

    def press(self, generation, action):
        self.assertTrue(playback.control_lock.locked())
        self.assertEqual(generation, 'g')
        row = int(action.split()[1]) - 100
        self.sent.append(row)
        self.last_send = self.clock
        if not self.stuck:
            self.row = row
        return 'ok'

    def request(self, index, sequence, client='tab-1', rev=None, **headers):
        payload = dict(index=index, revision=rev or self.queue.revision)
        if client is not None:
            payload.update(client=client, sequence=sequence)
        data = json.dumps(payload).encode()
        h = server.Handler.__new__(server.Handler)
        h.path = '/api/control/queue'
        h.headers = {
            'X-Grain-Request': '1',
            'X-LyricPhase-Target': 'g',
            'Cookie': 'grain=test',
            'Content-Length': str(len(data)),
            **headers,
        }
        h.rfile, h.reply = io.BytesIO(data), Mock()
        h.do_POST()
        h.reply.assert_called_once()
        status, body = h.reply.call_args.args
        if status == 202:
            self.assertEqual(body, {'superseded': True})
        return status

    def test_delayed_or_replayed_choice_cannot_override_newer_choice(self):
        self.assertEqual(self.request(2, 20), 200)
        self.assertEqual(self.request(1, 19), 202)
        self.assertEqual(self.request(3, 20), 202)
        self.assertEqual(self.sent, [2])
        self.assertEqual(self.request(3, 1, 'other-1'), 200)
        self.assertEqual(self.request(2, 18), 202)
        self.assertEqual(self.sent, [2, 3])

    def test_rejected_request_does_not_displace_a_valid_choice(self):
        self.assertEqual(self.request(1, 1), 200)
        active = playback.qq_rows.latest
        self.assertEqual(self.request(2, 4, rev='c' * 32), 409)
        self.assertEqual(self.request(2, 5, Cookie=''), 401)
        self.assertEqual(self.request(2, 6, **{'X-LyricPhase-Target': 'old'}), 409)
        self.assertEqual(self.request(99, 7), 409)
        for value in (None, 0, True, -1, '9', 5.0, 2**53):
            self.assertEqual(self.request(2, value), 400)
        self.assertFalse(active.is_set())
        self.assertEqual(self.request(2, 2), 200)
        self.assertEqual(self.sent, [1, 2])

    def test_only_latest_waiting_row_is_delivered(self):
        # 第一条在读取状态时卡住，其余两条已经到达，尚未取得控制锁。
        arrived = threading.Event()
        release = threading.Event()

        def hold():
            self.before_sample = lambda: None
            arrived.set()
            self.assertTrue(release.wait(2))

        self.before_sample = hold
        with ThreadPoolExecutor(3) as pool:
            first = pool.submit(self.request, 1, 1)
            self.assertTrue(arrived.wait(2))
            queued = playback.qq_rows.latest
            second = pool.submit(self.request, 2, 2)
            self.assertTrue(queued.wait(2))
            queued = playback.qq_rows.latest
            last = pool.submit(self.request, 3, 3)
            self.assertTrue(queued.wait(2))
            release.set()
            self.assertEqual([f.result(2) for f in (first, second, last)], [202, 202, 200])
        self.assertEqual(self.sent, [3])

    def test_change_mind_while_qq_is_loading_then_return_to_original(self):
        self.stuck = True
        loading = threading.Event()

        def wait_for_pick():
            self.on_tick = lambda: None
            initial = playback.qq_rows.latest
            loading.set()
            self.assertTrue(initial.wait(2))
            self.stuck = False
            self.row = 1

        self.on_tick = wait_for_pick
        with ThreadPoolExecutor(2) as pool:
            old = pool.submit(self.request, 1, 1)
            self.assertTrue(loading.wait(2))
            self.assertEqual(self.request(0, 2), 200)
            self.assertEqual(old.result(2), 202)
        self.assertEqual(self.sent, [1, 0])
        self.assertLess(self.last_send, playback.QQ_TRACK_SETTLE_SECONDS)
        self.assertEqual(self.row, 0)

    def test_timed_out_link_does_not_turn_return_to_original_into_noop(self):
        self.stuck = True
        self.assertEqual(self.request(1, 1), 409)
        self.stuck = False
        self.assertEqual(self.request(0, 2), 200)
        self.assertEqual(self.request(0, 3), 200)
        self.assertEqual(self.sent, [1, 0])

    def test_legacy_payload_and_bounded_history(self):
        self.assertEqual(self.request(1, 0, client=None), 200)
        for i in range(140):
            self.assertEqual(self.request(1, 1, 'page-' + str(i)), 200)
        self.assertLessEqual(len(playback.qq_rows.sequences), 128)
        self.assertEqual(self.sent, [1])
