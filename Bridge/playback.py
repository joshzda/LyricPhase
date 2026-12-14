"""为当前播放器投递指令，核对媒体回执、队列版本和连续操作。"""

import hashlib
import math
import plistlib
import re
import secrets
import subprocess
import threading
import time
from collections import OrderedDict
from contextlib import nullcontext

import netease_settings as netease
from mac_bridge import MacReplies
from music import MUSIC, VERIFIED_COMMANDS, Player, qq_selectable_rows, queue_index

player = Player(confirm_paused_session=lambda generation, pid: press(generation, 'netease-session') == str(pid))
control_lock = threading.Lock()
# QQ 的模式勾选可能迟到。只串行化同一设置，不让确认等待阻塞其他操作。
qq_setting_locks = {name: threading.Lock() for name in ('volume', 'mode')}
netease_setting_locks = {name: threading.Lock() for name in ('volume', 'mode')}
mac_replies = MacReplies()


def target():
    generation, _, platform = mac_replies.ask('target').partition(' ')
    if not re.fullmatch(r'[0-9a-f-]{36}', generation) or platform not in ('waiting', *MUSIC):
        raise RuntimeError('Mac 暂时无法确定播放器')
    return platform, generation


def press(generation, action):
    return mac_replies.ask(f'{generation} {action}')


QUEUE_ERRORS = (
    OSError,
    ValueError,
    IndexError,
    KeyError,
    TypeError,
    AttributeError,
    plistlib.InvalidFileException,
)
MEDIA_ERRORS = (OSError, RuntimeError, ValueError, subprocess.SubprocessError)
STALE_TARGET = 'Mac 上的播放器已切换，请重试'
# 按行点歌必须同时核对曲序和目标行。上下首缺少可靠标识时也使用完整观察期。
QQ_TRACK_SETTLE_SECONDS = 0.65
# QQ 11.11.1 会接收但忽略过密的上下首。仅约束相邻两次相对切歌的投递起点。
QQ_SKIP_INTERVAL = 1.08
last_qq_skip = None
STEP_MERGED = '已并入连续切歌'


class SkipStep:
    """首击不等后续点击。仅同一组的点歌请求可以结束首击的确认。"""

    def __init__(self, selection, action, identifier):
        self.selection = selection
        self.action = action
        self.identifier = identifier
        self.started = time.monotonic()
        self.continued = threading.Event()
        self.origin = None

    def matches(self, selection, identifier, delta):
        return (
            self.selection == selection
            and self.identifier == identifier
            and self.action == ('next' if delta > 0 else 'previous')
            and time.monotonic() - self.started < 5
        )


class RowRequests:
    """在等待播放器锁之前登记点选。迟到的同页请求不能撤销更新的选择。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.sequences = OrderedDict()
        self.latest = None
        self.selection = None
        # 更换首击、记录已发出的 QQ 链接和更新定位进度时，投递方须持有 control_lock。
        self.step = None
        self.progress = None
        self.unconfirmed = None

    def register(self, selection, client, sequence):
        with self.lock:
            if client is not None:
                key = selection, client
                if sequence <= self.sequences.get(key, 0):
                    return None
                self.sequences[key] = sequence
                self.sequences.move_to_end(key)
                if len(self.sequences) > 128:
                    self.sequences.popitem(last=False)
            if self.latest:
                self.latest.set()
            self.selection = selection
            self.latest = threading.Event()
            return self.latest

    def cancel(self, selection):
        with self.lock:
            if self.selection == selection and self.latest:
                self.latest.set()


ROW_SUPERSEDED = '已由新的点歌取代'


# 网易云与 QQ 独立排序。原生面板不可用时，只有明确支持进程静音的助手可连续定位。
qq_rows = RowRequests()
netease_rows = RowRequests()


class NeteaseStep(SkipStep):
    """首击永远只发一次。连点必须接在已经确认的那一首之后。"""

    def __init__(self, selection, action, identifier):
        super().__init__(selection, action, identifier)
        self.adjacent = None

    def prepare(self, queue, index, key, delta, mode='order'):
        size = len(queue.tracks)
        if (
            mode not in ('order', 'cycle')
            or not self.origin
            or not self.origin.get('mid')
            or self.origin['key'] != key
            or not 0 <= index < size
            or queue_index(queue, self.origin) != index
            or self.action not in self.origin['controls']
            or size < 2
            or (mode != 'cycle' and not 0 <= index + delta < size)
        ):
            return False
        adjacent = (index + (1 if delta > 0 else -1)) % size
        track = queue.tracks[adjacent]
        if not track or not track.mid or sum(bool(t and t.mid == track.mid) for t in queue.tracks) != 1:
            return False
        self.adjacent = track.mid
        return True

    def native_arrived(self, state):
        # 首击后，原生队列可能先更新，媒体会话稍后才补全标题和时长。
        return bool(
            self.adjacent
            and self.origin
            and (not state.get('key') or state.get('mid') in (self.origin['mid'], self.adjacent))
            and netease.read('transport') == (self.adjacent, True)
        )


def netease_digest(queue):
    if not queue.tracks or any(
        not t or not isinstance(t.mid, str) or not re.fullmatch('[1-9][0-9]{0,18}', t.mid) for t in queue.tracks
    ):
        return ''
    return hashlib.sha256(','.join(t.mid for t in queue.tracks).encode('ascii')).hexdigest()


def netease_visible(selection, queue):
    digest = netease_digest(queue)
    if not digest or selection[0] != 'netease':
        return set()
    reply = press(selection[1], 'netease-rows ' + digest)
    if not re.fullmatch(r'rows [0-9]{1,7}(?:,[0-9]{1,7}){0,79}', reply):
        return set()
    rows = {int(x) for x in reply[5:].split(',')}
    return rows if max(rows) < len(queue.tracks) else set()


def netease_route(queue, start, goal, mode):
    """返回每步对应的真实行号。随机取原生 randomOrder，不切模式、不写入队列。"""
    if mode not in netease.NEXT_MODE or queue.netease_random is None:
        return None
    order = queue.netease_random if mode == 'shuffle' else range(len(queue.tracks))
    if not order or start not in order or goal not in order:
        return None
    a, b = order.index(start), order.index(goal)
    distance = b - a
    if mode in ('cycle', 'shuffle') and abs(distance) * 2 > len(order):
        distance += len(order) if distance < 0 else -len(order)
    step = 1 if distance > 0 else -1
    return (
        'next' if step > 0 else 'previous',
        [order[(a + step * i) % len(order)] for i in range(1, abs(distance) + 1)],
    )


def netease_choices(selection, queue, state, current):
    if (
        current < 0
        or queue.netease_random is None
        or not state.get('mid')
        or state['mid'] != queue.tracks[current].mid
    ):
        return set()
    native = netease.read('navigation')
    if not native or native[1] != state['mid']:
        return set()
    capability = press(selection[1], 'netease-navigation')
    if (
        capability == 'quiet'
        and (native[0] != 'shuffle' or queue.netease_random)
        and {'next', 'previous'} <= set(state['controls'])
    ):
        return set(range(len(queue.tracks)))
    if capability in ('panel', 'quiet'):
        return netease_visible(selection, queue)
    return set()


def confirm_netease(selection, queue, index, mode, superseded, *, final=True):
    # 只等已经投递的动作，不因媒体信息滞后重发。分段定位时可用原生行号交接，
    # 最终确认必须同时看到客户端和系统媒体会话稳定地播放目标曲目。
    expected = queue.tracks[index].mid
    deadline = time.monotonic() + (5 if final else 2.5)
    matched = None
    while time.monotonic() < deadline:
        time.sleep(0.04)
        if target() != selection:
            return STALE_TARGET
        if MUSIC['netease'].queue(selection[1]).revision != queue.revision:
            return '网易云播放列表已变化，已停止点歌'
        native = netease.read('navigation')
        if native and native[0] != mode:
            return '网易云播放模式已变化，已停止点歌'
        if native == (mode, expected, True):
            if not final and not superseded.is_set():
                return 'ok'
            actual = player.state(*selection, fresh=True)
            if actual.get('playing') and actual.get('mid') == expected and queue_index(queue, actual) == index:
                now = time.monotonic()
                if matched is None:
                    matched = now
                elif now - matched >= 0.15:
                    return ROW_SUPERSEDED if superseded.is_set() else 'ok'
                continue
        matched = None
    return '网易云没有确认目标歌曲，未重复点播'


class NeteaseReleaseError(RuntimeError):
    pass


def navigate_netease(selection, queue, origin, index, mode, controls, superseded):
    """仅在确定尚未点按原生行时调用。每步只发一次，按小段确认，改选后停止追加。"""
    generation = selection[1]
    route = netease_route(queue, origin, index, mode)
    if not route or not route[1] or route[0] not in controls:
        return '网易云当前无法定位该行，请在 Mac 打开播放列表'
    action, path = route
    quiet = len(path) > 1
    identifier = secrets.token_hex(8)
    command = f'quiet-step {identifier} {action}' if quiet else action
    if superseded.is_set():
        return ROW_SUPERSEDED
    if quiet:
        status = press(generation, 'netease-silence ' + identifier)
        if status != 'ok':
            return status
    try:
        # 当前行的存储更新慢于实际选曲。每段只允许看到这段内已经请求过的行。
        allowed = {queue.tracks[origin].mid}
        start = time.monotonic()
        last_sent = None
        for i, row in enumerate(path, 1):
            if last_sent is not None:
                time.sleep(max(0, 0.04 - (time.monotonic() - last_sent)))
            if target() != selection:
                return STALE_TARGET
            if MUSIC['netease'].queue(generation).revision != queue.revision:
                return '网易云播放列表已变化，已停止定位'
            native = netease.read('navigation')
            if not native or native[0] != mode or native[1] not in allowed:
                return '网易云播放顺序或当前歌曲已变化，已停止定位'
            if time.monotonic() - start > 55:
                return '网易云选歌时间过长，已停止定位'
            if superseded.is_set():
                if last_sent is None:
                    return ROW_SUPERSEDED
                return confirm_netease(selection, queue, path[i - 2], mode, superseded)
            last_sent = time.monotonic()
            sent = press(generation, command)
            if sent != 'ok':
                return sent
            netease_rows.progress = (selection, queue.revision, index, i, len(path))
            allowed.add(queue.tracks[row].mid)
            if i == len(path) or i % 12 == 0:
                result = confirm_netease(selection, queue, row, mode, superseded, final=i == len(path))
                if result != 'ok':
                    return result
                allowed = {queue.tracks[row].mid}
        return 'ok'
    finally:
        netease_rows.progress = None
        if quiet:
            status = press(generation, 'netease-release ' + identifier)
            if status not in ('ok', STALE_TARGET):
                raise NeteaseReleaseError('无法确认网易云声音已恢复，请检查 Mac 助手')


def select_netease_row(selection, revision, index, superseded, relative=None):
    if superseded.is_set():
        return ROW_SUPERSEDED
    if selection[0] != 'netease' or target() != selection:
        return STALE_TARGET
    music = MUSIC['netease']
    before = player.state(*selection, fresh=True)
    queue = music.queue(selection[1])
    origin = queue_index(queue, before)
    if queue.revision != revision or not 0 <= index < len(queue.tracks) or queue.netease_random is None:
        return '网易云队列或当前歌曲已变化'
    native = netease.read('navigation')
    if not native or native[0] not in netease.NEXT_MODE:
        return '暂时无法确认网易云播放顺序'
    mode, mid, playing = native
    if relative:
        step, delta, key = relative
        if not step.prepare(queue, index, key, delta, mode) or (
            before.get('key') and before.get('mid') not in (step.origin['mid'], step.adjacent)
        ):
            return '网易云播放顺序或起始歌曲已变化'
        # 首击也可能先在系统媒体会话生效。只等客户端赶上，不补发首击。
        deadline = time.monotonic() + 1.2
        while before.get('mid') == step.adjacent and mid == step.origin['mid'] and time.monotonic() < deadline:
            time.sleep(0.04)
            if superseded.is_set():
                return ROW_SUPERSEDED
            if target() != selection:
                return STALE_TARGET
            if music.queue(selection[1]).revision != revision:
                return '网易云播放列表已变化，已停止切歌'
            updated = netease.read('navigation')
            if not updated or updated[0] != mode:
                return '网易云播放顺序或起始歌曲已变化'
            _, mid, playing = updated
        if mid != step.adjacent or not playing:
            return '网易云播放顺序或起始歌曲已变化'
        origin = (index + (1 if delta > 0 else -1)) % len(queue.tracks)
        index = (index + delta) % len(queue.tracks)
    elif origin < 0 or not before.get('mid') or before['mid'] != mid:
        return '网易云当前歌曲已变化，请重新选歌'
    song = queue.tracks[index]
    if not song or not song.mid or sum(1 for t in queue.tracks if t and t.mid == song.mid) != 1:
        return '网易云队列中有无法区分的歌曲'
    digest = netease_digest(queue)
    if not digest or target() != selection:
        return STALE_TARGET
    if superseded.is_set():
        return ROW_SUPERSEDED
    if origin == index:
        if relative:
            return confirm_netease(selection, queue, index, mode, superseded)
        return 'ok' if before['playing'] else media_control(selection, 'play', key=before['key'])
    # Swift 只有在确认未投递点按时才返回 unavailable。超时或投递后未确认都不可再次切歌。
    sent = press(selection[1], 'netease-direct ' + digest + ' ' + str(index))
    if sent == 'unavailable':
        controls = step.origin['controls'] if relative else before['controls']
        return navigate_netease(selection, queue, origin, index, mode, controls, superseded)
    if sent != 'ok':
        return sent
    return confirm_netease(selection, queue, index, mode, superseded)


def wait_media_sample(start, sent_at, step=None, *, locating=False):
    # 只在操作刚发出时高频读取。慢响应退回低频，不因重读而再次投递。
    interval = 0.035 if start - sent_at < 1.25 else 0.13
    if locating and start - sent_at < 0.85:
        interval = 0.015
    delay = max(0.012, interval - (time.monotonic() - start))
    if step:
        step.continued.wait(delay)
    else:
        time.sleep(delay)


def netease_seek_landed(before, current, seconds):
    # 实测暂停后有时还会补报一次旧进度，播放中 elapsedTimeNow 则能自然经过目标。
    # 只认网易云新发布的定位起点。已经暂停在目标处时无需等一次重复发布。
    anchor = current.get('mediaAnchor')
    if anchor and (type(anchor[0]) not in (float, int) or not math.isfinite(anchor[0])):
        # 缺失进度时供页面显示的 0 不能用于确认“回到开头”。
        return False
    if not current['playing']:
        return abs(current['position'] - seconds) <= 0.05
    if not anchor or abs(anchor[0] - seconds) > 0.08:
        return False
    # 媒体时间戳只有整秒。同一秒内重听同一句，还可以通过外推位置实际回退来确认。
    return anchor != before.get('mediaAnchor') or current['position'] < before['position'] - 0.05


def send_control(selection, action, identifier=None, **options):
    """首击和后续连点共享同一组标识，投递失败或下一次控制会使旧标识失效。"""
    is_netease = selection[0] == 'netease'
    rows = netease_rows if is_netease else qq_rows
    if is_netease and action == 'pause':
        rows.cancel(selection)
    with control_lock:
        step_type = NeteaseStep if is_netease else SkipStep
        rows.step = step_type(selection, action, identifier) if identifier else None
        result = None
        try:
            result = media_control(selection, action, step=rows.step, **options)
            return result
        finally:
            if result not in ('ok', STEP_MERGED):
                rows.step = None


def media_control(selection, action, key=None, seconds=None, resume=False, step=None):
    """每个动作只投递一次。以选中播放器的实时媒体状态确认结果。调用者持有 control_lock。"""
    global last_qq_skip
    platform, generation = selection
    if action not in VERIFIED_COMMANDS.get(platform, {}):
        return '当前播放器仅供查看'
    qq_skip = platform == 'qq' and action in ('next', 'previous')
    if qq_skip and last_qq_skip and last_qq_skip[0] == generation:
        remaining = last_qq_skip[1] + QQ_SKIP_INTERVAL - time.monotonic()
        if remaining > 0:
            if step:
                step.continued.wait(remaining)
            else:
                time.sleep(remaining)
            if target() != selection:
                return STALE_TARGET
    before = player.state(*selection, fresh=True)
    if target() != selection:
        return STALE_TARGET
    if key is not None and key != before['key']:
        return '歌曲已切换，请重新拖动'
    if action not in before['controls'] or (resume and not before['playing'] and 'play' not in before['controls']):
        return '播放器当前没有开放此操作'
    if platform == 'qq' and action == 'seek' and not before['playing'] and not resume:
        return 'QQ 暂停时调整进度会开始播放，请先播放或选择从歌词位置播放'
    if seconds is not None and seconds > before['duration']:
        return '进度超出当前歌曲时长'
    if (
        platform == 'netease'
        and action == 'seek'
        and not before['playing']
        and before.get('pausedAt') is not None
        and abs(before['pausedAt'] - seconds) < 0.0005
    ):
        # 网易云对同一暂停点可能不再发布进度。只认这首歌实际报告过且仍暂停的精确位置。
        # 重复拖到原位无需指令，从此处播放也只发一次播放。
        if not resume:
            return 'ok'
        action = 'play'
    if action in ('play', 'pause') and before['playing'] == (action == 'play'):
        return 'ok'
    if step:
        step.origin = before
        if step.continued.is_set():
            return STEP_MERGED
    command = 'seek ' + str(seconds) if action == 'seek' else action
    sent_at = time.monotonic()
    result = press(generation, command)
    if result != 'ok':
        return result
    if qq_skip:
        last_qq_skip = generation, sent_at
    deadline = time.monotonic() + 5
    previous_position = None
    playing_since = None
    changed_key, changed_at = None, 0
    advancing_from = None
    resumed_at = None
    landed = False
    while time.monotonic() < deadline:
        if step and step.continued.is_set():
            return STEP_MERGED
        sample_start = time.monotonic()
        current = player.state(*selection, fresh=True)
        if target() != selection:
            return STALE_TARGET
        if platform == 'netease' and isinstance(step, NeteaseStep) and step.native_arrived(current):
            return 'ok'
        if not current['key']:
            changed_key = advancing_from = previous_position = playing_since = None
        elif current['key']:
            same_song = current['key'] == before['key']
            if action in ('next', 'previous'):
                if platform != 'qq':
                    # 网易云可能先撤掉时长或专辑，旧歌的 mid 因此暂时消失，key 也会变。
                    # 优先确认不同的歌曲编号。无法匹配队列时，等同一条完整信息稳定后再认。
                    if same_song or not current.get('duration'):
                        changed_key = None
                    elif current.get('mid') and before.get('mid') and current['mid'] != before['mid']:
                        return 'ok'
                    elif current['key'] != changed_key:
                        changed_key, changed_at = current['key'], time.monotonic()
                    elif time.monotonic() - changed_at >= 0.65:
                        return 'ok'
                elif same_song:
                    changed_key = advancing_from = None
                else:
                    now = time.monotonic()
                    if current['key'] != changed_key:
                        changed_key, changed_at = current['key'], now
                        advancing_from = None
                    # 只有匹配到不同的 QQ 曲目编号、持续播放且新曲进度在走时才能提前确认。
                    # 短暂空帧、旧曲复现或分批更新的标题均不能单独触发下一次切歌。
                    if (
                        current['playing']
                        and before.get('mid')
                        and current.get('mid')
                        and current['mid'] != before['mid']
                        and current['position'] <= now - sent_at + 1.5
                    ):
                        if advancing_from is None or current['position'] < advancing_from[1]:
                            advancing_from = now, current['position']
                        elif now - advancing_from[0] >= 0.075 and current['position'] > advancing_from[1] + 0.05:
                            return 'ok'
                    else:
                        advancing_from = None
                    if now - changed_at >= QQ_TRACK_SETTLE_SECONDS:
                        return 'ok'
            elif not same_song:
                return '歌曲已切换，已停止确认'
            elif action == 'pause' and not current['playing']:
                return 'ok'
            elif action == 'play':
                if not current['playing']:
                    playing_since = previous_position = None
                elif playing_since is None:
                    playing_since, previous_position = time.monotonic(), current['position']
                # 两个播放器恢复时均会先发布播放状态，进度时间戳有时超过一秒才更新。
                # 只认从暂停切换到持续播放的实测状态，避免下一条暂停一直等进度刷新。
                elif current['position'] > previous_position + 0.05 or time.monotonic() - playing_since >= 0.15:
                    return 'ok'
            elif action == 'seek':
                elapsed = time.monotonic() - (resumed_at or sent_at) if current['playing'] else 0
                at_position = seconds - 1.5 <= current['position'] <= seconds + elapsed + 1.5
                if platform == 'netease':
                    if not landed:
                        landed = netease_seek_landed(before, current, seconds)
                    at_position = landed and at_position
                    if not at_position or not current['playing']:
                        playing_since = previous_position = None
                    elif playing_since is None:
                        playing_since = time.monotonic()
                    elif resume and time.monotonic() - playing_since >= 0.15:
                        return 'ok'
                if at_position:
                    if not resume:
                        return 'ok'
                    if current['playing']:
                        if previous_position is not None and current['position'] > previous_position + 0.05:
                            return 'ok'
                        if (
                            platform != 'qq'
                            or previous_position is None
                            or current['position'] < previous_position
                        ):
                            previous_position = current['position']
                    elif platform != 'qq' and resumed_at is None and not before['playing']:
                        if 'play' not in current['controls']:
                            return '播放器当前没有开放播放'
                        # 用户选择了从歌词位置播放，只在跳转已确认且原先暂停时发送一次播放。
                        result = press(generation, 'play')
                        if result != 'ok':
                            return result
                        resumed_at = time.monotonic()
                        deadline = resumed_at + 5
        wait_media_sample(
            sample_start, sent_at, step, locating=platform == 'netease' and action == 'seek' and not landed
        )
    return '播放器未确认操作结果，请查看当前播放状态'


def select_qq_row(selection, revision, index, *, delta=None, key=None, step=None, superseded=None):
    if superseded and superseded.is_set():
        return ROW_SUPERSEDED
    platform, generation = selection
    if platform != 'qq' or target() != selection:
        return STALE_TARGET
    music = MUSIC['qq']
    # 连点只在 QQ 实际处于顺序播放时计算行号。模式写入不能插到检查和投递之间。
    with qq_setting_locks['mode'] if delta is not None else nullcontext():
        if delta is not None and press(generation, 'mode') != 'order':
            return '未确认 QQ 处于顺序播放，请重新切歌'
        before = player.state(*selection, fresh=True)
        queue = music.queue(generation)
        if queue.revision != revision:
            return '播放列表已更新，请重新选歌'
        current = queue_index(queue, before)
        if current < 0:
            return '请先在 QQ 中播放当前队列的一首歌'
        selectable = qq_selectable_rows(queue)
        if delta is not None:
            # 首击可能尚未体现在媒体会话，也可能已推进一行。只认这两种结果。
            origin = step.origin if step else before
            direction = 1 if delta > 0 else -1
            if (
                not origin
                or origin['key'] != key
                or not origin['mid']
                or queue_index(queue, origin) != index
                or not selectable[index]
                or not before['mid']
                or not selectable[current]
                or (current != index and (not step or current != index + direction))
            ):
                return 'QQ 当前曲目已变化或无法唯一识别，请重新切歌'
            if ('next' if delta > 0 else 'previous') not in origin['controls']:
                return 'QQ 当前没有开放此操作'
            index += delta
            if not 0 <= index < len(queue.tracks):
                return '已超出 QQ 播放列表范围'
        if not 0 <= index < len(queue.tracks) or not selectable[index]:
            return '此行没有唯一可点播的 QQ 歌曲编号'
        if target() != selection:
            return STALE_TARGET
        if superseded and superseded.is_set():
            return ROW_SUPERSEDED
        pending = qq_rows.unconfirmed
        switching = (
            superseded is not None
            and pending
            and pending[:2] == (selection, revision)
            and pending[2] != index
            and time.monotonic() < pending[3]
        )
        if not switching and before['playing'] and before['mid'] == queue.tracks[index].mid:
            return 'ok'
        sent = press(generation, 'queue-play ' + str(queue.qq_ids[index]))
    if sent != 'ok':
        return sent
    sent_at = time.monotonic()
    deadline = sent_at + 6
    if superseded is not None:
        qq_rows.unconfirmed = selection, revision, index, deadline + 6
    matched_since = first_position = None
    while time.monotonic() < deadline:
        sample_start = time.monotonic()
        state = player.state(*selection, fresh=True)
        current = music.queue(generation)
        if target() != selection:
            return STALE_TARGET
        if current.revision != revision:
            return 'QQ 播放列表已变化，已停止确认'
        if state['playing'] and state['mid'] == queue.tracks[index].mid and queue_index(current, state) == index:
            now = time.monotonic()
            if matched_since is None:
                matched_since = now
                first_position = state.get('position')
            elif now - matched_since >= QQ_TRACK_SETTLE_SECONDS:
                if superseded is not None:
                    qq_rows.unconfirmed = None
                return 'ok'
            # 链接已交给 QQ 就不能撤回。确认旧歌确实已经开始后再交接，
            # 避免两个异步加载同时完成，或把仍在显示的原曲误判为已切回。
            elif (
                superseded
                and superseded.is_set()
                and first_position is not None
                and now - matched_since >= 0.10
                and first_position + 0.05 < state['position'] <= now - sent_at + 1.5
            ):
                qq_rows.unconfirmed = None
                return ROW_SUPERSEDED
        else:
            matched_since = None
        wait_media_sample(sample_start, sent_at)
    return 'QQ 未确认播放所选行'
