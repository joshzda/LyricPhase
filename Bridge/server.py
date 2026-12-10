import base64
import binascii
import errno
import functools
import hmac
import json
import math
import os
import plistlib
import secrets
import select
import re
import subprocess
import sys
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from music import MUSIC, Player, lyrics, queue_index, track_key

WEB = Path(__file__).resolve().parent.parent / 'Web'
DEVICE = os.environ['GRAIN_DEVICE']
PIN = os.environ.pop('GRAIN_PIN')
TOKEN = os.environ.pop('GRAIN_TOKEN')
player = Player()
control_lock = threading.Lock()
ipc_lock = threading.Lock()
ipc_buffer = bytearray()
pair_lock = threading.Lock()
failures = {}


def ask_mac(action):
    with ipc_lock:
        request_id = secrets.token_hex(8)
        print('command', request_id, action, flush=True)
        deadline = time.monotonic() + 7
        while time.monotonic() < deadline:
            if b'\n' in ipc_buffer:
                end = ipc_buffer.index(b'\n')
                line = bytes(ipc_buffer[:end]).decode()
                del ipc_buffer[:end + 1]
                parts = line.split(' ', 1)
                if len(parts) == 2 and parts[0] == request_id:
                    return parts[1]
                continue
            ready, _, _ = select.select([sys.stdin], [], [], max(0, deadline - time.monotonic()))
            if not ready or not (chunk := os.read(sys.stdin.fileno(), 4096)):
                break
            ipc_buffer.extend(chunk)
    return 'Mac 控制超时'


def target():
    generation, _, platform = ask_mac('target').partition(' ')
    if not re.fullmatch(r'[0-9a-f-]{36}', generation) or platform not in ('waiting', *MUSIC):
        raise RuntimeError('Mac 暂时无法确定播放器')
    return platform, generation


def press(generation, action):
    return ask_mac(f'{generation} {action}')


def netease_bar(generation):
    try:
        record = json.loads(press(generation, 'bar-state'))
    except ValueError:
        return {}
    if not isinstance(record, dict):
        return {}
    mid, _ = MUSIC['netease'].match(record)
    if mid:
        try:
            record['album'] = next((song.album for song in MUSIC['netease'].queue().songs if song.mid == mid), '')
        except QUEUE_ERRORS:
            pass
    return record


QUEUE_ERRORS = (OSError, ValueError, IndexError, KeyError, TypeError, AttributeError, plistlib.InvalidFileException)
MEDIA_ERRORS = (OSError, RuntimeError, ValueError, subprocess.SubprocessError)
MODES = ('order', 'repeat', 'single', 'shuffle', 'heart')
STALE_TARGET = 'Mac 上的播放器已切换，请重试'


@functools.lru_cache(maxsize=3)
def cover(platform, key, album_mid, mid):
    music = MUSIC[platform]
    record = music.media(artwork=True)
    data = b''
    if track_key(platform, record, music.match(record)[0]) == key:
        try:
            data = base64.b64decode(record.get('artworkData') or '')
        except binascii.Error:
            pass
    if not data:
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

    def send_data(self, status, data, kind='application/json', cookie=None, cache='no-store'):
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', cache)
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        if cookie:
            self.send_header('Set-Cookie', cookie)
        self.end_headers()
        self.wfile.write(data)

    def reply(self, status, obj):
        self.send_data(status, json.dumps(obj,ensure_ascii=False).encode())

    def send_awake_video(self):
        data = (WEB / 'awake.mp4').read_bytes()
        size = len(data)
        start, end = 0, size - 1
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
                self.send_response(416)
                self.send_header('Content-Range', 'bytes */%d' % size)
                self.end_headers()
                return
        self.send_response(206 if requested else 200)
        self.send_header('Content-Type', 'video/mp4')
        self.send_header('Accept-Ranges', 'bytes')
        self.send_header('Content-Length', str(end - start + 1))
        if requested:
            self.send_header('Content-Range', 'bytes %d-%d/%d' % (start, end, size))
        self.end_headers()
        self.wfile.write(data[start:end + 1])

    def authorized(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get('Cookie',''))
            item = cookie.get('grain')
            return item and hmac.compare_digest(item.value.encode(), TOKEN.encode())
        except ValueError:
            return False

    def do_GET(self):
        url = urlsplit(self.path)
        path = url.path
        if path == '/awake.mp4':
            return self.send_awake_video()
        assets = {'/':('index.html','text/html; charset=utf-8'), '/player.js':('player.js','application/javascript'),
                  '/style.css':('style.css','text/css'), '/grain.png':('grain.png','image/png'), '/icon.png':('icon.png','image/png')}
        if path in assets:
            name, kind = assets[path]
            return self.send_data(200, (WEB/name).read_bytes(), kind)
        if not self.authorized():
            return self.reply(401, {'device':DEVICE})
        try:
            selection = target()
            platform, generation = selection
            if path in ('/api/volume', '/api/mode', '/api/queue'):
                if not self.target_matches(selection):
                    return
                if path == '/api/volume':
                    return self.volume(generation)
                if path == '/api/mode':
                    return self.playback_mode(generation)
                return self.queue(selection, parse_qs(url.query).get('revision', [''])[0])
            state = player.state(*selection, fallback=netease_bar)
            if path == '/api/state':
                if platform in MUSIC and parse_qs(url.query).get('queue') == ['1']:
                    try:
                        queue = MUSIC[platform].queue(generation)
                        state['queue'] = {'revision':queue.revision, 'current':queue_index(queue, state)}
                    except QUEUE_ERRORS:
                        pass
                return self.reply(200, dict(state, device=DEVICE))
            if state['key'] and path == '/art/' + state['key']:
                kind, data = cover(platform, state['key'], state['albumMid'], state['mid'])
                return self.send_data(200, data, kind, cache='private, max-age=86400')
            if state['mid'] and path == '/lyrics/' + platform + '/' + state['mid']:
                return self.reply(200, lyrics(platform, state['mid']))
            return self.reply(404, {})
        except LookupError:
            return self.reply(404, {})
        except MEDIA_ERRORS:
            return self.reply(503, {'error':'Mac 暂时无法读取播放信息'})

    def target_matches(self, selection):
        platform, generation = selection
        if self.headers.get('X-LyricPhase-Target') != generation:
            self.reply(409, {'error':STALE_TARGET})
            return False
        if platform not in MUSIC:
            self.reply(409, {'error':'请先在 Mac 打开选中的播放器'})
            return False
        return True

    def queue(self, selection, revision):
        platform, generation = selection
        try:
            queue = MUSIC[platform].queue(generation)
            state = player.state(*selection, fallback=netease_bar)
        except FileNotFoundError:
            return self.reply(200, {'revision':'', 'current':-1, 'tracks':[]})
        except QUEUE_ERRORS + MEDIA_ERRORS:
            return self.reply(503, {'error':'暂时无法读取播放列表'})
        result = {'revision':queue.revision, 'current':queue_index(queue, state)}
        if queue.revision != revision:
            result['tracks'] = [dict(title=song.title, artist=song.artist, duration=song.duration)
                                if song and song.title else None for song in queue.tracks]
        return self.reply(200, result)

    def play_queue(self, selection):
        platform, generation = selection
        music = MUSIC[platform]
        length = self.headers.get('Content-Length', '')
        if not re.fullmatch(r'[0-9]{1,3}', length) or not 1 <= int(length) <= 128:
            return self.reply(400, {'error':'曲目位置无效'})
        try:
            payload = json.loads(self.rfile.read(int(length)))
            revision, index = payload['revision'], payload['index']
            if (not isinstance(revision, str) or not re.fullmatch(r'[0-9a-f]{32}', revision)
                    or type(index) is not int or index < 0):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            return self.reply(400, {'error':'曲目位置无效'})
        with control_lock:
            try:
                queue = music.queue(generation)
            except QUEUE_ERRORS:
                return self.reply(503, {'error':'暂时无法读取播放列表'})
            if revision != queue.revision:
                return self.reply(409, {'error':'播放列表已更新，请重新选歌'})
            if index >= len(queue.tracks) or not queue.tracks[index] or not queue.tracks[index].title:
                return self.reply(400, {'error':'曲目位置无效'})
            if platform == 'netease':
                try:
                    state = player.state(*selection, fresh=True, fallback=netease_bar)
                    if state['playing'] and queue_index(queue, state) == index:
                        if target() != selection:
                            return self.reply(409, {'error':STALE_TARGET})
                        return self.reply(200, {'error':''})
                except MEDIA_ERRORS:
                    return self.reply(503, {'error':'暂时无法读取网易云音乐播放状态'})
            try:
                command = music.queue_command(queue, index)
            except ValueError as error:
                return self.reply(409, {'error':str(error)})
            result = press(generation, command)
            if result == 'ok':
                deadline = time.monotonic() + 5
                result = music.label + '未确认播放这首歌'
                while time.monotonic() < deadline:
                    try:
                        if target() != selection:
                            result = STALE_TARGET
                            break
                        current = music.queue(generation)
                        state = player.state(*selection, fresh=True, fallback=netease_bar)
                    except QUEUE_ERRORS + MEDIA_ERRORS:
                        break
                    if current.revision != revision:
                        result = '播放列表已更新，请重新选歌'
                        break
                    if state['playing'] and queue_index(current, state) == index:
                        result = 'ok'
                        break
                    time.sleep(0.10)
        return self.reply(200 if result == 'ok' else 409, {'error':'' if result == 'ok' else result})

    def playback_mode(self, generation, advance=False):
        with control_lock:
            result = press(generation, 'mode-next' if advance else 'mode')
            if advance and result in MODES:
                # 切换会重建 QQ 音乐菜单，旧菜单项仍保留之前的勾选状态。
                deadline = time.monotonic() + 1.5
                while (observed := press(generation, 'mode')) != result:
                    if observed == STALE_TARGET:
                        return self.reply(409, {'error':observed})
                    if time.monotonic() >= deadline:
                        return self.reply(409, {'error':'播放器未确认播放模式'})
                    time.sleep(0.06)
        if result in MODES:
            return self.reply(200, {'mode':result})
        return self.reply(409, {'error':result})

    def volume(self, generation, setting=False):
        command = 'volume'
        if setting:
            length = self.headers.get('Content-Length', '')
            if length not in ('1', '2', '3'):
                return self.reply(400, {'error':'音量无效'})
            value = self.rfile.read(int(length))
            if not re.fullmatch(rb'(?:100|[1-9]?[0-9])', value):
                return self.reply(400, {'error':'音量无效'})
            command += ' ' + value.decode('ascii')
        with control_lock:
            result = press(generation, command)
        if result.isdigit() and 0 <= int(result) <= 100:
            return self.reply(200, {'volume':int(result)})
        return self.reply(409, {'error':result})

    def seek(self, selection):
        _, generation = selection
        length = self.headers.get('Content-Length', '')
        if not re.fullmatch(r'[0-9]{1,3}', length) or not 1 <= int(length) <= 256:
            return self.reply(400, {})
        try:
            payload = json.loads(self.rfile.read(int(length)))
            key, seconds = payload['key'], payload['position']
            play = payload.get('play', False)
            if (not isinstance(key, str) or not re.fullmatch(r'[0-9a-f]{32}', key)
                    or type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds < 0
                    or type(play) is not bool):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            return self.reply(400, {'error':'进度无效'})
        with control_lock:
            try:
                state = player.state(*selection, fresh=True, fallback=netease_bar)
            except MEDIA_ERRORS:
                return self.reply(503, {'error':'暂时无法读取播放状态'})
            if state['key'] != key:
                return self.reply(409, {'error':'歌曲已切换，请重新拖动'})
            if not state['canSeek'] or seconds > state['duration']:
                return self.reply(409, {'error':'当前歌曲无法跳到该位置'})
            if selection[0] == 'netease':
                result = self.seek_netease(selection, state, seconds, play)
            else:
                result = press(generation, 'seek ' + str(seconds))
                if result == 'ok':
                    if play and not state['playing']:
                        result = press(generation, 'play')
                    player.did_seek(key, seconds)
        return self.reply(200 if result == 'ok' else 409, {'error':'' if result == 'ok' else result})

    def seek_netease(self, selection, initial, seconds, play):
        _, generation = selection
        key = initial['key']
        command = 'seek ' + str(seconds)
        start = play and not initial['playing']
        result = press(generation, command)
        if start and result != STALE_TARGET:
            result = press(generation, 'play')
        if result != 'ok':
            return result

        def observed(timeout, require_position):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                current = player.state(*selection, fresh=True, fallback=netease_bar)
                if current['key'] and current['key'] != key:
                    return False
                if current['key'] == key and (not play or current['playing']):
                    if not require_position or abs(current['position'] - seconds) < 1.8:
                        return True
                time.sleep(0.09)
            return False

        try:
            if observed(1.4, require_position=True):
                return 'ok'
            # 长暂停后网易云可能先接收跳转指令，恢复播放时再从原来的位置重建会话。
            if start and observed(1, require_position=False):
                result = press(generation, command)
                if result != 'ok':
                    return result
                if observed(1.2, require_position=True):
                    return 'ok'
        except MEDIA_ERRORS:
            return '暂时无法读取网易云音乐进度'
        return '网易云音乐未确认进度调整'

    def do_POST(self):
        if self.headers.get('X-Grain-Request') != '1':
            return self.reply(403, {})
        if self.path == '/api/pair':
            length = self.headers.get('Content-Length','')
            if not length.isdigit() or int(length) != 6:
                return self.reply(400, {})
            pin = self.rfile.read(6)
            with pair_lock:
                ip = self.client_address[0]
                now = time.monotonic()
                recent = [t for t in failures.get(ip,[]) if now-t < 60]
                if len(recent) >= 8:
                    return self.reply(429, {'error':'请在一分钟后再试'})
                if not hmac.compare_digest(pin,PIN.encode()):
                    failures[ip] = recent + [now]
                    return self.reply(403, {'error':'配对码有误'})
                failures.pop(ip,None)
            return self.send_data(200,b'{}',cookie='grain='+TOKEN+'; Path=/; Max-Age=31536000; HttpOnly; SameSite=Strict')
        if not self.authorized():
            return self.reply(401, {})
        try:
            selection = target()
        except MEDIA_ERRORS:
            return self.reply(503, {'error':'Mac 暂时无法确定播放器'})
        if not self.target_matches(selection):
            return
        _, generation = selection
        if self.path == '/api/control/seek':
            return self.seek(selection)
        if self.path == '/api/control/queue':
            return self.play_queue(selection)
        if self.path == '/api/control/volume':
            return self.volume(generation, setting=True)
        if self.path == '/api/control/mode':
            return self.playback_mode(generation, advance=True)
        action = self.path.split('/')[-1]
        if self.path != '/api/control/'+action or action not in ('play','pause','next','previous'):
            return self.reply(404, {})
        with control_lock:
            result = press(generation, action)
            if result == 'ok':
                with player.lock:
                    player.force_refresh = True
        return self.reply(200 if result == 'ok' else 409, {'error':'' if result == 'ok' else result})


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
        service = ThreadingHTTPServer(('', port), Handler)
    except OSError as error:
        if error.errno == errno.EADDRINUSE:
            reason = f'端口 {port} 已被占用'
        elif error.errno == errno.EACCES:
            reason = f'没有权限使用端口 {port}'
        else:
            reason = f'无法监听端口 {port}（{error.strerror}）'
        print('error ' + reason, flush=True)
        sys.exit(1)
    print('ready', flush=True)
    service.serve_forever()
