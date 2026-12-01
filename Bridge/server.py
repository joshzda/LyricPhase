import base64
import functools
import hmac
import json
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
from urllib.parse import urlsplit

from music import Player, lyrics, read_media, track_key

WEB = Path(__file__).resolve().parent.parent / 'Web'
DEVICE = os.environ['GRAIN_DEVICE']
PIN = os.environ.pop('GRAIN_PIN')
TOKEN = os.environ.pop('GRAIN_TOKEN')
player = Player()
control_lock = threading.Lock()
pair_lock = threading.Lock()
failures = {}


def press(action):
    with control_lock:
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
    if track_key(r) != key:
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

    def authorized(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get('Cookie',''))
            item = cookie.get('grain')
            return item and hmac.compare_digest(item.value.encode(), TOKEN.encode())
        except ValueError:
            return False

    def do_GET(self):
        path = urlsplit(self.path).path
        assets = {'/':('index.html','text/html; charset=utf-8'), '/player.js':('player.js','application/javascript'),
                  '/style.css':('style.css','text/css'), '/grain.png':('grain.png','image/png'), '/icon.png':('icon.png','image/png')}
        if path in assets:
            name, kind = assets[path]
            return self.send_data(200, (WEB/name).read_bytes(), kind)
        if not self.authorized():
            return self.reply(401, {'device':DEVICE})
        try:
            state = player.state()
            if path == '/api/state':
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
        action = self.path.split('/')[-1]
        if self.path != '/api/control/'+action or action not in ('play','pause','next','previous'):
            return self.reply(404, {})
        result = press(action)
        if result == 'ok':
            with player.lock:
                player.force_refresh = True
        return self.reply(200 if result == 'ok' else 409, {'error':'' if result == 'ok' else result})


if __name__ == '__main__':
    from music import TOOL
    if not TOOL:
        print('error 请先安装 media-control（brew install media-control）', flush=True)
        sys.exit(1)
    try:
        service = ThreadingHTTPServer(('', 8765), Handler)
    except OSError as error:
        print('error 无法监听 8765 端口：' + str(error), flush=True)
        sys.exit(1)
    print('ready', flush=True)
    service.serve_forever()
