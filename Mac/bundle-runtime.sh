#!/bin/sh
set -eu

temp=$1
runtime=$2
shift 2
archives="$PWD/build/dependencies"
mkdir -p "$archives" "$runtime/media"

# 只缓存通过 SHA-256 校验的下载，构建中断后可以重试。
fetch() {
    name=$1
    url=$2
    digest=$3
    archive="$archives/$name"
    if ! echo "$digest  $archive" | shasum -a 256 -c --status 2>/dev/null; then
        curl --fail --location --retry 3 --output "$temp/$name" "$url"
        echo "$digest  $temp/$name" | shasum -a 256 -c
        mv -f "$temp/$name" "$archive"
    fi
}

media_commit=b80ad0489268cdd9cc47b00410e133e5efcec49b
adapter_commit=ca788dc4375c50433e64c7891a8002eda2018a3d
media_src="$temp/media-control"
mkdir -p "$media_src/mediaremote-adapter"
fetch "media-control-$media_commit.tar.gz" "https://codeload.github.com/ungive/media-control/tar.gz/$media_commit" \
    0059cb98c79149995a590025d4f038f0fd79887bcd160faf88dac5da3c5dc2af
tar -xzf "$archive" --strip-components 1 -C "$media_src"
fetch "mediaremote-adapter-$adapter_commit.tar.gz" "https://codeload.github.com/ungive/mediaremote-adapter/tar.gz/$adapter_commit" \
    bccf5d8b06592c55385f804e9a55b36d45feffdc801f7e4733f40a9e571d3e26
tar -xzf "$archive" --strip-components 1 -C "$media_src/mediaremote-adapter"
cmake -S "$media_src" -B "$temp/media-build" -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_OBJC_COMPILER="$(xcrun --sdk macosx --find clang)" -DCMAKE_OSX_DEPLOYMENT_TARGET=12.0
cmake --build "$temp/media-build" --parallel
cmake --install "$temp/media-build" --prefix "$runtime/media"
cp Mac/MediaReader.pl "$runtime/media/bin/"
cp "$media_src/mediaremote-adapter/LICENSE" "$runtime/media/LICENSE"

for arch do
    case "$arch" in
        arm64) platform=aarch64; digest=296f0903cccda15a5c9d3d8393cd2204718aeffd9b095a00f812d75c7b1c0967 ;;
        x86_64) platform=x86_64; digest=bb16e167ec9e38368118ce3e43ba2c7852fea2cdba16e1852555a8997747f78a ;;
        *) echo "不支持的 Mac 架构：$arch" >&2; exit 1 ;;
    esac
    name="cpython-3.13.18+20261124-$platform-apple-darwin-install_only_stripped.tar.gz"
    fetch "$name" "https://github.com/astral-sh/python-build-standalone/releases/download/20261124/$name" "$digest"
    mkdir -p "$runtime/python-$arch"
    tar -xzf "$archive" --strip-components 1 -C "$runtime/python-$arch"
    lipo "$runtime/python-$arch/bin/python3.13" -verify_arch "$arch"
    lipo "$runtime/media/Frameworks/MediaRemoteAdapter.framework/MediaRemoteAdapter" -verify_arch "$arch"
done
