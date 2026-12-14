import atexit
import base64
import functools
import hashlib
import html
import http.client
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
from collections import Counter
from pathlib import Path
from typing import NamedTuple, Optional

import netease_settings

QQ_BUNDLE = 'com.tencent.QQMusicMac'
NETEASE_BUNDLE = 'com.netease.163music'
QQ_QUEUE = (
    Path.home()
    / 'Library/Containers'
    / QQ_BUNDLE
    / 'Data/Library/Application Support/QQMusicMac/iTemp/PlayingList.archive'
)
NETEASE_QUEUE = (
    Path.home()
    / 'Library/Containers'
    / NETEASE_BUNDLE
    / 'Data/Documents/storage/file_storage/webdata/file/playingList'
)
CACHE = Path.home() / 'Library/Caches/com.local.grainplayer/lyrics'
TOOL = os.environ.get('GRAIN_MEDIA_CONTROL') or shutil.which('media-control')


def media_records(data, bundle):
    records = json.loads(data)
    if not isinstance(records, list) or any(
        not isinstance(r, dict) or r.get('bundleIdentifier') != bundle for r in records
    ):
        raise ValueError('媒体会话不匹配')
    return records


class MediaReader:
    """同一条管道逐次请求新样本，绝不复用上一条指令之前的状态。"""

    def __init__(self, script, bundle):
        self.script = script
        self.bundle = bundle
        self.lock = threading.Lock()
        self.process = None

    def close(self):
        proc, self.process = self.process, None
        if proc is not None:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            proc.stdin.close()
            proc.stdout.close()

    def read(self):
        with self.lock:
            if self.process is None or self.process.poll() is not None:
                self.close()
                self.process = subprocess.Popen(
                    ['/usr/bin/perl', self.script, self.bundle], stdin=subprocess.PIPE, stdout=subprocess.PIPE
                )
            try:
                self.process.stdin.write(b'get\n')
                self.process.stdin.flush()
                # 读取器为每轮查询设置 4 秒超时，异常退出时会读到 EOF。
                line = self.process.stdout.readline(2**20)
                if not line.endswith(b'\n'):
                    raise ValueError('媒体读取中断')
                return media_records(line, self.bundle)
            except (OSError, ValueError):
                self.close()
                raise


def make_reader(bundle):
    if os.environ.get('GRAIN_MEDIA_CONTROL') and (script := Path(TOOL).with_name('MediaReader.pl')).is_file():
        reader = MediaReader(script, bundle)
        atexit.register(reader.close)
        return reader


# 每个平台独占一个延迟启动的只读进程，切换平台时不改变已有进程的查询目标。
qq_reader = make_reader(QQ_BUNDLE)
netease_reader = make_reader(NETEASE_BUNDLE)


def read_media(bundle, artwork=False):
    if bundle not in (QQ_BUNDLE, NETEASE_BUNDLE):
        raise ValueError('无效的播放器')
    if not TOOL:
        raise RuntimeError('无法加载播放信息组件')
    args = [TOOL, 'get', '--bundle-id=' + bundle, '--now']
    if not artwork:
        args.append('--no-artwork')
        if bundle == NETEASE_BUNDLE:
            args.append('--allow-missing-title')
    reader = qq_reader if bundle == QQ_BUNDLE else netease_reader
    records = None
    if not artwork and reader is not None:
        try:
            records = reader.read()
        except (OSError, ValueError):
            # 读取器可能正好空闲退出。只重新查询状态，不重发控制。
            pass
    if records is None:
        records = media_records(subprocess.check_output(args, timeout=5), bundle)
    return next((r for r in records if r.get('playing')), next(iter(records), {}))


def track_key(platform, record, mid):
    if not record.get('title'):
        return ''
    # QQ 音乐在同一首歌跳转进度时也会重新生成 contentItemIdentifier。
    fields = ['mid', mid] if mid else [record.get(k) for k in ('title', 'artist', 'album', 'duration')]
    if platform == 'netease':
        # 已打开的旧页面只用 key 构造 /art/ 地址，且保留同一首歌的旧图片。
        # 只对网易云升级一次标识，下一次状态轮询便会重新取图，无需清除 Safari 缓存。
        fields.append('art-1024')
    return hashlib.sha256(json.dumps([platform, *fields]).encode()).hexdigest()[:32]


class Song(NamedTuple):
    title: str
    duration: float
    artist: str
    album: str
    mid: str
    album_mid: str
    image_url: str = ''


class QueueArchive(NamedTuple):
    songs: tuple
    tracks: tuple
    index: int
    revision: str
    qq_ids: tuple = ()
    # None 表示网易云的行标识不完整，空元组表示只有显示顺序可用。
    netease_random: Optional[tuple] = None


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
        return Song(
            string(item.get('songName')),
            duration,
            string(singer.get('name')) if isinstance(singer, dict) else '',
            string(album.get('name')) if isinstance(album, dict) else '',
            string(item['song_Mid']),
            string(album.get('albumMid')) if isinstance(album, dict) else '',
        )

    top = archive.get('$top', {})
    playlist = value(top.get('PlayingList'))
    ordered = value(playlist.get('ListData')) if isinstance(playlist, dict) else None
    refs = ordered.get('NS.objects', ()) if isinstance(ordered, dict) else ()
    tracks = tuple(song(ref) for ref in refs)
    songs = tuple(item for item in (song(entry) for entry in objects) if item is not None)
    index = value(top.get('LastPlayingIndex'))
    ids = tuple(value(item.get('songId')) if isinstance(item, dict) else None for item in map(value, refs))
    ids = tuple(x if type(x) is int and 0 < x < 2**63 else 0 for x in ids)
    digest = hashlib.sha256(json.dumps([tracks, ids]).encode()).hexdigest()[:32]
    return QueueArchive(songs, tracks, index if type(index) is int else -1, digest, ids)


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
        return Song(
            item.get('name') or '',
            max(0, duration),
            artist,
            album.get('name') or '',
            str(song_id) if song_id else '',
            '',
            album.get('picUrl') or '',
        )

    tracks = tuple(song(row) for row in rows)
    # 只在原生行标识与歌曲编号一一对应时计算方向。不依据磁盘数组顺序猜测随机模式。
    random = None
    if (
        0 < len(rows) <= 10000
        and len({s.mid for s in tracks if s}) == len(rows)
        and all(
            s
            and s.mid
            and s.title
            and row.get('resourceType') == 'track'
            and str(row.get('resourceId')) == str(row.get('trackId')) == s.mid
            and type(row['displayOrder']) is int
            and row['displayOrder'] == i
            for i, (s, row) in enumerate(zip(tracks, rows))
        )
    ):
        ranks = [row.get('randomOrder') for row in rows]
        random = ()
        if all(type(rank) is int for rank in ranks) and len(set(ranks)) == len(rows):
            random = tuple(sorted(range(len(rows)), key=ranks.__getitem__))
    digest = hashlib.sha256(json.dumps([tracks, random]).encode()).hexdigest()[:32]
    return QueueArchive(tuple(track for track in tracks if track), tracks, -1, digest, netease_random=random)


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
        except (
            OSError,
            ValueError,
            IndexError,
            KeyError,
            TypeError,
            AttributeError,
            plistlib.InvalidFileException,
        ):
            return '', ''
        candidates = [
            song
            for song in tracks
            if song.title == record.get('title')
            and song.mid
            and abs(song.duration - (record.get('duration') or 0)) < 2
        ]
        return self.identify(candidates, record)


def qq_selectable_rows(queue):
    # 链接只识别歌曲编号。重复编号或不能唯一回读的曲目均不开放按行选择。
    counts = Counter(queue.qq_ids)
    mids = Counter(track.mid for track in queue.tracks if track and track.mid)
    return [
        bool(sid and counts[sid] == 1 and track and track.title and track.mid and mids[track.mid] == 1)
        for track, sid in zip(queue.tracks, queue.qq_ids)
    ]


class QQMusic(Music):
    def identify(self, candidates, record):
        candidates = [song for song in candidates if re.fullmatch('[a-zA-Z0-9]+', song.mid)]
        for field in ('artist', 'album'):
            exact = [song for song in candidates if getattr(song, field) == record.get(field)]
            if exact:
                candidates = exact
        identifiers = {(song.mid, song.album_mid) for song in candidates}
        return identifiers.pop() if len(identifiers) == 1 else ('', '')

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
        matches = {
            song.mid
            for song in candidates
            if (not artist or all(name in artist for name in song.artist.split(' / ')))
            and (not album or not song.album or song.album == album)
        }
        return (matches.pop(), '') if len(matches) == 1 else ('', '')

    def lyric_source(self, mid):
        if not mid.isascii() or not mid.isdecimal():
            raise LookupError
        payload = fetch_json('https://music.163.com/api/song/lyric?id=' + mid + '&lv=-1', 'https://music.163.com/')
        if payload.get('code') != 200:
            raise RuntimeError('歌词服务暂时不可用')
        return (payload.get('lrc') or {}).get('lyric') or ''

    def album_cover(self, mid):
        if not mid:
            raise LookupError
        # 只接受当前队列内该曲目的网易云专辑图。去掉已有缩放参数，按专辑复用高清图。
        urls = {
            song.image_url.partition('?')[0]
            for song in self.queue().songs
            if song.mid == mid and isinstance(song.image_url, str) and song.image_url
        }
        if len(urls) != 1:
            raise LookupError
        url = urls.pop()
        if not re.fullmatch(r'https?://p[0-9]+\.music\.126\.net/[A-Za-z0-9_=/.-]+', url):
            raise LookupError
        return self._fetch_cover('https://' + url.split('://', 1)[1] + '?param=1024y1024')

    @staticmethod
    @functools.lru_cache(maxsize=8)
    def _fetch_cover(url):
        # 只缓存下载完整的 JPEG/PNG，旧 Safari 不能直接显示 WebP。
        limit = 4 * 1024 * 1024
        request = urllib.request.Request(url, headers={'Accept': 'image/jpeg, image/png'})
        try:
            with urllib.request.urlopen(request, timeout=2) as response:
                data = response.read(limit + 1)
        except http.client.HTTPException as error:
            raise LookupError from error
        if len(data) > limit:
            raise LookupError
        if data.startswith(b'\xff\xd8\xff') and data.endswith(b'\xff\xd9'):
            return 'image/jpeg', data
        if data.startswith(b'\x89PNG\r\n\x1a\n') and data.endswith(b'IEND\xaeB`\x82'):
            return 'image/png', data
        raise LookupError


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
        return (not state['artist'] or track.artist == state['artist']) and abs(
            track.duration - state['duration']
        ) < 2

    if 0 <= queue.index < len(queue.tracks) and matches(queue.tracks[queue.index]):
        return queue.index
    candidates = [i for i, track in enumerate(queue.tracks) if matches(track)]
    return candidates[0] if len(candidates) == 1 else -1


# 仅列出已在对应播放器实测的定向媒体指令。系统声明的能力还须与此表取交集。
VERIFIED_COMMANDS = {
    platform: {'play': 0, 'pause': 1, 'next': 4, 'previous': 5, 'seek': 24} for platform in ('netease', 'qq')
}


class Player:
    def __init__(self, confirm_paused_session=None):
        self.confirm_paused_session = confirm_paused_session
        self.lock = threading.Lock()
        self.last = {}
        self.sample = 0
        self.shuffle_origin = None
        self.shuffle_until = 0
        self.paused_at = None

    def before_shuffle(self, generation):
        # 3.0.15 开启随机后可能撤回标题和时间，直至下一次原生播放事件。
        # 仅允许为本次操作前已确认的同一首歌延续显示。
        with self.lock:
            last = self.last
            if (
                last.get('platform') == 'netease'
                and last.get('target') == generation
                and last.get('mid')
                and last.get('positionKnown', True)
            ):
                self.shuffle_origin = (generation, last['mid'], last['playing'])
                self.shuffle_until = time.monotonic() + 3

    def keep_shuffle_track(self, record, generation):
        last = self.last
        if not self.shuffle_origin:
            return False
        if (
            self.shuffle_origin == (generation, last.get('mid'), last.get('playing'))
            and last.get('target') == generation
        ):
            if record.get('title') and time.monotonic() < self.shuffle_until:
                return False
            if (
                not record.get('title')
                and (not self.shuffle_until or time.monotonic() < self.shuffle_until)
                and record.get('supportedCommands')
                and netease_settings.read('transport') == (last['mid'], last['playing'])
            ):
                self.shuffle_until = 0
                return True
        self.shuffle_origin = None
        return False

    def paused_netease_song(self, record, generation):
        # 3.0.15 在暂停切换随机模式后可能只保留媒体命令。冷启动没有可沿用的时钟。
        # 必须有同一进程的实时暂停会话、原生曲目编号和唯一队列行，不能靠上次的歌名猜。
        pid = record.get('processIdentifier')
        if (
            not self.confirm_paused_session
            or type(pid) is not int
            or pid <= 0
            or record.get('bundleIdentifier') != NETEASE_BUNDLE
            or record.get('playing') is not False
            or any(record.get(k) for k in ('title', 'artist', 'album', 'duration'))
            or record.get('elapsedTime') is not None
            or not any(c.get('id') == 0 and c.get('enabled') for c in record.get('supportedCommands') or [])
        ):
            return None
        native = netease_settings.read('pausedTrack')
        if not native:
            return None
        identifier, duration = native
        try:
            songs = [s for s in MUSIC['netease'].queue(generation).tracks if s and s.mid == identifier]
        except (
            OSError,
            ValueError,
            IndexError,
            KeyError,
            TypeError,
            AttributeError,
            plistlib.InvalidFileException,
        ):
            return None
        if (
            len(songs) == 1
            and songs[0].title
            and abs(songs[0].duration - duration) < 1
            and self.confirm_paused_session(generation, pid)
        ):
            return songs[0]
        return None

    def state(self, platform, generation, fresh=False):
        with self.lock:
            music = MUSIC.get(platform)
            # 网易云常驻读取器能及时回读定位。仅合并同一轮页面并发的状态和资源查询。
            cache_time = 0.03 if platform == 'netease' and netease_reader else 0.3
            if not fresh and self.last.get('target') == generation and time.monotonic() - self.sample < cache_time:
                return dict(self.last)
            record = music.media() if music else {}
            paused_song = None
            if platform == 'netease' and self.keep_shuffle_track(record, generation):
                # 沿用网页的播放时钟。绝不补造 elapsedTime 或 timestamp 作为控制回执。
                last = self.last
                mid, album_mid = last['mid'], last['albumMid']
                rate = last.get('playbackRate', 1) if last['playing'] else 0
                record = dict(
                    record,
                    **{k: last[k] for k in ('title', 'artist', 'album', 'duration', 'playing')},
                    playbackRate=rate,
                )
                elapsed = last['position'] + rate * (time.monotonic() - self.sample)
            else:
                if platform != 'netease':
                    self.shuffle_origin = None
                elif not record.get('title'):
                    paused_song = self.paused_netease_song(record, generation)
                if paused_song:
                    mid, album_mid = paused_song.mid, ''
                    record = dict(
                        record,
                        title=paused_song.title,
                        artist=paused_song.artist,
                        album=paused_song.album,
                        duration=paused_song.duration,
                    )
                else:
                    mid, album_mid = music.match(record) if record.get('title') else ('', '')
                elapsed = record.get('elapsedTimeNow') if record.get('playing') else record.get('elapsedTime')
                self.paused_at = (
                    elapsed
                    if platform == 'netease'
                    and not record.get('playing')
                    and mid
                    and type(elapsed) in (int, float)
                    and math.isfinite(elapsed)
                    and elapsed >= 0
                    else None
                )
            key = track_key(platform, record, mid)
            playing = bool(record.get('playing'))
            duration = max(0.0, float(record.get('duration') or 0))
            if (
                platform == 'qq'
                and not playing
                and key
                and self.last.get('key') == key
                and self.last.get('target') == generation
            ):
                # QQ 暂停时原始位置可能停在上一次定位，系统外推值仍在走。
                # 连续观察到暂停时，冻结刚才的实际位置，避免歌词退回或继续滚动。
                gap = time.monotonic() - self.sample
                if not self.last['playing']:
                    elapsed = self.last['position']
                elif gap <= 2:
                    elapsed = self.last['position'] + gap
            position = min(duration, max(0.0, float(elapsed or 0)))
            supported = {c['id'] for c in record.get('supportedCommands') or [] if c.get('enabled')}
            controls = [
                name
                for name, code in VERIFIED_COMMANDS.get(platform, {}).items()
                if key and code in supported and (name != 'seek' or duration > 0)
            ]
            self.last = dict(
                controls=controls,
                canSeek='seek' in controls,
                key=key,
                mid=mid,
                albumMid=album_mid,
                title=record.get('title') or '',
                artist=record.get('artist') or '',
                album=record.get('album') or '',
                duration=duration,
                position=position,
                playing=playing,
                target=generation,
                platform=platform,
                player=music.label if music else '',
            )
            if paused_song:
                self.last['positionKnown'] = False
            rate = record.get('playbackRate')
            if platform == 'netease' and type(rate) in (int, float) and math.isfinite(rate) and rate >= 0:
                self.last['playbackRate'] = rate
            self.sample = time.monotonic()
            if fresh and platform == 'netease':
                # 控制确认需要播放器自己发布的位置，不能把系统随时间外推的值当作跳转回执。
                # 只返回给控制流程，不进入网页共用的状态缓存。
                return dict(
                    self.last,
                    mediaAnchor=(record.get('elapsedTime'), record.get('timestamp')),
                    pausedAt=self.paused_at,
                )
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
    request = urllib.request.Request(url, headers={'Referer': referer})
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
