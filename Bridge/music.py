import base64
import functools
import hashlib
import html
import json
import math
import os
import plistlib
import re
import shutil
import subprocess
import threading
import time
import urllib.request
from pathlib import Path
from typing import NamedTuple

BUNDLE = 'com.tencent.QQMusicMac'
QUEUE = Path.home() / 'Library/Containers' / BUNDLE / 'Data/Library/Application Support/QQMusicMac/iTemp/PlayingList.archive'
CACHE = Path.home() / 'Library/Caches/com.local.grainplayer/lyrics'
TOOL = os.environ.get('GRAIN_MEDIA_CONTROL') or shutil.which('media-control')


def read_media(artwork=False):
    if not TOOL:
        raise RuntimeError('无法加载播放信息组件')
    args = [TOOL, 'get', '--bundle-id=' + BUNDLE, '--now']
    if not artwork:
        args.append('--no-artwork')
    records = json.loads(subprocess.check_output(args, timeout=5))
    return next((r for r in records if r.get('playing')), next(iter(records), {}))


def track_key(record, mid):
    if not record.get('title'):
        return ''
    # QQ 音乐在同一首歌跳转进度时也会重新生成 contentItemIdentifier。
    fields = ['mid', mid] if mid else [record.get(k) for k in ('title', 'artist', 'album', 'duration')]
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()[:32]


class Song(NamedTuple):
    title: str
    duration: float
    artist: str
    album: str
    mid: str
    album_mid: str
    song_id: int


class QueueArchive(NamedTuple):
    songs: tuple
    tracks: tuple
    index: int
    revision: str


@functools.lru_cache(maxsize=1)
def read_queue(revision):
    archive = plistlib.loads(QUEUE.read_bytes())
    objects = archive['$objects']

    def value(v):
        return objects[v.data] if isinstance(v, plistlib.UID) else v

    def string(v):
        decoded = value(v)
        return decoded if isinstance(decoded, str) else ''

    def song(item):
        item = value(item)
        if not isinstance(item, dict) or 'song_Mid' not in item:
            return None
        singer = value(item.get('singerInfo'))
        album = value(item.get('albumInfo'))
        duration = value(item.get('song_Duration'))
        if type(duration) not in (float, int) or not math.isfinite(duration) or duration < 0:
            duration = 0
        song_id = value(item.get('songId'))
        if type(song_id) is not int or not 0 < song_id < 2**63:
            song_id = 0
        return Song(string(item.get('songName')), duration,
                    string(singer.get('name')) if isinstance(singer, dict) else '',
                    string(album.get('name')) if isinstance(album, dict) else '',
                    string(item['song_Mid']), string(album.get('albumMid')) if isinstance(album, dict) else '', song_id)

    top = archive.get('$top', {})
    playlist = value(top.get('PlayingList'))
    ordered = value(playlist.get('ListData')) if isinstance(playlist, dict) else None
    refs = ordered.get('NS.objects', ()) if isinstance(ordered, dict) else ()
    tracks = tuple(song(ref) for ref in refs)
    songs = tuple(item for item in (song(entry) for entry in objects) if item is not None)
    index = value(top.get('LastPlayingIndex'))
    digest = hashlib.sha256(json.dumps(tracks).encode()).hexdigest()[:32]
    return QueueArchive(songs, tracks, index if type(index) is int else -1, digest)


def queue_snapshot():
    return read_queue(QUEUE.stat().st_mtime_ns)


def queue_index(queue, state):
    if not state['key']:
        return -1

    def matches(track):
        if not track or track.title != state['title']:
            return False
        if state['mid']:
            return track.mid == state['mid']
        return (not state['artist'] or track.artist == state['artist']) and abs(track.duration - state['duration']) < 2

    if 0 <= queue.index < len(queue.tracks) and matches(queue.tracks[queue.index]):
        return queue.index
    candidates = [i for i, track in enumerate(queue.tracks) if matches(track)]
    return candidates[0] if len(candidates) == 1 else -1


def match_song(record):
    try:
        tracks = queue_snapshot().songs
        matches = [(song.artist, song.album, song.mid, song.album_mid) for song in tracks
                   if song.title == record.get('title') and abs(song.duration - (record.get('duration') or 0)) < 2
                   and re.fullmatch('[a-zA-Z0-9]+', song.mid)]
        for index, field in enumerate(('artist','album')):
            exact = [m for m in matches if m[index] == record.get(field)]
            if exact:
                matches = exact
        identifiers = {(m[2], m[3]) for m in matches}
        return identifiers.pop() if len(identifiers) == 1 else ('','')
    except (OSError, ValueError, IndexError, KeyError, TypeError, plistlib.InvalidFileException):
        return ('','')


class Player:
    def __init__(self):
        self.lock = threading.Lock()
        self.last = {}
        self.sample = 0
        self.force_refresh = False
        self.seek_until = 0
        self.item_id = None

    def did_seek(self, key, seconds):
        with self.lock:
            if self.last.get('key') == key:
                self.last['position'] = seconds
                self.sample = time.monotonic()
                self.seek_until = self.sample + 4
            self.force_refresh = True

    def state(self, fresh=False):
        with self.lock:
            now = time.monotonic()
            if not fresh and not self.force_refresh and now - self.sample < 0.3 and self.last:
                return dict(self.last)
            self.force_refresh = False
            record = read_media()
            now = time.monotonic()
            if (not fresh and not record.get('title') and self.last.get('key')
                    and now - self.sample < 2):
                # 跳转时偶尔会读到一帧空信息。控制请求仍会检查播放器的实时曲目。
                snapshot = dict(self.last)
                if snapshot['playing']:
                    snapshot['position'] = min(snapshot['duration'], snapshot['position'] + now - self.sample)
                return snapshot
            mid, album_mid = match_song(record) if record.get('title') else ('','')
            key = track_key(record, mid)
            item_id = record.get('contentItemIdentifier')
            playing = bool(record.get('playing'))
            duration = float(record.get('duration') or 0)
            position = record.get('elapsedTimeNow') if playing else record.get('elapsedTime')
            position = float(position or 0)
            if key and self.last.get('key') == key:
                elapsed = now - self.sample if self.last['playing'] else 0
                expected = min(duration, self.last['position'] + elapsed)
                if self.seek_until:
                    # 指令先于播放状态确认。给旧采样短暂的追赶时间，超时后以播放器为准。
                    if now < self.seek_until and abs(position - expected) > 1.5:
                        position = expected
                    else:
                        self.seek_until = 0
                elif not playing and item_id == self.item_id:
                    position = self.last['position'] + min(elapsed, 1)
            else:
                self.seek_until = 0
            self.item_id = item_id
            position = min(duration, max(0, position))
            can_seek = duration > 0 and any(c.get('id') == 24 and c.get('enabled')
                                            for c in (record.get('supportedCommands') or []))
            self.last = dict(canSeek=can_seek, key=key, mid=mid, albumMid=album_mid, title=record.get('title') or '',
                             artist=record.get('artist') or '', album=record.get('album') or '',
                             duration=duration, position=position, playing=playing)
            self.sample = now
            return dict(self.last)


def parse_lrc(source):
    offset = re.search(r'\[offset:\s*([+-]?\d+)\]', source, re.I)
    adjustment = int(offset[1]) / 1000 if offset else 0
    rows = []
    time_tag = re.compile(r'\[(\d+):(\d{1,2}(?:\.\d+)?)\]')
    for line in html.unescape(source).splitlines():
        words = time_tag.sub('', line).strip()
        if words:
            for minutes, seconds in time_tag.findall(line):
                rows.append([max(0, 60 * int(minutes) + float(seconds) - adjustment), words])
    return sorted(rows, key=lambda row: row[0])


@functools.lru_cache(maxsize=32)
def lyrics(mid):
    file = CACHE / (mid + '.json')
    try:
        rows = json.loads(file.read_bytes())
        if isinstance(rows,list) and rows:
            return rows
    except (OSError, ValueError):
        pass
    url = 'https://c.y.qq.com/lyric/fcgi-bin/fcg_query_lyric_new.fcg?format=json&songmid=' + mid
    request = urllib.request.Request(url, headers={'Referer':'https://y.qq.com/'})
    with urllib.request.urlopen(request, timeout=7) as response:
        payload = json.load(response)
    if payload.get('code') != 0:
        raise RuntimeError('歌词服务暂时不可用')
    rows = parse_lrc(base64.b64decode(payload.get('lyric') or '').decode())
    if rows:
        try:
            CACHE.mkdir(exist_ok=True, parents=True)
            temp = file.with_suffix('.%s.tmp' % threading.get_ident())
            temp.write_text(json.dumps(rows, ensure_ascii=False))
            temp.replace(file)
        except OSError:
            pass
    return rows
