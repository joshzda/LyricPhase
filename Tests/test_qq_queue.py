import unittest
from unittest.mock import patch

from bridge_fixture import playback, server
from music import MUSIC, Player, QueueArchive, Song, qq_selectable_rows


class QQQueueTests(unittest.TestCase):
    selection = ('qq', 'gen')

    def setUp(self):
        self.start = Song('一', 70, '歌手', '', 'A', '')
        self.end = self.start._replace(title='三', mid='C')
        self.q = QueueArchive((), (self.start, None, self.end), 0, 'revision', (101, 0, 103))
        self.snapshot = dict(key='k', title='一', artist='歌手', mid='A', duration=70, playing=True)
        self.calls = []

        def send(gen, action):
            self.calls.append((gen, action))
            self.snapshot.update(mid='C', title='三')
            return 'ok'

        for obj, key, fn in [
            (playback, 'target', lambda: self.selection),
            (playback, 'press', send),
            (playback.player, 'state', lambda *a, **k: self.snapshot.copy()),
            (MUSIC['qq'], 'queue', lambda gen: self.q),
        ]:
            op = patch.object(obj, key, side_effect=fn)
            op.start()
            self.addCleanup(op.stop)

    def test_select_nonadjacent_once(self):
        self.assertEqual(playback.select_qq_row(self.selection, 'revision', 2), 'ok')
        self.assertEqual(self.calls, [('gen', 'queue-play 103')])

    def test_duplicate_ids_mids_and_missing_rows(self):
        self.assertEqual(qq_selectable_rows(self.q._replace(qq_ids=(103, 0, 103))), [False, False, False])
        self.assertEqual(qq_selectable_rows(self.q._replace(tracks=(self.start, None, self.start))), [False] * 3)
        self.assertEqual(qq_selectable_rows(self.q._replace(qq_ids=(0, 0, 103))), [False, False, True])

    def test_reject_before_writing(self):
        for sel, rev, idx in [
            (self.selection, 'old', 2),
            (self.selection, 'revision', 1),
            (self.selection, 'revision', 9),
            (('qq', 'old'), 'revision', 2),
            (('netease', 'gen'), 'revision', 2),
        ]:
            self.assertNotEqual(playback.select_qq_row(sel, rev, idx), 'ok')
        self.snapshot.update(key='')
        self.assertNotEqual(playback.select_qq_row(self.selection, 'revision', 2), 'ok')
        self.assertFalse(self.calls)

    def test_changed_queue_after_delivery(self):
        with patch.object(MUSIC['qq'], 'queue', side_effect=[self.q, self.q._replace(revision='changed')]):
            self.assertNotEqual(playback.select_qq_row(self.selection, 'revision', 2), 'ok')
        self.assertEqual(len(self.calls), 1)

    def test_single_target_sample_does_not_confirm_selection(self):
        initial = self.snapshot.copy()
        selected = dict(initial, mid='C', title='三')
        samples = iter((initial, selected))
        now = [0.0]

        def tick(seconds):
            now[0] += seconds

        with (
            patch.object(playback.player, 'state', side_effect=lambda *a, **k: next(samples, initial)),
            patch.object(server.time, 'monotonic', side_effect=lambda: now[0]),
            patch.object(server.time, 'sleep', side_effect=tick),
        ):
            self.assertIn('未确认', playback.select_qq_row(self.selection, 'revision', 2))
        self.assertEqual(self.calls, [('gen', 'queue-play 103')])

    def test_queue_updated_while_confirming_target_row(self):
        changed = self.q._replace(revision='new')
        with patch.object(MUSIC['qq'], 'queue', side_effect=[self.q, self.q, changed]):
            self.assertIn('已变化', playback.select_qq_row(self.selection, 'revision', 2))
        self.assertEqual(self.calls, [('gen', 'queue-play 103')])

    def test_current_playing_row_is_not_restarted(self):
        self.assertEqual(playback.select_qq_row(self.selection, 'revision', 0), 'ok')
        self.assertEqual(self.calls, [])

    def test_paused_seek_cannot_start_qq_accidentally(self):
        self.snapshot.update(playing=False, controls=['play', 'seek'])
        self.assertIn('暂停', playback.media_control(self.selection, 'seek', key='k', seconds=25))
        self.assertFalse(self.calls)

    def test_seek_and_play_single_delivery(self):
        self.snapshot.update(playing=False, controls=['play', 'seek'], position=1)

        def sample(*a, **k):
            if self.calls:
                self.snapshot.update(playing=True, position=self.snapshot['position'] + 0.2)
            return self.snapshot.copy()

        def seek(gen, action):
            self.calls.append(action)
            self.snapshot.update(position=25)
            return 'ok'

        with (
            patch.object(playback.player, 'state', side_effect=sample),
            patch.object(playback, 'press', side_effect=seek),
        ):
            self.assertEqual(
                playback.media_control(self.selection, 'seek', key='k', seconds=25, resume=True), 'ok'
            )
        self.assertEqual(self.calls, ['seek 25'])

    def test_pause_freezes_qq_position(self):
        p = Player()
        r = dict(title='一', duration=70, elapsedTime=0, elapsedTimeNow=32, playing=True)
        with (
            patch.object(MUSIC['qq'], 'media', return_value=r),
            patch.object(MUSIC['qq'], 'match', return_value=('A', '')),
        ):
            a = p.state(*self.selection, fresh=True)
            r.update(playing=False, elapsedTimeNow=33)
            b = p.state(*self.selection, fresh=True)
            r.update(elapsedTimeNow=38)
            c = p.state(*self.selection, fresh=True)
        self.assertGreaterEqual(b['position'], a['position'])
        self.assertEqual(c['position'], b['position'])
