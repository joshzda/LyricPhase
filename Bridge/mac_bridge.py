"""Mac 助手的标准输入输出协议。只有读取请求可以共享回执。"""

import secrets
import threading
from concurrent.futures import Future, TimeoutError
from contextlib import nullcontext


class MacReplies:
    """按请求号分发应答，慢速的网易云队列探测不占用播放通道。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.commands = threading.Lock()
        self.pending = {}
        self.probes = {}
        self.closed = False

    def receive(self, stream):
        try:
            for line in stream:
                identifier, separator, result = line.rstrip('\n').partition(' ')
                if separator:
                    with self.lock:
                        reply = self.pending.pop(identifier, None)
                    if reply:
                        reply.set_result(result)
        finally:
            with self.lock:
                self.closed = True
                waiting, self.pending = self.pending, {}
            for reply in waiting.values():
                reply.set_result('Mac 控制连接已断开')

    def ask(self, action, timeout=7):
        # 点按原生列表可能需要等 WebKit 绘制。此时仍要及时识别改选、暂停与目标变更。
        command = action.partition(' ')[2]
        probe = command.startswith('netease-rows ')
        query = action == 'target' or command in ('netease-settings', 'netease-session', 'netease-navigation')
        with nullcontext() if probe or query else self.commands:
            return self._send(action, timeout, probe)

    def _send(self, action, timeout, probe):
        request_id = None
        try:
            with self.lock:
                if self.closed:
                    return 'Mac 控制连接已断开'
                # 同一播放器实例、同一曲序的并发读共享一次扫描。结果不跨轮次缓存。
                reply = self.probes.get(action) if probe else None
                if reply is None:
                    request_id = secrets.token_hex(8)
                    self.pending[request_id] = reply = Future()
                    if probe:
                        self.probes[action] = reply
                    print('command', request_id, action, flush=True)
            return reply.result(timeout=timeout)
        except TimeoutError:
            return 'Mac 控制超时'
        except OSError:
            return 'Mac 控制连接已断开'
        finally:
            if request_id is not None:
                with self.lock:
                    if self.pending.pop(request_id, None) is not None:
                        reply.set_result('Mac 控制超时')
                    if probe:
                        self.probes.pop(action, None)
