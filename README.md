# LyricPhase

我有一台闲置的 iPad mini 2，想把它放在桌上当作专用歌词屏。这样，用 Mac 听 QQ 音乐时，抬眼就能看歌词，伸手就能切歌。于是有了 LyricPhase。

音乐仍由 Mac 播放。iPad 用 Safari 显示歌名、歌手、专辑封面和逐行同步的歌词，轻点即可播放、暂停或切换上一首、下一首。遥控页针对 iOS 10.3.3 设计。

## 在 Mac 上启动

使用中文版 QQ 音乐（开发时验证的版本为 11.11.1）。从源码构建需要 Xcode 命令行工具。Mac 端服务使用 uv 管理的 Python 3.13，仅依赖 Python 标准库。首次安装命令行工具可运行 `xcode-select --install`。

在项目根目录运行以下命令。uv 会读取仓库中的 `.python-version` 安装对应版本。

```sh
brew install uv media-control
uv python install
./build.command
open build/LyricPhase.app
```

点开 Mac 菜单栏的「♫ LyricPhase」，选择「授权播放控制」，在系统设置的「隐私与安全性 → 辅助功能」中启用 LyricPhase。日常使用直接打开构建好的应用即可。

## 连接 iPad

1. 让 iPad 和 Mac 接入同一个可信局域网，在 Mac 上用 QQ 音乐播放一首歌。
2. 在 iPad 的 Safari 中打开 LyricPhase 菜单列出的地址，输入同一菜单中的六位配对码。设备名地址打不开时，可使用菜单中的 IP 地址。
3. 配对后即可查看歌词和控制播放。想从主屏幕直接打开，可在 Safari 分享菜单中选择「添加到主屏幕」。

要在另一台 Mac 上使用，可运行 `./build.command --portable` 生成双架构分发包 `build/LyricPhase-Mac.zip`。在目标 Mac 上运行 `brew install uv media-control` 和 `uv python install 3.13`。应用启动时优先使用本机已安装的 uv 管理版 Python 3.13，找不到时回退到原有的系统 Python 3.9 或更高版本。
