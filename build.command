#!/bin/sh
set -eu
cd "$(dirname "$0")"
cache="${TMPDIR:-/tmp}/grain-swift-cache"
mkdir -p build
case "${1:-}" in
    --portable|'') ;;
    *) echo "用法: ./build.command [--portable]" >&2; exit 2 ;;
esac
command -v cmake >/dev/null || { echo "源码构建需要 CMake，请先安装 CMake。" >&2; exit 1; }
identity=${LYRICPHASE_SIGN_IDENTITY:-LyricPhase Local Signing}
if [ "$identity" = "-" ]; then
    echo "LyricPhase 更新需要固定的代码签名身份。" >&2
    exit 1
fi
if [ -z "${LYRICPHASE_SIGN_IDENTITY:-}" ] && [ ! -s .signing/identity/local.p12 ]; then
    echo "请先运行 ./Mac/setup-signing.command 配置项目签名身份。" >&2; exit 1
fi
temp=$(mktemp -d "$PWD/build/.lyricphase.XXXXXX")
trap 'rm -rf "$temp"' EXIT
app="$temp/LyricPhase.app"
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
cp Mac/LyricPhase.icns Mac/LyricPhase.svg "$app/Contents/Resources/"
cp Web/* "$app/Contents/Resources/Web/"
cp Bridge/*.py "$app/Contents/Resources/Bridge/"
if [ "${1:-}" = "--portable" ]; then
    plutil -insert LSMinimumSystemVersionByArchitecture -json '{"arm64":"12.0","x86_64":"14.0"}' "$app/Contents/Info.plist"
    sh Mac/bundle-runtime.sh "$temp" "$app/Contents/Resources/Runtime" arm64 x86_64
else
    sh Mac/bundle-runtime.sh "$temp" "$app/Contents/Resources/Runtime" "$(uname -m)"
fi
if [ -n "${LYRICPHASE_SIGN_IDENTITY:-}" ]; then
    codesign --force --sign "$identity" "$app"
else
    sh Mac/sign-local.sh "$app" "$temp"
fi
codesign --verify --strict "$app"
if [ "${1:-}" = "--portable" ]; then
    ditto -c -k --keepParent "$app" "$temp/LyricPhase-Mac.zip"
    mv -f "$temp/LyricPhase-Mac.zip" build/
    echo "$PWD/build/LyricPhase-Mac.zip"
else
    if [ -d build/LyricPhase.app ]; then mv build/LyricPhase.app "$temp/previous.app"; fi
    if ! mv "$app" build/; then
        if [ -d "$temp/previous.app" ]; then mv "$temp/previous.app" build/LyricPhase.app; fi
        exit 1
    fi
    echo "$PWD/build/LyricPhase.app"
fi
