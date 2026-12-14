"""网易云音乐 3.0.15 的本机播放设置。只读 playingInfo，不写 WebKit 数据库。"""

import base64
import ctypes
import json
import math
import sqlite3
from collections import deque
from contextlib import closing
from pathlib import Path

ROOT = Path.home() / 'Library/WebKit/com.netease.163music/WebsiteData'
MODES = {'playOrder': 'order', 'playCycle': 'cycle', 'playOneCycle': 'single', 'playRandom': 'shuffle'}
NEXT_MODE = {'order': 'cycle', 'cycle': 'single', 'single': 'shuffle', 'shuffle': 'order'}
STEP = 5


def decode(value):
    # 本版客户端本地 playingInfo 的固定存储格式，AES-128-ECB / PKCS7。
    # 仅对只读查询返回的这一项做解码，既不读取登录信息，也不执行客户端脚本。
    raw = base64.b64decode(value.decode('utf-16-le'), validate=True)
    if not raw or len(raw) % 16:
        raise ValueError
    crypt = ctypes.CDLL('/usr/lib/system/libcommonCrypto.dylib').CCCrypt
    size, buf, ptr = ctypes.c_size_t, ctypes.c_void_p, ctypes.c_char_p
    crypt.argtypes = [ctypes.c_uint32] * 3 + [ptr, size, buf, ptr, size, buf, size, ctypes.POINTER(size)]
    crypt.restype = ctypes.c_int32
    output = ctypes.create_string_buffer(len(raw))
    used = size()
    if crypt(1, 0, 3, b'a' * 16, 16, None, raw, len(raw), output, len(raw), ctypes.byref(used)) != 0:
        raise ValueError
    return json.loads(output.raw[: used.value])


def read_settings():
    result = {}
    for path in ROOT.rglob('localstorage.sqlite3'):
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=0.08)) as db:
            row = db.execute(
                "SELECT value FROM ItemTable WHERE key = 'playingInfo' AND length(value) <= 1048576"
            ).fetchone()
        if not row:
            continue
        if result:
            raise ValueError('网易云播放设置来源不唯一')
        data = decode(row[0])
        volume = data.get('playingVolume')
        if type(volume) in (float, int) and math.isfinite(volume) and 0 <= volume <= 1:
            result['volume'] = int(volume * 100 + 0.5)
            remembered = data.get('muteVolume')
            if (
                volume == 0
                and data.get('resourceType') == 'track'
                and not data.get('isPlayingVideo')
                and type(remembered) in (int, float)
                and math.isfinite(remembered)
                and 0.005 <= remembered <= 1
            ):
                result['restoreVolume'] = int(remembered * 100 + 0.5)
        if data.get('playingMode') in MODES:
            result['mode'] = MODES[data['playingMode']]
            # 心动模式可能接管播放列表。缺字段、视频、非歌曲场景都不尝试切换。
            if (
                data.get('isCanHeartBeat') is False
                and data.get('resourceType') == 'track'
                and not data.get('isPlayingVideo')
            ):
                result['canAdvance'] = True
        if (
            data.get('resourceType') == 'track'
            and str(data.get('resourceTrackId', '')).isdecimal()
            and type(data.get('playingState')) is int
            and data['playingState'] in (1, 2)
        ):
            result['transport'] = (str(data['resourceTrackId']), data['playingState'] == 2)
            current = data.get('curPlaying') or {}
            if (
                'mode' in result
                and data.get('isPlayingVideo') is False
                and isinstance(current, dict)
                and current.get('resourceType') == 'track'
                and str(current.get('resourceId')) == str(current.get('trackId')) == result['transport'][0]
            ):
                result['navigation'] = (result['mode'], *result['transport'])
            duration = data.get('resourceDuration')
            if (
                data['playingState'] == 1
                and not data.get('isPlayingVideo')
                and type(duration) in (int, float)
                and 0 < duration <= 86400
            ):
                result['pausedTrack'] = (result['transport'][0], duration)
    return result


def read(name):
    try:
        settings = read_settings()
        if name == 'modeInfo' and 'mode' in settings:
            return settings['mode'], settings.get('canAdvance', False)
        if name == 'volumeInfo' and 'volume' in settings:
            return settings['volume'], settings.get('restoreVolume')
        return settings.get(name)
    except (OSError, ValueError, TypeError, AttributeError, OverflowError, RecursionError, sqlite3.Error):
        return None


VOLUME_STEPS = {'quieter': -STEP, 'louder': STEP, 'fine-down': -3, 'fine-up': 3}


def volume_plan(current, desired, restore=None):
    """从网易云最近一次原生读数出发，只允许已验证的菜单、音量条和静音动作。"""
    if type(current) is not int or type(desired) is not int or not 0 <= current <= 100 or not 0 <= desired <= 100:
        raise ValueError
    if desired == current:
        return ()
    if desired == 0:
        return ('mute',)
    if current == 0 and desired == restore:
        return ('unmute',)
    delta = desired - current
    if desired == 100 or delta % STEP == 0:
        return ('louder' if delta > 0 else 'quieter',) * ((abs(delta) + STEP - 1) // STEP)

    # 5 和 3 可以组合到任意整数。优先不越过两端，其次减少动作次数。
    # 小范围调整偶尔需要反向一档。始终避开中途静音，限制瞬时峰值。
    low, high = sorted((current, desired))
    for floor, ceiling in (
        (max(1, low), high),
        (max(1, low - 2), min(100, high + 2)),
        (max(1, low - 6), min(100, max(8, high + 2))),
    ):
        seen = {current}
        pending = deque([(current, ())])
        while pending:
            value, plan = pending.popleft()
            for command, change in VOLUME_STEPS.items():
                next_value = value + change
                if not floor <= next_value <= ceiling or next_value in seen:
                    continue
                steps = plan + (command,)
                if next_value == desired:
                    return steps
                seen.add(next_value)
                pending.append((next_value, steps))
    raise ValueError
