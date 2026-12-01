# LyricPhase

把 iPad mini 2 放在桌上，查看 Mac 正在播放的 QQ 音乐、同步歌词和专辑封面，并可暂停、继续和切歌。网页针对 iOS 10.3.3 Safari，声音由 Mac 播放。

## 在 Mac 上启动

1. 使用中文界面的 QQ 音乐。开发验证使用 QQ 音乐 11.11.1。Mac 需要 Swift 命令行工具（包括系统 Python 3.9 或更高版本）和 Homebrew 提供的 `media-control`。可分别用 `xcode-select --install`、`brew install media-control` 安装。
2. 从源码构建时，在项目根目录双击 `build.command` 编译，然后打开生成的 `build/LyricPhase.app`。日常使用直接打开该应用即可。要在第二台 Mac 上使用，可运行 `./build.command --portable` 生成 `build/LyricPhase-Mac.zip`，复制过去后解压运行。该包支持 Apple 芯片 macOS 12 起、Intel macOS 14 起，同样需要 Python 3 和 media-control。若需要登录时启动，可将应用添加到系统设置的登录项。
3. 点击菜单栏「♫ LyricPhase → 授权播放控制」，在系统设置的「隐私与安全性 → 辅助功能」中启用 LyricPhase。Mac 如询问本地网络或入站连接权限，请允许。请保持助手运行，并在 QQ 音乐中打开歌单。
4. iPad 连到相同的可信局域网，在 Safari 打开菜单列出的地址，输入 Mac 上显示的六位配对码。通过 Safari 的分享菜单选择「添加到主屏幕」。独立启动后若再次出现配对页，重新输入配对码即可。两台 Mac 可分别添加并命名。
5. 连接困难时，尝试菜单中的局域网 IP 地址。Mac 睡眠期间，页面会显示失联，恢复连接后重新同步。页面与 Mac 通过局域网 HTTP 通信，歌词与备用封面由 Mac 通过 HTTPS 读取。

## 实现与维护

本地构建使用临时签名。更新后，如果网页能显示歌曲、控制时仍提示授权，macOS 可能保留了旧构建的授权记录。在「隐私与安全性 → 辅助功能」中用减号移除旧的「LyricPhase」，将实际启动的 `LyricPhase.app` 从 Finder 拖入列表并启用，然后回到遥控页重试。

- Swift 菜单栏应用通过辅助功能操作 QQ 音乐的播放菜单。Python 标准库服务监听 8765 端口，通过管道将限定的播放动作交给 Swift。
- 播放状态来自按应用标识查询的 media-control。播放队列归档用于匹配 QQ 曲目和专辑标识。歌词按曲目标识本地缓存。QQ 更新后，菜单标题、队列格式或歌词服务可能需要适配。
- 页面使用系统字体、静态颗粒纹理、Flexbox 和 XMLHttpRequest。歌词与封面按曲目加载，状态每秒校准，页面恢复时重新同步。
- 退出菜单栏助手会同时停止网页服务。重新运行生成新的配对码，历史已配对设备可继续使用。
