#!/bin/sh
# 使用模拟播放器和本机回环端口，不给正在运行的音乐客户端发送操作。
set -eu
cd "$(dirname "$0")/.."
uv run python -m py_compile Bridge/*.py
uv run python -m unittest discover -s Tests
perl -c Mac/MediaReader.pl
node --check Web/player.js

tmp=$(mktemp -d "${TMPDIR:-/tmp}/lyricphase-check.XXXXXXXX")
trap 'if [ -f "$tmp/selection" ]; then unlink "$tmp/selection"; fi; rmdir "$tmp"' EXIT
swiftc Mac/Players.swift Mac/QQSettings.swift Mac/Netease*.swift Tests/PlayerSelection/main.swift -o "$tmp/selection"
"$tmp/selection"
swift Tests/WebKitCheck.swift "$PWD/Tests" "$PWD" --offscreen
