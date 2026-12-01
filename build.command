#!/bin/sh
set -eu
cd "$(dirname "$0")"
temp=$(mktemp -d "${TMPDIR:-/tmp}/grain-build.XXXXXX")
cache="${TMPDIR:-/tmp}/grain-swift-cache"
app="$PWD/build/LyricPhase.app"
mkdir -p build
case "${1:-}" in
    --portable) app="$temp/LyricPhase.app" ;;
    '') ;;
    *) echo "用法: ./build.command [--portable]" >&2; exit 2 ;;
esac
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources/Web" "$app/Contents/Resources/Bridge"
binary="$app/Contents/MacOS/LyricPhase"
if [ "${1:-}" = "--portable" ]; then
    swiftc -O -target arm64-apple-macos12.0 -module-cache-path "$cache" Mac/main.swift -o "$temp/arm64"
    swiftc -O -target x86_64-apple-macos14.0 -module-cache-path "$cache" Mac/main.swift -o "$temp/x86_64"
    lipo -create "$temp/arm64" "$temp/x86_64" -output "$binary"
else
    swiftc -O -module-cache-path "$cache" Mac/main.swift -o "$binary"
fi
cp Mac/Info.plist "$app/Contents/"
cp Web/* "$app/Contents/Resources/Web/"
cp .python-version "$app/Contents/Resources/"
cp Bridge/*.py Bridge/start.sh "$app/Contents/Resources/Bridge/"
if [ "${1:-}" = "--portable" ]; then
    plutil -insert LSMinimumSystemVersionByArchitecture -json '{"arm64":"12.0","x86_64":"14.0"}' "$app/Contents/Info.plist"
fi
codesign --force --sign - "$app"
codesign --verify --strict "$app"
if [ "${1:-}" = "--portable" ]; then
    ditto -c -k --keepParent "$app" "$PWD/build/LyricPhase-Mac.zip"
    echo "$PWD/build/LyricPhase-Mac.zip"
else
    echo "$app"
fi
