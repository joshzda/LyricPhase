"""局域网页面、配对与遥控接口。播放指令和回执的处理见 playback。"""

import base64
import binascii
import errno
import functools
import hmac
import json
import math
import os
import re
import sys
import threading
import time
from contextlib import nullcontext
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import netease_settings as netease
import playback
from music import MUSIC, lyrics, qq_selectable_rows, queue_index, track_key
from playback import (
    MEDIA_ERRORS,
    QUEUE_ERRORS,
    ROW_SUPERSEDED,
    STALE_TARGET,
    STEP_MERGED,
    NeteaseReleaseError,
    control_lock,
    netease_choices,
    netease_setting_locks,
    qq_setting_locks,
    select_netease_row,
    select_qq_row,
)

SKIP_HEADER = 'X-LyricPhase-Skip'
QQ_MODES = ('order', 'single', 'shuffle')
WEB = Path(__file__).resolve().parent.parent / 'Web'
DEVICE = os.environ['GRAIN_DEVICE']
PIN = os.environ.pop('GRAIN_PIN')
TOKEN = os.environ.pop('GRAIN_TOKEN')
pair_lock = threading.Lock()
failures = {}


def allows_queue_selection(platform):
    return platform in ('qq', 'netease')


def cover(platform, key, album_mid, mid):
    if platform == 'netease':
        try:
            return MUSIC[platform].album_cover(mid)
        except QUEUE_ERRORS + (LookupError,):
            # 媒体会话里的小图只在离线或无法确定专辑时使用，不能覆盖高清缓存。
            return media_cover(platform, key, album_mid, mid)
    return media_cover(platform, key, album_mid, mid)


@functools.lru_cache(maxsize=3)
def media_cover(platform, key, album_mid, mid):
    music = MUSIC[platform]
    record = music.media(artwork=True)
    data = b''
    if track_key(platform, record, music.match(record)[0]) == key:
        try:
            data = base64.b64decode(record.get('artworkData') or '')
        except binascii.Error:
            pass
    if not data and platform == 'qq':
        try:
            data = music.fallback_cover(album_mid, mid)
        except QUEUE_ERRORS as error:
            raise LookupError from error
    if data.startswith(b'\xff\xd8'):
        return 'image/jpeg', data
    if data.startswith(b'\x89PNG'):
        return 'image/png', data
    raise LookupError


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, *args):
        pass

    def send_data(self, status, data, kind='application/json', cookie=None, cache='no-store', headers=None):
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', cache)
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        if cookie:
            self.send_header('Set-Cookie', cookie)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        try:
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            # 网页切歌或唤醒时会主动撤销旧轮询，不能再向同一连接写错误回执。
            self.close_connection = True

    def reply(self, status, obj):
        self.send_data(status, json.dumps(obj, ensure_ascii=False).encode())

    def send_awake_video(self):
        data = (WEB / 'awake.mp4').read_bytes()
        size = len(data)
        start, end = 0, size - 1
        headers = {'Accept-Ranges': 'bytes'}
        requested = self.headers.get('Range')
        if requested:
            # Safari 探测 MP4 头部并按字节范围读取、跳转。
            match = re.fullmatch(r'bytes=([0-9]{0,19})-([0-9]{0,19})', requested)
            if match and match[1]:
                start = int(match[1])
                if match[2]:
                    end = min(end, int(match[2]))
            elif match and match[2]:
                start = max(0, size - int(match[2]))
            else:
                start = size
            if start > end:
                headers['Content-Range'] = f'bytes */{size}'
                return self.send_data(416, b'', 'video/mp4', headers=headers)
            headers['Content-Range'] = f'bytes {start}-{end}/{size}'
        self.send_data(206 if requested else 200, data[start : end + 1], 'video/mp4', headers=headers)

    def authorized(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get('Cookie', ''))
            item = cookie.get('grain')
            return item and hmac.compare_digest(item.value.encode(), TOKEN.encode())
        except ValueError:
            return False

    def do_GET(self):
        url = urlsplit(self.path)
        path = url.path
        if path == '/awake.mp4':
            return self.send_awake_video()
        assets = {
            '/': ('index.html', 'text/html; charset=utf-8'),
            '/player.js': ('player.js', 'application/javascript'),
            '/style.css': ('style.css', 'text/css'),
            '/grain.png': ('grain.png', 'image/png'),
            '/icon.png': ('icon.png', 'image/png'),
        }
        if path in assets:
            name, kind = assets[path]
            return self.send_data(200, (WEB / name).read_bytes(), kind)
        if not self.authorized():
            return self.reply(401, {'device': DEVICE})
        try:
            selection = playback.target()
            platform, generation = selection
            if platform in MUSIC and path in ('/api/volume', '/api/mode'):
                if not self.target_matches(selection):
                    return
                setting = self.netease_setting if platform == 'netease' else self.qq_setting
                return setting(selection, path.rsplit('/', 1)[1])
            if path == '/api/queue':
                if not self.target_matches(selection):
                    return
                return self.queue(selection, parse_qs(url.query).get('revision', [''])[0])
            if path != '/api/state' and not path.startswith(('/art/', '/lyrics/')):
                return self.reply(404, {})
            state = playback.player.state(*selection)
            if path == '/api/state':
                if platform == 'netease':
                    state['nativeSettings'] = playback.press(generation, 'netease-settings') == 'ok'
                # 顺序连点需要点按当时的版本与行号，不要求先在 iPad 打开列表。
                if allows_queue_selection(platform):
                    try:
                        queue = MUSIC[platform].queue(generation)
                        state['queue'] = {'revision': queue.revision, 'current': queue_index(queue, state)}
                        if platform == 'netease' and state.get('nativeSettings'):
                            state['queue']['size'] = len(queue.tracks)
                            state['queue']['merge'] = bool(
                                state.get('mid')
                                and state['queue']['current'] >= 0
                                and queue.netease_random is not None
                            )
                            progress = playback.netease_rows.progress
                            if progress and progress[:2] == (selection, queue.revision):
                                state['queue']['locating'] = dict(
                                    index=progress[2], done=progress[3], total=progress[4]
                                )
                    except QUEUE_ERRORS:
                        pass
                return self.reply(200, dict(state, device=DEVICE))
            if state['key'] and path == '/art/' + state['key']:
                kind, data = cover(platform, state['key'], state['albumMid'], state['mid'])
                if playback.target() != selection or playback.player.state(*selection)['key'] != state['key']:
                    return self.reply(404, {})
                # 网易云可能临时回退到 100 像素的媒体图，不能让浏览器把它保存一天。
                cache = 'no-store' if platform == 'netease' else 'private, max-age=86400'
                return self.send_data(200, data, kind, cache=cache)
            if state['mid'] and path == '/lyrics/' + platform + '/' + state['mid']:
                rows = lyrics(platform, state['mid'])
                if playback.target() != selection or playback.player.state(*selection)['key'] != state['key']:
                    return self.reply(404, {})
                return self.reply(200, rows)
            return self.reply(404, {})
        except LookupError:
            return self.reply(404, {})
        except MEDIA_ERRORS:
            return self.reply(503, {'error': 'Mac 暂时无法读取播放信息'})

    def target_matches(self, selection):
        platform, generation = selection
        if self.headers.get('X-LyricPhase-Target') != generation:
            self.reply(409, {'error': STALE_TARGET})
            return False
        if platform not in MUSIC:
            self.reply(409, {'error': '请先在 Mac 打开选中的播放器'})
            return False
        return True

    def queue(self, selection, revision):
        platform, generation = selection
        try:
            queue = MUSIC[platform].queue(generation)
            state = playback.player.state(*selection)
        except FileNotFoundError:
            return self.reply(200, {'revision': '', 'current': -1, 'tracks': []})
        except QUEUE_ERRORS + MEDIA_ERRORS:
            return self.reply(503, {'error': '暂时无法读取播放列表'})
        result = {'revision': queue.revision, 'current': queue_index(queue, state)}
        if platform == 'netease':
            visible = netease_choices(selection, queue, state, result['current'])
            if playback.target() != selection:
                return self.reply(409, {'error': STALE_TARGET})
            # 不能把旧曲序上的可用行交给新列表。
            try:
                if MUSIC[platform].queue(generation).revision != queue.revision:
                    return self.reply(409, {'error': '网易云播放列表已更新，正在重新读取'})
            except QUEUE_ERRORS:
                return self.reply(503, {'error': '暂时无法确认网易云播放列表'})
            result['canSelect'] = bool(visible)
            result['selectableRows'] = sorted(visible)
        if queue.revision != revision:
            result['tracks'] = [
                dict(title=song.title, artist=song.artist, duration=song.duration) if song and song.title else None
                for song in queue.tracks
            ]
        if platform == 'qq':
            result['canSelect'] = result['current'] >= 0
            if 'tracks' in result:
                for row, selectable in zip(result['tracks'], qq_selectable_rows(queue)):
                    if row:
                        row['selectable'] = selectable
        return self.reply(200, result)

    def netease_setting(self, selection, name, writing=False):
        platform, generation = selection
        if platform != 'netease' or name not in netease_setting_locks:
            return self.reply(404, {})
        desired = None
        if writing and name == 'mode':
            length = self.headers.get('Content-Length', '')
            if not re.fullmatch('[5-7]', length):
                return self.reply(400, {'error': '播放模式无效'})
            raw = self.rfile.read(int(length))
            if len(raw) != int(length) or not raw.isascii() or raw.decode() not in netease.NEXT_MODE:
                return self.reply(400, {'error': '播放模式无效'})
            desired = raw.decode()
        elif writing:
            length = self.headers.get('Content-Length', '')
            if not re.fullmatch('[1-3]', length):
                return self.reply(400, {'error': '音量无效'})
            data = self.rfile.read(int(length))
            if len(data) != int(length) or not re.fullmatch(rb'100|[1-9]?[0-9]', data):
                return self.reply(400, {'error': '音量无效'})
            desired = int(data)
        # 定位期间允许读取实际模式，避免慢速选歌导致网页轮询超时。
        with netease_setting_locks[name] if writing or name == 'volume' else nullcontext():
            if playback.target() != selection:
                return self.reply(409, {'error': STALE_TARGET})
            status = playback.press(generation, 'netease-settings')
            if status != 'ok':
                return self.reply(409, {'error': status})
            if name == 'mode':
                info = netease.read('modeInfo')
                if not info:
                    return self.reply(409, {'error': '暂时无法确认网易云当前模式'})
                mode, can_advance = info
                if writing and desired != mode:
                    if not can_advance or netease.NEXT_MODE.get(mode) != desired:
                        return self.reply(409, {'error': '当前播放模式已变化或不支持切换'})
                    # 原生按钮只前进一档，以实际起点约束动作，绝不补按或改用全屏菜单。
                    if playback.target() != selection:
                        return self.reply(409, {'error': STALE_TARGET})
                    if desired == 'shuffle':
                        playback.player.before_shuffle(generation)
                    status = playback.press(generation, 'netease-advance-' + mode)
                    if status != 'ok':
                        return self.reply(409, {'error': status})
                    deadline = time.monotonic() + 2.5
                    while time.monotonic() < deadline:
                        time.sleep(0.045)
                        if playback.target() != selection:
                            return self.reply(409, {'error': STALE_TARGET})
                        info = netease.read('modeInfo')
                        if info and info[0] != mode:
                            mode, can_advance = info
                            break
                    if mode != desired:
                        return self.reply(409, {'error': '网易云未确认目标播放模式'})
                if playback.target() != selection:
                    return self.reply(409, {'error': STALE_TARGET})
                return self.reply(200, {'mode': mode, 'canAdvance': can_advance})
            info = netease.read('volumeInfo')
            if info is None:
                return self.reply(409, {'error': '暂时无法确认网易云当前设置'})
            current, restore = info
            if writing and desired != current:
                try:
                    commands = netease.volume_plan(current, desired, restore)
                except ValueError:
                    return self.reply(409, {'error': '网易云音量起点已改变，请重新调整'})
                # 网易云约半秒合并保存一次设置。每档只投递一次，最后核对落点。
                # 在菜单响应间隔内释放 IPC，允许播放、暂停、切换目标等指令插入。
                deadline = time.monotonic() + 3.5
                # 需要组合菜单与滚动时，在改变音量前先核实音量条未被覆盖。
                if not commands[0].startswith('fine-') and any(c.startswith('fine-') for c in commands):
                    status = playback.press(generation, 'netease-check-rail')
                    if status != 'ok':
                        return self.reply(409, {'error': status})
                for i, command in enumerate(commands):
                    if i:
                        time.sleep(0.085 if commands[i - 1].startswith('fine-') else 0.065)
                    if playback.target() != selection:
                        return self.reply(409, {'error': STALE_TARGET})
                    if time.monotonic() >= deadline:
                        return self.reply(409, {'error': '网易云音量调整超时'})
                    status = playback.press(generation, 'netease-' + command)
                    if status != 'ok':
                        return self.reply(409, {'error': status})
                delay = 0.018
                while time.monotonic() < deadline:
                    time.sleep(delay)
                    if playback.target() != selection:
                        return self.reply(409, {'error': STALE_TARGET})
                    info = netease.read('volumeInfo')
                    if info is not None:
                        current, restore = info
                        if current == desired:
                            break
                    delay = min(0.07, delay * 1.35)
                if current != desired:
                    return self.reply(409, {'error': '网易云未确认目标音量，请重新调整'})
            if playback.target() != selection:
                return self.reply(409, {'error': STALE_TARGET})
            response = {name: current}
            if current == 0 and restore is not None:
                response['restoreVolume'] = restore
            return self.reply(200, response)

    def qq_setting(self, selection, name, writing=False):
        platform, generation = selection
        if platform != 'qq' or name not in ('volume', 'mode'):
            return self.reply(404, {})
        command = name
        desired = None
        if writing:
            length = self.headers.get('Content-Length', '')
            if not re.fullmatch('[1-7]', length):
                return self.reply(400, {'error': '设置值无效'})
            data = self.rfile.read(int(length))
            if name == 'volume':
                if not re.fullmatch(rb'100|[1-9]?[0-9]', data):
                    return self.reply(400, {'error': '音量无效'})
            elif data not in tuple(mode.encode('ascii') for mode in QQ_MODES):
                return self.reply(400, {'error': '播放模式无效'})
            desired = data.decode('ascii')
            command += ' ' + desired
        with qq_setting_locks[name]:
            if playback.target() != selection:
                return self.reply(409, {'error': STALE_TARGET})
            result = playback.press(generation, command)
            if writing and name == 'mode' and result == 'pending':
                deadline = time.monotonic() + 3
                delay = 0.025
                while time.monotonic() < deadline:
                    time.sleep(delay)
                    if playback.target() != selection:
                        return self.reply(409, {'error': STALE_TARGET})
                    result = playback.press(generation, 'mode')
                    if result in (desired, STALE_TARGET):
                        break
                    delay = min(0.1, delay * 1.5)
            if playback.target() != selection:
                return self.reply(409, {'error': STALE_TARGET})
        if name == 'volume' and re.fullmatch('100|[1-9]?[0-9]', result):
            if writing and result != desired:
                return self.reply(409, {'error': 'QQ 未确认目标音量'})
            return self.reply(200, {'volume': int(result)})
        if name == 'mode' and result in QQ_MODES:
            if writing and result != desired:
                return self.reply(409, {'error': 'QQ 未确认播放模式'})
            return self.reply(200, {'mode': result})
        return self.reply(409, {'error': result})

    def netease_row(self, selection, payload, relative):
        revision, index = payload['revision'], payload['index']
        try:
            queue = MUSIC['netease'].queue(selection[1])
            if (
                queue.revision != revision
                or index >= len(queue.tracks)
                or not queue.tracks[index]
                or queue.netease_random is None
                or not queue.tracks[index].mid
                or sum(t is not None and t.mid == queue.tracks[index].mid for t in queue.tracks) != 1
            ):
                return self.reply(409, {'error': '网易云队列已变化，请重新选歌'})
            if relative:
                identifier = self.headers.get(SKIP_HEADER)
                step = playback.netease_rows.step
                if (
                    not identifier
                    or not step
                    or not step.matches(selection, identifier, payload['delta'])
                    or not step.prepare(queue, index, payload['key'], payload['delta'], netease.read('mode'))
                ):
                    return self.reply(409, {'error': '本次连续切歌已失效'})
            superseded = playback.netease_rows.register(
                selection,
                None if relative else payload.get('client'),
                None if relative else payload.get('sequence'),
            )
            if superseded is None:
                return self.reply(202, {'superseded': True})
            with control_lock, netease_setting_locks['mode']:
                options = None
                if relative:
                    if playback.netease_rows.step is not step or not step.matches(
                        selection, identifier, payload['delta']
                    ):
                        return self.reply(409, {'error': '本次连续切歌已失效'})
                    options = (step, payload['delta'], payload['key'])
                playback.netease_rows.step = None
                result = select_netease_row(selection, revision, index, superseded, options)
            if result == ROW_SUPERSEDED or superseded.is_set():
                return self.reply(202, {'superseded': True})
            return self.reply(200 if result == 'ok' else 409, {'error': '' if result == 'ok' else result})
        except NeteaseReleaseError as error:
            return self.reply(503, {'error': str(error)})
        except QUEUE_ERRORS + MEDIA_ERRORS:
            return self.reply(503, {'error': '暂时无法确认网易云播放列表'})

    def play_queue_row(self, selection, *, relative=False):
        length = self.headers.get('Content-Length', '')
        if not re.fullmatch(r'[0-9]{1,3}', length) or not 1 <= int(length) <= 192:
            return self.reply(400, {'error': '曲目位置无效'})
        try:
            payload = json.loads(self.rfile.read(int(length)))
            revision, index = payload['revision'], payload['index']
            if (
                type(index) is not int
                or index < 0
                or not isinstance(revision, str)
                or not re.fullmatch('[0-9a-f]{32}', revision)
            ):
                raise ValueError
            options = {}
            if relative:
                delta, key = payload['delta'], payload['key']
                if (
                    type(delta) is not int
                    or not 2 <= abs(delta) <= 999999
                    or not isinstance(key, str)
                    or not re.fullmatch('[0-9a-f]{32}', key)
                ):
                    raise ValueError
                options = dict(delta=delta, key=key)
            elif 'delta' in payload:
                raise ValueError
            elif 'client' in payload or 'sequence' in payload:
                client, sequence = payload['client'], payload['sequence']
                if (
                    not isinstance(client, str)
                    or not re.fullmatch('[a-z0-9]{1,16}-[a-z0-9]{1,24}', client)
                    or type(sequence) is not int
                    or not 1 <= sequence <= 2**53 - 1
                ):
                    raise ValueError
        except (ValueError, KeyError, TypeError):
            return self.reply(400, {'error': '曲目位置无效'})
        if selection[0] == 'netease':
            if not relative and 'client' not in payload:
                return self.reply(400, {'error': '缺少本次点歌标识，请刷新页面'})
            if relative and not self.headers.get(SKIP_HEADER):
                # 无首击标识的旧客户端不能在网易云发起相对点播。
                return self.reply(404, {})
            return self.netease_row(selection, payload, relative)
        identifier = self.headers.get(SKIP_HEADER) if relative else None
        if not relative:
            # 先拒绝失效版本和无效行，避免旧列表上的点击挤掉有效请求。
            try:
                queue = MUSIC['qq'].queue(selection[1])
                if (
                    queue.revision != revision
                    or not 0 <= index < len(queue.tracks)
                    or not qq_selectable_rows(queue)[index]
                ):
                    return self.reply(409, {'error': '列表已变化或该行不可点播，请重新选歌'})
            except QUEUE_ERRORS:
                return self.reply(503, {'error': '暂时无法读取 QQ 播放列表'})
            superseded = playback.qq_rows.register(selection, payload.get('client'), payload.get('sequence'))
            if superseded is None:
                return self.reply(202, {'superseded': True})
            options['superseded'] = superseded
        if identifier:
            step = playback.qq_rows.step
            if not step or not step.matches(selection, identifier, delta):
                return self.reply(409, {'error': '本次连续切歌已失效'})
            step.continued.set()
            options['step'] = step
        with control_lock:
            if not relative and superseded.is_set():
                return self.reply(202, {'superseded': True})
            if identifier and (
                playback.qq_rows.step is not step or not step.matches(selection, identifier, delta)
            ):
                return self.reply(409, {'error': '本次连续切歌已失效'})
            playback.qq_rows.step = None
            try:
                result = select_qq_row(selection, revision, index, **options)
            except QUEUE_ERRORS + MEDIA_ERRORS:
                if relative or not superseded.is_set():
                    return self.reply(503, {'error': '暂时无法读取 QQ 播放列表或播放状态'})
                result = ROW_SUPERSEDED
        if not relative and (result == ROW_SUPERSEDED or superseded.is_set()):
            return self.reply(202, {'superseded': True})
        return self.reply(200 if result == 'ok' else 409, {'error': '' if result == 'ok' else result})

    def seek(self, selection):
        _, generation = selection
        length = self.headers.get('Content-Length', '')
        if not re.fullmatch(r'[0-9]{1,3}', length) or not 1 <= int(length) <= 256:
            return self.reply(400, {})
        try:
            payload = json.loads(self.rfile.read(int(length)))
            key, seconds = payload['key'], payload['position']
            play = payload.get('play', False)
            if (
                not isinstance(key, str)
                or not re.fullmatch(r'[0-9a-f]{32}', key)
                or type(seconds) not in (int, float)
                or not math.isfinite(seconds)
                or seconds < 0
                or type(play) is not bool
            ):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            return self.reply(400, {'error': '进度无效'})
        return self.control(selection, 'seek', key=key, seconds=seconds, resume=play)

    def control(self, selection, action, **options):
        identifier = self.headers.get(SKIP_HEADER)
        if identifier and (
            not allows_queue_selection(selection[0])
            or action not in ('previous', 'next')
            or not re.fullmatch('[a-z0-9]{1,16}-[a-z0-9]{1,24}', identifier)
        ):
            return self.reply(400, {'error': '连续切歌标识无效'})
        try:
            result = playback.send_control(selection, action, identifier, **options)
        except MEDIA_ERRORS:
            return self.reply(503, {'error': '暂时无法读取播放器的实际状态'})
        if result == STEP_MERGED:
            return self.reply(202, {'merged': True})
        return self.reply(200 if result == 'ok' else 409, {'error': '' if result == 'ok' else result})

    def do_POST(self):
        if self.headers.get('X-Grain-Request') != '1':
            return self.reply(403, {})
        if self.path == '/api/pair':
            length = self.headers.get('Content-Length', '')
            if not length.isdigit() or int(length) != 6:
                return self.reply(400, {})
            pin = self.rfile.read(6)
            with pair_lock:
                ip = self.client_address[0]
                now = time.monotonic()
                recent = [t for t in failures.get(ip, []) if now - t < 60]
                if len(recent) >= 8:
                    return self.reply(429, {'error': '请在一分钟后再试'})
                if not hmac.compare_digest(pin, PIN.encode()):
                    failures[ip] = recent + [now]
                    return self.reply(403, {'error': '配对码有误'})
                failures.pop(ip, None)
            return self.send_data(
                200, b'{}', cookie='grain=' + TOKEN + '; Path=/; Max-Age=31536000; HttpOnly; SameSite=Strict'
            )
        if not self.authorized():
            return self.reply(401, {})
        try:
            selection = playback.target()
        except MEDIA_ERRORS:
            return self.reply(503, {'error': 'Mac 暂时无法确定播放器'})
        if not self.target_matches(selection):
            return
        if self.path in ('/api/control/volume', '/api/control/mode'):
            setting = self.netease_setting if selection[0] == 'netease' else self.qq_setting
            try:
                return setting(selection, self.path.rsplit('/', 1)[1], writing=True)
            except MEDIA_ERRORS:
                return self.reply(503, {'error': 'Mac 暂时无法确认播放器设置'})
        if self.path in ('/api/control/queue', '/api/control/skip'):
            if not allows_queue_selection(selection[0]):
                return self.reply(404, {})
            return self.play_queue_row(selection, relative=self.path == '/api/control/skip')
        if self.path == '/api/control/seek':
            return self.seek(selection)
        action = self.path.split('/')[-1]
        if self.path != '/api/control/' + action or action not in ('play', 'pause', 'next', 'previous'):
            return self.reply(404, {})
        return self.control(selection, action)


if __name__ == '__main__':
    from music import TOOL

    if not TOOL or not os.access(TOOL, os.X_OK):
        print('error 无法加载播放信息组件，请重新安装 LyricPhase', flush=True)
        sys.exit(1)
    raw_port = os.environ.get('GRAIN_PORT', '8765')
    if not re.fullmatch(r'[0-9]{1,5}', raw_port) or not 1 <= int(raw_port) <= 65535:
        print('error 端口必须是 1 到 65535 之间的整数', flush=True)
        sys.exit(1)
    port = int(raw_port)
    try:
        host = '127.0.0.1' if os.environ.get('GRAIN_LOOPBACK_ONLY') == '1' else ''
        service = ThreadingHTTPServer((host, port), Handler)
    except OSError as error:
        if error.errno == errno.EADDRINUSE:
            reason = f'端口 {port} 已被占用'
        elif error.errno == errno.EACCES:
            reason = f'没有权限使用端口 {port}'
        else:
            reason = f'无法监听端口 {port}（{error.strerror}）'
        print('error ' + reason, flush=True)
        sys.exit(1)

    def watch_assistant():
        # 助手异常退出时，管道也会关闭。回收监听端口，避免留下孤立的服务。
        try:
            playback.mac_replies.receive(sys.stdin)
        finally:
            service.shutdown()

    with service:
        threading.Thread(target=watch_assistant, daemon=True).start()
        print('ready', flush=True)
        service.serve_forever(poll_interval=0.1)
