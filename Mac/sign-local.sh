#!/bin/sh
set -eu
app=$1
temp=$2
identity="$PWD/.signing/identity"
case "$(uname -m)" in
    arm64) arch=aarch64; digest=d1a532150adaf90048260d76359261aa716abafc45c53c5dc18845029184334a ;;
    x86_64) arch=x86_64; digest=14ef11bedd51a8d95eafd767939ae96d5900e5a61511bef75bb21db6e7c74140 ;;
    *) echo "不支持的构建机架构。" >&2; exit 1 ;;
esac
tool="apple-codesign-0.29.0-$arch-apple-darwin"
archive="$PWD/build/dependencies/$tool.tar.gz"
if ! echo "$digest  $archive" | shasum -a 256 -c --status 2>/dev/null; then
    curl --fail --location --retry 3 -o "$temp/$tool.tar.gz" \
        "https://github.com/indygreg/apple-platform-rs/releases/download/apple-codesign%2F0.29.0/$tool.tar.gz"
    echo "$digest  $temp/$tool.tar.gz" | shasum -a 256 -c
    mv "$temp/$tool.tar.gz" "$archive"
fi
tar -xzf "$archive" -C "$temp" "$tool/rcodesign"
fingerprint=$(cat "$identity/fingerprint")
bundle_id=$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$app/Contents/Info.plist")
requirement="identifier \"$bundle_id\" and certificate leaf = H\"$fingerprint\""
csreq -r "=$requirement" -b "$temp/requirement"
# 由系统工具生成资源清单，再将主程序与清单一起签为原有身份。
codesign --force --sign - "$app"
security find-generic-password -s com.local.grainplayer.signing-p12 -a "$(cat "$identity/account")" -w |
    "$temp/$tool/rcodesign" sign --timestamp-url none --p12-file "$identity/local.p12" \
        --p12-password-file /dev/stdin --binary-identifier "$bundle_id" \
        --info-plist-file "$app/Contents/Info.plist" \
        --code-resources-file "$app/Contents/_CodeSignature/CodeResources" \
        --code-requirements-file "$temp/requirement" "$app/Contents/MacOS/LyricPhase"
codesign --verify --strict --all-architectures -R="$requirement" "$app"
