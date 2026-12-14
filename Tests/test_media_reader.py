"""两条常驻读取管道独立校验播放器，不跨平台，也不参与指令重发。"""

import io
import json
import unittest
from unittest.mock import Mock, patch

import music
from bridge_fixture import playback


class ReaderTests(unittest.TestCase):
    def setUp(self):
        self.reader = music.MediaReader('/test/MediaReader.pl', music.QQ_BUNDLE)
        self.net = music.MediaReader('/test/MediaReader.pl', music.NETEASE_BUNDLE)
        self.addCleanup(self.net.close)
        self.addCleanup(self.reader.close)
        for name, value in (
            ('qq_reader', self.reader),
            ('netease_reader', self.net),
            ('TOOL', '/test/media-control'),
        ):
            op = patch.object(music, name, value)
            op.start()
            self.addCleanup(op.stop)

    def pipe(self, *results):
        proc = Mock(
            stdin=io.BytesIO(), stdout=io.BytesIO(b''.join(json.dumps(r).encode() + b'\n' for r in results))
        )
        proc.poll.return_value = None
        return proc

    def test_new_snapshot_for_each_query_and_same_child(self):
        proc = self.pipe(
            [dict(bundleIdentifier=music.QQ_BUNDLE, title='一')],
            [dict(bundleIdentifier=music.QQ_BUNDLE, title='二')],
            [],
        )
        with patch.object(music.subprocess, 'Popen', return_value=proc) as start:
            self.assertEqual(music.read_media(music.QQ_BUNDLE)['title'], '一')
            self.assertEqual(music.read_media(music.QQ_BUNDLE)['title'], '二')
            self.assertEqual(music.read_media(music.QQ_BUNDLE), {})
            self.assertEqual(proc.stdin.getvalue(), b'get\n' * 3)
            start.assert_called_once()

    def test_reader_exit_or_wrong_target_only_repeats_read(self):
        for proc in (self.pipe(), self.pipe([dict(bundleIdentifier=music.NETEASE_BUNDLE)])):
            with (
                patch.object(music.subprocess, 'Popen', return_value=proc),
                patch.object(music.subprocess, 'check_output', return_value=b'[]') as get,
                patch.object(playback, 'press') as press,
            ):
                self.assertEqual(music.read_media(music.QQ_BUNDLE), {})
                self.assertIsNone(self.reader.process)
                proc.wait.assert_called_once()
                get.assert_called_once()
                self.assertIn('--bundle-id=' + music.QQ_BUNDLE, get.call_args.args[0])
                press.assert_not_called()

    def test_netease_and_qq_pipes_are_separate(self):
        net = self.pipe(
            [dict(bundleIdentifier=music.NETEASE_BUNDLE, title='一')],
            [dict(bundleIdentifier=music.QQ_BUNDLE, title='错误')],
        )
        qq = self.pipe([dict(bundleIdentifier=music.QQ_BUNDLE, title='二')])
        with (
            patch.object(music.subprocess, 'Popen', side_effect=[net, qq]),
            patch.object(music.subprocess, 'check_output', return_value=b'[]') as fallback,
        ):
            self.assertEqual(music.read_media(music.NETEASE_BUNDLE)['title'], '一')
            self.assertEqual(music.read_media(music.QQ_BUNDLE)['title'], '二')
            self.assertEqual(music.read_media(music.NETEASE_BUNDLE), {})
            self.assertIn('--bundle-id=' + music.NETEASE_BUNDLE, fallback.call_args.args[0])
            self.assertIsNone(self.net.process)
            self.assertIs(self.reader.process, qq)

    def test_artwork_and_missing_reader_keep_original_path(self):
        with (
            patch.object(self.reader, 'read') as read,
            patch.object(music, 'netease_reader', None),
            patch.object(music.subprocess, 'check_output', return_value=b'[]') as get,
        ):
            music.read_media(music.QQ_BUNDLE, artwork=True)
            music.read_media(music.NETEASE_BUNDLE)
            read.assert_not_called()
            self.assertEqual(get.call_count, 2)
            self.assertNotIn('--no-artwork', get.call_args_list[0].args[0])
            self.assertIn('--bundle-id=' + music.NETEASE_BUNDLE, get.call_args_list[1].args[0])

    def test_fallback_must_confirm_bundle_for_metadata_and_art(self):
        wrong = json.dumps([dict(bundleIdentifier=music.NETEASE_BUNDLE)]).encode()
        with (
            patch.object(music, 'qq_reader', None),
            patch.object(music.subprocess, 'check_output', return_value=wrong) as call,
        ):
            for artwork in (True, False):
                with self.assertRaises(ValueError):
                    music.read_media(music.QQ_BUNDLE, artwork=artwork)
            with self.assertRaises(ValueError):
                music.read_media('unknown')
            self.assertEqual(call.call_count, 2)
