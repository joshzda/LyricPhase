# LyricPhase

我有一台闲置的 iPad mini 2，想把它放在桌上当作专用歌词屏。这样，用 Mac 听 QQ 音乐时，抬眼就能看歌词，伸手就能切歌。于是有了 LyricPhase。

音乐仍由 Mac 播放。iPad 用 Safari 显示歌名、歌手、专辑封面和逐行同步的歌词，轻点即可播放、暂停或切换上一首、下一首。遥控页针对 iOS 10.3.3 设计。

## 在 Mac 上启动

解压 `LyricPhase-Mac.zip`，将 `LyricPhase.app` 拖到「应用程序」并双击打开。应用自带 Python 和读取播放信息所需的组件。音乐由 Mac 上的中文版 QQ 音乐播放（开发时验证的版本为 11.11.1）。

点开 Mac 菜单栏中带两条短横线的音符图标，选择「授权播放控制」，在系统设置的「隐私与安全性 → 辅助功能」中启用 LyricPhase。日常使用直接打开构建好的应用即可。

## 连接 iPad

1. 让 iPad 和 Mac 接入同一个可信局域网，在 Mac 上用 QQ 音乐播放一首歌。
2. 在 iPad 的 Safari 中打开 LyricPhase 菜单列出的地址，输入同一菜单中的六位配对码。设备名地址打不开时，可使用菜单中的 IP 地址。
3. 配对后即可查看歌词和控制播放。想从主屏幕直接打开，可在 Safari 分享菜单中选择「添加到主屏幕」。
4. 歌词页默认保持常亮。如果旧版 Safari 等待触摸才能启用，轻点一下歌词即可。点设备名后的齿轮打开「设置」，可查看常亮状态或关闭开关。这台 iPad 会记住选择；切到后台或离开页面时恢复系统自动锁定。

## 从源码构建

构建机需要 Xcode 命令行工具和 CMake。首次在当前源码目录运行 `./Mac/setup-signing.command`。它会将已有的「LyricPhase Local Signing」身份保存为项目专用的加密 PKCS#12 文件；首次迁移时 macOS 可能要求确认一次。首次开发且没有该身份时，脚本会创建新证书。

项目签名文件位于 Git 忽略的 `.signing/identity/`。加密口令单独保存在当前用户的登录钥匙串里，条目名为 `com.local.grainplayer.signing-p12`。从已登录且登录钥匙串已解锁的会话构建时，脚本将口令通过管道交给项目使用的固定版本 rcodesign，最后由 macOS 验证签名。第一次构建会下载并校验该工具。

在项目根目录运行 `./build.command`，然后打开 `build/LyricPhase.app`。首次构建会下载并校验固定版本的 media-control 源码和 Python 3.13 运行时，后续构建复用本地缓存。

运行 `./build.command --portable` 可生成包含 Apple 芯片和 Intel 两种架构的分发包 `build/LyricPhase-Mac.zip`。

两种构建方式默认都使用同一个本地签名身份。首次从旧临时签名版本升级时，请在「隐私与安全性 → 辅助功能」中移除旧条目，再添加当前的 LyricPhase。之后，保留同一签名身份和应用标识符，macOS 即可在更新时识别已有授权。

如果要换机器继续发布更新，可将 `.signing/identity/local.p12` 安全转移，在新机器的登录钥匙串导入该身份，再运行项目的签名初始化脚本。导入口令可在原机器的「钥匙串访问」中按上述条目名和 `identity/account` 的账号查找。在其他机器上自行生成的同名证书属于不同身份。团队分发仍可通过 `LYRICPHASE_SIGN_IDENTITY` 指定已有的 Developer ID Application 证书。
