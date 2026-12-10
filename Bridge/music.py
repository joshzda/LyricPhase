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

QQ_BUNDLE = 'com.tencent.QQMusicMac'
NETEASE_BUNDLE = 'com.netease.163music'
QQ_QUEUE = Path.home() / 'Library/Containers' / QQ_BUNDLE / 'Data/Library/Application Support/QQMusicMac/iTemp/PlayingList.archive'
NETEASE_QUEUE = (Path.home() / 'Library/Containers' / NETEASE_BUNDLE /
                 'Data/Documents/storage/file_storage/webdata/file/playingList')
CACHE = Path.home() / 'Library/Caches/com.local.grainplayer/lyrics'
TOOL = os.environ.get('GRAIN_MEDIA_CONTROL') or shutil.which('media-control')


def read_media(bundle, artwork=False):
    if not TOOL:
        raise RuntimeError('无法加载播放信息组件')
    args = [TOOL, 'get', '--bundle-id=' + bundle, '--now']
    if not artwork:
        args.append('--no-artwork')
    records = json.loads(subprocess.check_output(args, timeout=5))
    return next((r for r in records if r.get('playing')), next(iter(records), {}))


def track_key(platform, record, mid):
    if not record.get('title'):
        return ''
    # QQ 音乐在同一首歌跳转进度时也会重新生成 contentItemIdentifier。
    fields = ['mid', mid] if mid else [record.get(k) for k in ('title', 'artist', 'album', 'duration')]
    return hashlib.sha256(json.dumps([platform, *fields]).encode()).hexdigest()[:32]


class Song(NamedTuple):
    title: str
    duration: float
    artist: str
    album: str
    mid: str
    album_mid: str
    song_id: int
    resource_id: str = ''
    image_url: str = ''


class QueueArchive(NamedTuple):
    songs: tuple
    tracks: tuple
    index: int
    revision: str


@functools.lru_cache(maxsize=1)
def read_qq_queue(path, signature):
    archive = plistlib.loads(path.read_bytes())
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


@functools.lru_cache(maxsize=1)
def read_netease_queue(path, signature):
    archive = plistlib.loads(path.read_bytes())
    rows = json.loads(archive['$objects'][1])['list']
    rows = sorted(rows, key=lambda row: row['displayOrder'])

    def song(row):
        item = row.get('track')
        if not isinstance(item, dict):
            return None
        identifier = str(item.get('id', ''))
        song_id = int(identifier) if re.fullmatch(r'[1-9][0-9]{0,18}', identifier) else 0
        duration = item.get('duration')
        duration = duration / 1000 if type(duration) in (float, int) and math.isfinite(duration) else 0
        artist = ' / '.join(a['name'] for a in (item.get('artists') or []) if a.get('name'))
        album = item.get('album') or {}
        return Song(item.get('name') or '', max(0, duration), artist, album.get('name') or '', str(song_id) if song_id else '', '',
                    song_id, str(row.get('resourceId') or ''), album.get('picUrl') or '')

    tracks = tuple(song(row) for row in rows)
    digest = hashlib.sha256(json.dumps(tracks).encode()).hexdigest()[:32]
    return QueueArchive(tuple(track for track in tracks if track), tracks, -1, digest)


class Music:
    def __init__(self, platform, label, bundle, path, read_queue):
        self.platform = platform
        self.label = label
        self.bundle = bundle
        self.path = path
        self.read_queue = read_queue

    def media(self, artwork=False):
        return read_media(self.bundle, artwork)

    def queue(self, generation=''):
        info = self.path.stat()
        archive = self.read_queue(self.path, (info.st_ino, info.st_size, info.st_mtime_ns))
        revision = hashlib.sha256(f'{self.platform}:{generation}:{archive.revision}'.encode()).hexdigest()[:32]
        return archive._replace(revision=revision)

    def match(self, record):
        try:
            tracks = self.queue().songs
        except (OSError, ValueError, IndexError, KeyError, TypeError, AttributeError, plistlib.InvalidFileException):
            return '', ''
        candidates = [song for song in tracks if song.title == record.get('title') and song.mid
                      and abs(song.duration - (record.get('duration') or 0)) < 2]
        return self.identify(candidates, record)


class QQMusic(Music):
    def identify(self, candidates, record):
        candidates = [song for song in candidates if re.fullmatch('[a-zA-Z0-9]+', song.mid)]
        for field in ('artist', 'album'):
            exact = [song for song in candidates if getattr(song, field) == record.get(field)]
            if exact:
                candidates = exact
        identifiers = {(song.mid, song.album_mid) for song in candidates}
        return identifiers.pop() if len(identifiers) == 1 else ('', '')

    def queue_command(self, queue, index):
        track = queue.tracks[index]
        if not track.song_id:
            raise ValueError('这首歌缺少 QQ 音乐歌曲编号，无法静默点播')
        if any(song and song.song_id == track.song_id for song in queue.tracks[:index]):
            raise ValueError('这首歌在队列中重复，无法静默切到这一行')
        return f'queue-play {track.song_id}'

    def lyric_source(self, mid):
        url = 'https://c.y.qq.com/lyric/fcgi-bin/fcg_query_lyric_new.fcg?format=json&songmid=' + mid
        payload = fetch_json(url, 'https://y.qq.com/')
        if payload.get('code') != 0:
            raise RuntimeError('歌词服务暂时不可用')
        return base64.b64decode(payload.get('lyric') or '').decode()

    def fallback_cover(self, album_mid, mid):
        if album_mid and re.fullmatch('[a-zA-Z0-9]+', album_mid):
            url = 'https://y.gtimg.cn/music/photo_new/T002R300x300M000' + album_mid + '.jpg'
            with urllib.request.urlopen(url, timeout=6) as response:
                return response.read(2000000)
        return b''


class NeteaseMusic(Music):
    def identify(self, candidates, record):
        artist = record.get('artist') or ''
        album = record.get('album') or ''
        matches = {song.mid for song in candidates
                   if (not artist or all(name in artist for name in song.artist.split(' / ')))
                   and (not album or not song.album or song.album == album)}
        return (matches.pop(), '') if len(matches) == 1 else ('', '')

    def queue_command(self, queue, index):
        # 虚拟列表只暴露已渲染的曲目，按连续区间与文件中的行序核对。
        songs = [dict(title=song.title, artist=song.artist, duration=int(song.duration))
                 if song else None for song in queue.tracks]
        payload = dict(index=index, songs=songs)
        return 'queue-row ' + json.dumps(payload, ensure_ascii=True, separators=(',', ':'))

    def lyric_source(self, mid):
        if not mid.isascii() or not mid.isdecimal():
            raise LookupError
        payload = fetch_json('https://music.163.com/api/song/lyric?id=' + mid + '&lv=-1', 'https://music.163.com/')
        if payload.get('code') != 200:
            raise RuntimeError('歌词服务暂时不可用')
        return (payload.get('lrc') or {}).get('lyric') or ''

    def fallback_cover(self, album_mid, mid):
        for song in self.queue().songs:
            if song.mid == mid and re.fullmatch(r'https?://p[0-9]+\.music\.126\.net/[A-Za-z0-9_=/.-]+',
                                               song.image_url):
                url = 'https://' + song.image_url.split('://', 1)[1] + '?param=300y300'
                with urllib.request.urlopen(url, timeout=6) as response:
                    return response.read(2000000)
        return b''


MUSIC = {
    'qq': QQMusic('qq', 'QQ 音乐', QQ_BUNDLE, QQ_QUEUE, read_qq_queue),
    'netease': NeteaseMusic('netease', '网易云音乐', NETEASE_BUNDLE, NETEASE_QUEUE, read_netease_queue),
}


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

    def state(self, platform, generation, fresh=False, fallback=None):
        with self.lock:
            if self.last.get('target') != generation:
                self.last = {}
                self.seek_until = 0
                self.item_id = None
            music = MUSIC.get(platform)
            now = time.monotonic()
            if not fresh and not self.force_refresh and now - self.sample < 0.3 and self.last:
                return dict(self.last)
            self.force_refresh = False
            record = music.media() if music else {}
            if platform == 'netease' and (not record.get('title') or not record.get('duration')) and fallback:
                record = fallback(generation)
            now = time.monotonic()
            if (not fresh and not record.get('title') and self.last.get('key')
                    and (now - self.sample < 2 or (platform == 'netease' and not self.last['playing']))):
                # 跳转时偶尔会读到一帧空信息。控制请求仍会检查播放器的实时曲目。
                snapshot = dict(self.last)
                if snapshot['playing']:
                    snapshot['position'] = min(snapshot['duration'], snapshot['position'] + now - self.sample)
                return snapshot
            mid, album_mid = music.match(record) if record.get('title') else ('', '')
            key = track_key(platform, record, mid)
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
                elif platform == 'qq' and not playing and item_id == self.item_id:
                    position = self.last['position'] + min(elapsed, 1)
                elif platform == 'netease' and not playing and abs(position - expected) < 1:
                    # 播放栏只显示整秒，长暂停切换到播放栏采样时保留已确认的小数进度。
                    position = expected
            else:
                self.seek_until = 0
            self.item_id = item_id
            position = min(duration, max(0, position))
            can_seek = duration > 0 and any(c.get('id') == 24 and c.get('enabled')
                                            for c in (record.get('supportedCommands') or []))
            self.last = dict(canSeek=can_seek, key=key, mid=mid, albumMid=album_mid, title=record.get('title') or '',
                             artist=record.get('artist') or '', album=record.get('album') or '',
                             duration=duration, position=position, playing=playing, target=generation,
                             platform=platform, player=music.label if music else '')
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


def fetch_json(url, referer):
    request = urllib.request.Request(url, headers={'Referer':referer})
    with urllib.request.urlopen(request, timeout=7) as response:
        return json.load(response)


@functools.lru_cache(maxsize=32)
def lyrics(platform, mid):
    folder = CACHE / platform
    file = folder / (mid + '.json')
    # 旧版本只支持 QQ 音乐，原目录中的缓存仍可离线使用。
    sources = (file, CACHE / file.name) if platform == 'qq' else (file,)
    for source in sources:
        try:
            rows = json.loads(source.read_bytes())
            if isinstance(rows, list) and rows:
                return rows
        except (OSError, ValueError):
            continue
    rows = parse_lrc(MUSIC[platform].lyric_source(mid))
    if rows:
        try:
            folder.mkdir(exist_ok=True, parents=True)
            temp = file.with_suffix('.%s.tmp' % threading.get_ident())
            temp.write_text(json.dumps(rows, ensure_ascii=False))
            temp.replace(file)
        except OSError:
            pass
    return rows
