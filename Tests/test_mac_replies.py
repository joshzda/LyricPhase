"""模拟 Mac 管道。慢速探测、乱序返回、超时和断开均不能串单。"""

import os
import socket
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from threading import Thread
from unittest.mock import patch

import mac_bridge
from bridge_fixture import server


class ServiceLifetimeTests(unittest.TestCase):
    def test_assistant_pipe_eof_exits_listener(self):
        # 使用独立的回环端口和空管道，测试助手在服务刚启动时退出的情形。
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        env = dict(
            os.environ,
            GRAIN_PORT=str(port),
            GRAIN_LOOPBACK_ONLY='1',
            GRAIN_DEVICE='test',
            GRAIN_MEDIA_CONTROL=sys.executable,
            GRAIN_TOKEN='test',
            GRAIN_PIN='000000',
        )
        result = subprocess.run(
            [sys.executable, '-EsBu', server.__file__],
            env=env,
            input=b'',
            capture_output=True,
            timeout=5,
            check=True,
        )
        self.assertEqual(result.stdout.strip(), b'ready')
        with socket.socket() as sock:
            sock.settimeout(1)
            self.assertNotEqual(sock.connect_ex(('127.0.0.1', port)), 0)


class MacRepliesTests(unittest.TestCase):
    def setUp(self):
        self.bridge = mac_bridge.MacReplies()
        self.incoming, self.outgoing = Queue(), Queue()
        self.worker = Thread(target=self.bridge.receive, args=(iter(self.incoming.get, None),))
        self.worker.start()
        self.pool = ThreadPoolExecutor(max_workers=4)
        self.writer = patch.object(mac_bridge, 'print', self.send, create=True)
        self.writer.start()
        self.probe = 'g netease-rows ' + 'a' * 64

    def send(self, kind, identifier, action, flush):
        self.assertEqual(kind, 'command')
        self.assertTrue(flush)
        self.outgoing.put((identifier, action))

    def next_id(self, expected):
        identifier, action = self.outgoing.get(timeout=1)
        self.assertEqual(action, expected)
        return identifier

    def tearDown(self):
        self.incoming.put(None)
        self.worker.join(timeout=1)
        self.pool.shutdown()
        self.writer.stop()
        self.assertFalse(self.bridge.pending)
        self.assertFalse(self.bridge.probes)

    def test_rows_do_not_block_control_and_do_not_share_with_another_target(self):
        read = self.pool.submit(self.bridge.ask, self.probe)
        read_id = self.next_id(self.probe)
        other = self.probe.replace('g ', 'new ', 1)
        second = self.pool.submit(self.bridge.ask, other)
        second_id = self.next_id(other)
        pause = self.pool.submit(self.bridge.ask, 'g pause')
        control_id = self.next_id('g pause')
        self.incoming.put(control_id + ' ok\n')
        self.assertEqual(pause.result(timeout=1), 'ok')
        self.assertFalse(read.done())
        self.incoming.put(second_id + ' rows 3,4\n')
        self.incoming.put(read_id + ' rows 1,2\n')
        self.assertEqual(read.result(timeout=1), 'rows 1,2')
        self.assertEqual(second.result(timeout=1), 'rows 3,4')

    def test_only_inflight_queue_reads_are_shared(self):
        read = self.pool.submit(self.bridge.ask, self.probe)
        identifier = self.next_id(self.probe)
        self.assertIn('超时', self.bridge.ask(self.probe, timeout=0.01))
        self.assertTrue(self.outgoing.empty())
        self.incoming.put(identifier + ' rows 3,4\n')
        self.assertEqual(read.result(timeout=1), 'rows 3,4')
        self.assertIn('超时', self.bridge.ask(self.probe, timeout=0.01))
        self.assertNotEqual(identifier, self.next_id(self.probe))

    def test_late_reply_is_discarded_after_timeout(self):
        self.assertIn('超时', self.bridge.ask('g pause', timeout=0.01))
        old_id = self.next_id('g pause')
        read = self.pool.submit(self.bridge.ask, 'target')
        new_id = self.next_id('target')
        self.incoming.put(old_id + ' ok\n')
        self.incoming.put(new_id + ' g netease\n')
        self.assertEqual(read.result(timeout=1), 'g netease')

    def test_eof_releases_waiting_requests(self):
        read = self.pool.submit(self.bridge.ask, self.probe)
        self.next_id(self.probe)
        self.incoming.put(None)
        self.assertIn('断开', read.result(timeout=1))
        self.assertIn('断开', self.bridge.ask('target'))
        self.assertTrue(self.outgoing.empty())

    def test_metadata_read_does_not_wait_for_panel(self):
        direct = self.pool.submit(self.bridge.ask, 'g netease-direct abc 2')
        first = self.next_id('g netease-direct abc 2')
        for cmd in ('target', 'g netease-settings', 'g netease-session', 'g netease-navigation'):
            read = self.pool.submit(self.bridge.ask, cmd)
            self.incoming.put(self.next_id(cmd) + ' ok\n')
            self.assertEqual(read.result(timeout=1), 'ok')
        self.assertFalse(direct.done())
        self.incoming.put(first + ' unavailable\n')
        self.assertEqual(direct.result(timeout=1), 'unavailable')
