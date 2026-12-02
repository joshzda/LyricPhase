import base64
import errno
import functools
import hmac
import json
import math
import os
import secrets
import select
import re
import subprocess
import urllib.request
import sys
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from music import Player, lyrics, match_song, queue_index, queue_snapshot, read_media, track_key

WEB = Path(__file__).resolve().parent.parent / 'Web'
DEVICE = os.environ['GRAIN_DEVICE']
PIN = os.environ.pop('GRAIN_PIN')
TOKEN = os.environ.pop('GRAIN_TOKEN')
player = Player()
control_lock = threading.Lock()
pair_lock = threading.Lock()
failures = {}


def press(action):
    request_id = secrets.token_hex(8)
    print('command', request_id, action, flush=True)
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:
        ready, _, _ = select.select([sys.stdin], [], [], max(0, deadline - time.monotonic()))
        if not ready:
            break
        parts = sys.stdin.readline().strip().split(' ', 1)
        if len(parts) == 2 and parts[0] == request_id:
            return parts[1]
    return 'Mac 控制超时'


@functools.lru_cache(maxsize=3)
def cover(key, album_mid):
    r = read_media(artwork=True)
    if track_key(r, match_song(r)[0]) != key:
        raise LookupError
    data = base64.b64decode(r.get('artworkData') or '')
    if not data and isinstance(album_mid,str) and re.fullmatch('[a-zA-Z0-9]+', album_mid):
        url = 'https://y.gtimg.cn/music/photo_new/T002R300x300M000' + album_mid + '.jpg'
        with urllib.request.urlopen(url,timeout=6) as response:
            data = response.read(2000000)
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
        if path == '/api/volume':
            return self.volume()
        if path == '/api/mode':
            return self.playback_mode()
        if path == '/api/queue':
            return self.queue(parse_qs(url.query).get('revision', [''])[0])
        try:
            state = player.state()
            if path == '/api/state':
                if parse_qs(url.query).get('queue') == ['1']:
                    try:
                        queue = queue_snapshot()
                        state['queue'] = {'revision':queue.revision, 'current':queue_index(queue, state)}
                    except (OSError, ValueError, IndexError, KeyError, TypeError):
                        pass
                return self.reply(200, dict(state, device=DEVICE))
            if state['key'] and path == '/art/' + state['key']:
                kind, data = cover(state['key'], state['albumMid'])
                return self.send_data(200, data, kind, cache='private, max-age=86400')
            if state['mid'] and path == '/lyrics/' + state['mid']:
                return self.reply(200, lyrics(state['mid']))
            return self.reply(404, {})
        except LookupError:
            return self.reply(404, {})
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
            return self.reply(503, {'error':'暂时无法读取 QQ 音乐'})

    def queue(self, revision):
        try:
            queue = queue_snapshot()
            state = player.state()
        except FileNotFoundError:
            return self.reply(200, {'revision':'', 'current':-1, 'tracks':[]})
        except (OSError, ValueError, IndexError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError):
            return self.reply(503, {'error':'暂时无法读取 QQ 音乐播放列表'})
        result = {'revision':queue.revision, 'current':queue_index(queue, state)}
        if queue.revision != revision:
            result['tracks'] = [dict(title=song.title, artist=song.artist, duration=song.duration)
                                if song and song.title else None for song in queue.tracks]
        return self.reply(200, result)

    def play_queue(self):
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
                queue = queue_snapshot()
            except (OSError, ValueError, IndexError, KeyError, TypeError):
                return self.reply(503, {'error':'暂时无法读取 QQ 音乐播放列表'})
            if revision != queue.revision:
                return self.reply(409, {'error':'播放列表已更新，请重新选歌'})
            if index >= len(queue.tracks) or not queue.tracks[index] or not queue.tracks[index].title:
                return self.reply(400, {'error':'曲目位置无效'})
            track = queue.tracks[index]
            if not track.song_id:
                return self.reply(409, {'error':'这首歌缺少 QQ 音乐歌曲编号，无法静默点播'})
            # QQ 音乐按歌曲编号选择队列里第一次出现的位置。
            if any(song and song.song_id == track.song_id for song in queue.tracks[:index]):
                return self.reply(409, {'error':'这首歌在队列中重复，无法静默切到这一行'})
            result = press(f'queue-play {track.song_id}')
            if result == 'ok':
                deadline = time.monotonic() + 5
                result = 'QQ 音乐未确认播放这首歌'
                while time.monotonic() < deadline:
                    try:
                        current = queue_snapshot()
                        state = player.state(fresh=True)
                    except (OSError, ValueError, IndexError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError):
                        break
                    if current.revision != revision:
                        result = '播放列表已更新，请重新选歌'
                        break
                    if state['playing'] and queue_index(current, state) == index:
                        result = 'ok'
                        break
                    time.sleep(0.10)
        return self.reply(200 if result == 'ok' else 409, {'error':'' if result == 'ok' else result})

    def playback_mode(self, advance=False):
        with control_lock:
            result = press('mode-next' if advance else 'mode')
            if advance and result in ('order','single','shuffle'):
                # 切换会重建 QQ 音乐菜单，旧菜单项仍保留之前的勾选状态。
                deadline = time.monotonic() + 1.5
                while press('mode') != result:
                    if time.monotonic() >= deadline:
                        return self.reply(409, {'error':'QQ 音乐未确认播放模式'})
                    time.sleep(0.06)
        if result in ('order','single','shuffle'):
            return self.reply(200, {'mode':result})
        return self.reply(409, {'error':result})

    def volume(self, setting=False):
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
            result = press(command)
        if result.isdigit() and 0 <= int(result) <= 100:
            return self.reply(200, {'volume':int(result)})
        return self.reply(409, {'error':result})

    def seek(self):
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
                state = player.state(fresh=True)
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                return self.reply(503, {'error':'暂时无法读取 QQ 音乐'})
            if state['key'] != key:
                return self.reply(409, {'error':'歌曲已切换，请重新拖动'})
            if not state['canSeek'] or seconds > state['duration']:
                return self.reply(409, {'error':'当前歌曲无法跳到该位置'})
            result = press('seek ' + str(seconds))
            if result == 'ok':
                if play and not state['playing']:
                    result = press('play')
                player.did_seek(key, seconds)
        return self.reply(200 if result == 'ok' else 409, {'error':'' if result == 'ok' else result})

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
        if self.path == '/api/control/seek':
            return self.seek()
        if self.path == '/api/control/queue':
            return self.play_queue()
        if self.path == '/api/control/volume':
            return self.volume(setting=True)
        if self.path == '/api/control/mode':
            return self.playback_mode(advance=True)
        action = self.path.split('/')[-1]
        if self.path != '/api/control/'+action or action not in ('play','pause','next','previous'):
            return self.reply(404, {})
        with control_lock:
            result = press(action)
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
