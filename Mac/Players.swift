import AppKit

enum PlayerPreference: String, CaseIterable {
    case auto, qq, netease

    var title: String {
        switch self {
        case .auto: return "自动"
        case .qq: return "QQ 音乐"
        case .netease: return "网易云音乐"
        }
    }

    var bundleIdentifier: String? {
        switch self {
        case .auto: return nil
        case .qq: return "com.tencent.QQMusicMac"
        case .netease: return "com.netease.163music"
        }
    }
}

final class PlayerSelection {
    private struct Target {
        let platform: PlayerPreference
        let app: NSRunningApplication
    }

    private let runningApps: (String) -> [NSRunningApplication]
    private let confirmNetease: (NSRunningApplication) -> Bool
    init(runningApps: @escaping (String) -> [NSRunningApplication] = {
        NSRunningApplication.runningApplications(withBundleIdentifier: $0)
    }, confirmNetease: @escaping (NSRunningApplication) -> Bool = { prior in
        guard !prior.isTerminated, prior.processIdentifier > 0,
              let live = NSRunningApplication(processIdentifier: prior.processIdentifier) else { return false }
        return live == prior && !live.isTerminated && live.bundleIdentifier == PlayerPreference.netease.bundleIdentifier
    }) {
        self.runningApps = runningApps
        self.confirmNetease = confirmNetease
    }

    private let lock = NSLock()
    private var preference = UserDefaults.standard.string(forKey: "playerPreference")
        .flatMap(PlayerPreference.init(rawValue:)) ?? .auto
    private var current: Target?
    private var generation = UUID().uuidString.lowercased()

    var configured: PlayerPreference {
        lock.lock()
        defer { lock.unlock() }
        return preference
    }

    func configure(_ value: PlayerPreference) {
        lock.lock()
        defer { lock.unlock() }
        preference = value
        UserDefaults.standard.set(value.rawValue, forKey: "playerPreference")
        updateTarget()
    }

    func refresh() {
        lock.lock()
        defer { lock.unlock() }
        updateTarget()
    }

    private func updateTarget() {
        let order: [PlayerPreference] = preference == .auto ? [.qq, .netease] : [preference]
        var next: Target?
        for platform in order {
            guard let id = platform.bundleIdentifier else { continue }
            if let app = runningApps(id).first(where: { !$0.isTerminated }) {
                next = Target(platform: platform, app: app)
                break
            }
            // 按包名枚举偶尔会漏掉仍在运行的网易云。只在按进程号重新核对为同一
            // 应用实例时保留目标。切换平台、进程退出或重启仍立即使旧请求失效。
            if platform == .netease, let prior = current, prior.platform == .netease,
               confirmNetease(prior.app) {
                next = prior
                break
            }
        }
        // NSRunningApplication 按应用实例比较，避免依赖可选的启动时间或可复用的 PID。
        if current?.platform != next?.platform || current?.app != next?.app {
            silence = nil
            generation = UUID().uuidString.lowercased()
        }
        current = next
    }

    // Bridge 断开或失去响应时也要恢复声音。正常结束由 finally 主动释放。
    private var silence: NeteaseSilence?

    private func expireSilence(_ current: NeteaseSilence) {
        DispatchQueue.global().asyncAfter(deadline: current.deadline) { [weak self, weak current] in
            guard let self = self, let current = current else { return }
            self.lock.lock()
            defer { self.lock.unlock() }
            guard self.silence === current else { return }
            if current.deadline > .now() {
                self.expireSilence(current)
            } else {
                self.silence = nil
            }
        }
    }

    private func quietCommand(_ name: String, in app: NSRunningApplication) -> String {
        let parts = name.split(separator: " ")
        guard parts.count == 2, parts[1].count == 16, parts[1].allSatisfy({ $0.isHexDigit }) else {
            return "网易云定位标识无效"
        }
        let identifier = String(parts[1])
        if parts[0] == "silence" {
            guard silence == nil, let session = NeteaseSilence(app, identifier: identifier) else {
                return "无法单独静音网易云，请在 Mac 保留播放列表后重试"
            }
            silence = session
            expireSilence(session)
            return "ok"
        }
        guard let session = silence, session.identifier == identifier else { return "网易云定位已结束" }
        if parts[0] == "release" {
            guard session.release() else { return "网易云临时静音未能解除，请退出助手" }
            silence = nil
            return "ok"
        }
        return "无效的定位操作"
    }

    func respond(to request: String) -> String {
        let fields = request.split(separator: " ", maxSplits: 1)
        if fields.count == 2, fields[1].hasPrefix("netease-") {
            let name = String(fields[1].dropFirst(8))
            func withNetease<T>(_ body: (NSRunningApplication) -> T) -> T? {
                lock.lock()
                defer { lock.unlock() }
                updateTarget()
                guard generation == fields[0], let target = current, target.platform == .netease,
                      target.app.bundleIdentifier == PlayerPreference.netease.bundleIdentifier,
                      !target.app.isTerminated else { return nil }
                return body(target.app)
            }
            let stale = "Mac 上的播放器已切换，请重试"
            guard let app = withNetease({ $0 }) else { return stale }
            guard let url = app.bundleURL, let bundle = Bundle(url: url),
                  bundle.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String == "3.0.15",
                  bundle.object(forInfoDictionaryKey: "CFBundleVersion") as? String == "2556" else {
                return "暂未适配此版本的网易云音乐"
            }
            if name == "settings" { return "ok" }
            if name == "session" { return String(app.processIdentifier) }
            if name == "navigation" {
                if #available(macOS 14.2, *) { return "quiet" }
                return AXIsProcessTrusted() ? "panel" : "unavailable"
            }
            if name.hasPrefix("silence ") || name.hasPrefix("release ") {
                return withNetease { self.quietCommand(name, in: $0) } ?? stale
            }
            if name.hasPrefix("rows ") || name.hasPrefix("direct ") {
                guard let queue = NeteaseQueue(app) else { return "unavailable" }
                let answer = queue.run(name) { action in
                    withNetease { current in current == app && action() } ?? false
                }
                return withNetease { _ in answer } ?? stale
            }
            guard let setting = NeteaseSetting(rawValue: name) else { return "无效的网易云设置" }
            let answer = setting.run(in: app) { action in
                withNetease { current in current == app && action() } ?? false
            }
            return withNetease { _ in answer } ?? stale
        }
        if fields.count == 2, let setting = QQSetting(String(fields[1])) {
            let version = String(fields[0])
            // 每次菜单投递前重新校验。回读、等待 QQ 更新时不占用播放器选择锁。
            func withQQ<T>(_ body: (NSRunningApplication) -> T) -> T? {
                lock.lock()
                defer { lock.unlock() }
                updateTarget()
                guard generation == version, let target = current, target.platform == .qq,
                      target.app.bundleIdentifier == PlayerPreference.qq.bundleIdentifier,
                      !target.app.isTerminated else { return nil }
                return body(target.app)
            }
            let stale = "Mac 上的播放器已切换，请重试"
            guard let app = withQQ({ $0 }) else { return stale }
            let answer = setting.run(in: app) { action in
                withQQ { _ in action() } ?? false
            }
            return withQQ { _ in answer } ?? stale
        }
        let reply = DispatchSemaphore(value: 0)
        var accepted = false
        func submit() -> String? {
            lock.lock()
            defer { lock.unlock() }
            updateTarget()
            if request == "target" { return generation + " " + (current?.platform.rawValue ?? "waiting") }
            let parts = request.split(separator: " ", maxSplits: 1)
            guard parts.count == 2, parts[0] == generation else { return "Mac 上的播放器已切换，请重试" }
            guard let target = current, !target.app.isTerminated else { return "播放器未运行" }
            var command = String(parts[1])
            if command.hasPrefix("quiet-step ") {
                let step = command.split(separator: " ")
                guard step.count == 3, target.platform == .netease, let session = silence,
                      step[1] == session.identifier, step[2] == "next" || step[2] == "previous",
                      session.matches(target.app) else { return "网易云静音状态已失效，已停止切歌" }
                session.deadline = .now() + 10
                command = String(step[2])
            }
            if command.hasPrefix("queue-play ") {
                guard target.platform == .qq, let id = Int64(command.dropFirst(11)), id > 0,
                      let bundle = target.app.bundleURL,
                      let url = URL(string: "qqmusicmac://cmd_count==1&&cmd_0==playsong&&id_0==\(id)") else { return "无法点播此队列行" }
                let config = NSWorkspace.OpenConfiguration()
                config.activates = false
                config.addsToRecentItems = false
                config.promptsUserIfNeeded = false
                let pid = target.app.processIdentifier
                NSWorkspace.shared.open([url], withApplicationAt: bundle, configuration: config) { app, error in
                    accepted = error == nil && app?.processIdentifier == pid
                    reply.signal()
                }
                return nil
            }
            // 在同一把锁内校验目标并投递，等待播放器回执时允许用户切换目标。
            return sendMediaCommand(command, to: target.app) { success in
                accepted = success
                reply.signal()
            } ? nil : "无法向选中的播放器发送此媒体指令"
        }
        if let error = submit() { return error }
        guard reply.wait(timeout: .now() + 3) == .success else { return "播放器响应超时" }
        return accepted ? "ok" : "播放器未接受媒体指令"
    }
}

private let mediaRemote = dlopen("/System/Library/PrivateFrameworks/MediaRemote.framework/MediaRemote", RTLD_LAZY)

private func sendMediaCommand(_ command: String, to app: NSRunningApplication, completion: @escaping (Bool) -> Void) -> Bool {
    typealias Callback = @convention(block) (UInt32, NSArray?) -> Void
    typealias Send = @convention(c) (UInt32, NSDictionary, AnyObject, NSString, UInt32, DispatchQueue, @escaping Callback) -> Bool
    typealias LocalOrigin = @convention(c) () -> Unmanaged<AnyObject>?
    guard !app.isTerminated, let bundle = app.bundleIdentifier, let framework = mediaRemote,
          let send = dlsym(framework, "MRMediaRemoteSendCommandToApp"),
          let originSymbol = dlsym(framework, "MRMediaRemoteGetLocalOrigin"),
          let origin = unsafeBitCast(originSymbol, to: LocalOrigin.self)()?.takeUnretainedValue() else { return false }
    let code: UInt32
    var options: [NSString: Any] = [:]
    switch command {
    case "play": code = 0
    case "pause": code = 1
    case "next": code = 4
    case "previous": code = 5
    default:
        guard command.hasPrefix("seek "), let seconds = Double(command.dropFirst(5)), seconds.isFinite, seconds >= 0,
              let symbol = dlsym(framework, "kMRMediaRemoteOptionPlaybackPosition") else { return false }
        code = 24
        options[symbol.assumingMemoryBound(to: NSString.self).pointee] = seconds
    }
    return unsafeBitCast(send, to: Send.self)(code, options as NSDictionary, origin, bundle as NSString, 0, .global()) { error, statuses in
        completion(error == 0 && (statuses as? [NSNumber] ?? []).allSatisfy { $0.intValue == 0 })
    }
}
