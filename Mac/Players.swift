import AppKit
import ApplicationServices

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

    var adapter: PlayerControls? {
        switch self {
        case .auto: return nil
        case .qq: return QQControls()
        case .netease: return NeteaseControls()
        }
    }
}

protocol PlayerControls {
    func run(_ command: String, in app: NSRunningApplication, isCurrent: () -> Bool) -> String
}

final class PlayerSelection {
    private struct Target {
        let platform: PlayerPreference
        let app: NSRunningApplication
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
        let next = order.lazy.compactMap { platform -> Target? in
            guard let id = platform.bundleIdentifier,
                  let app = NSRunningApplication.runningApplications(withBundleIdentifier: id)
                    .first(where: { !$0.isTerminated }) else { return nil }
            return Target(platform: platform, app: app)
        }.first
        if current?.platform != next?.platform || current?.app.processIdentifier != next?.app.processIdentifier
            || current?.app.launchDate != next?.app.launchDate {
            generation = UUID().uuidString.lowercased()
        }
        current = next
    }

    func respond(to request: String) -> String {
        lock.lock()
        updateTarget()
        let target = current
        let version = generation
        lock.unlock()
        if request == "target" { return version + " " + (target?.platform.rawValue ?? "waiting") }
        let fields = request.split(separator: " ", maxSplits: 1)
        guard fields.count == 2, fields[0] == version else { return "Mac 上的播放器已切换，请重试" }
        guard let target = target, !target.app.isTerminated, let adapter = target.platform.adapter
        else { return "请先在 Mac 打开选中的播放器" }
        return adapter.run(String(fields[1]), in: target.app) {
            self.lock.lock()
            defer { self.lock.unlock() }
            self.updateTarget()
            return self.generation == version
        }
    }
}

private let qqID = PlayerPreference.qq.bundleIdentifier!

func attribute(_ element: AXUIElement, _ key: String) -> CFTypeRef? {
    var value: CFTypeRef?
    return AXUIElementCopyAttributeValue(element, key as CFString, &value) == .success ? value : nil
}

// 后台播放器也可响应。始终传入本机来源和选中播放器的 bundle ID。
private let mediaRemote = dlopen("/System/Library/PrivateFrameworks/MediaRemote.framework/MediaRemote", RTLD_LAZY)
func seekMusic(to seconds: Double, app: NSRunningApplication, label: String) -> String {
    typealias Completion = @convention(block) (UInt32, NSArray?) -> Void
    typealias Send = @convention(c) (UInt32, NSDictionary, AnyObject, NSString, UInt32, DispatchQueue, @escaping Completion) -> Bool
    typealias LocalOrigin = @convention(c) () -> Unmanaged<AnyObject>?
    guard !app.isTerminated, let bundle = app.bundleIdentifier, let framework = mediaRemote,
          let sendSymbol = dlsym(framework, "MRMediaRemoteSendCommandToApp"),
          let originSymbol = dlsym(framework, "MRMediaRemoteGetLocalOrigin"),
          let positionSymbol = dlsym(framework, "kMRMediaRemoteOptionPlaybackPosition"),
          let origin = unsafeBitCast(originSymbol, to: LocalOrigin.self)()?.takeUnretainedValue()
    else { return "当前 macOS 无法定向调整\(label)进度" }
    let key = positionSymbol.assumingMemoryBound(to: NSString.self).pointee
    let done = DispatchSemaphore(value: 0)
    var accepted = false
    let send = unsafeBitCast(sendSymbol, to: Send.self)
    guard send(24, [key: seconds], origin, bundle as NSString, 0, .global(), { error, statuses in
        accepted = error == 0 && (statuses as? [NSNumber] ?? []).allSatisfy { $0.intValue == 0 }
        done.signal()
    }) else { return "\(label)未接受进度调整" }
    guard done.wait(timeout: .now() + 3) == .success else { return "\(label)未确认进度调整" }
    return accepted ? "ok" : "\(label)未接受进度调整"
}

private func qqVolume() -> Int? {
    CFPreferencesAppSynchronize(qqID as CFString)
    guard let number = CFPreferencesCopyAppValue("volume" as CFString, qqID as CFString) as? NSNumber,
          (0.0...1.0).contains(number.doubleValue) else { return nil }
    return Int((number.doubleValue * 100).rounded())
}

private func setQQVolume(_ target: Int, from start: Int, using item: AXUIElement) -> String {
    var current = start
    // 此版 QQ 音乐的菜单每档 10 个百分点，手动拖过的音量可能从 59% 等中间值起步。
    var step = 10
    let direction = target > start ? 1 : -1
    let deadline = ProcessInfo.processInfo.systemUptime + 3.5
    while direction * (target - current) > 0 && ProcessInfo.processInfo.systemUptime < deadline {
        let distance = abs(target - current)
        let nextDistance = min(step, direction > 0 ? 100 - current : current)
        if distance * 2 < nextDistance { break }
        guard AXUIElementPerformAction(item, "AXPress" as CFString) == .success else { return "QQ 音乐未执行音量调整" }
        // 菜单按档位调节。每次等播放器上报新值，避免重复发指令。
        let waitUntil = min(deadline, ProcessInfo.processInfo.systemUptime + 0.7)
        var next = current
        repeat {
            Thread.sleep(forTimeInterval: 0.025)
            guard let value = qqVolume() else { return "无法读取 QQ 音乐音量" }
            next = value
        } while next == current && ProcessInfo.processInfo.systemUptime < waitUntil
        guard direction * (next - current) > 0 else { return "QQ 音乐未确认音量调整" }
        step = abs(next - current)
        current = next
    }
    if ProcessInfo.processInfo.systemUptime >= deadline && direction * (target - current) > 0 {
        return "QQ 音乐音量调整超时"
    }
    return String(current)
}

func children(_ element: AXUIElement) -> [AXUIElement] {
    return attribute(element,"AXChildren") as? [AXUIElement] ?? []
}

private func playbackMode(in menu: AXUIElement, advance: Bool) -> String {
    let modes = [("order", ["顺序播放","Sequential Play","Play in Order"]),
                 ("single", ["单曲循环","Repeat One","Repeat Song"]),
                 ("shuffle", ["随机播放","Shuffle","Shuffle Play"])]
    let entries = children(menu).flatMap(children)
    let choices = modes.compactMap { (name, labels) -> (String, AXUIElement)? in
        guard let item = entries.first(where: { labels.contains(attribute($0, "AXTitle") as? String ?? "") })
        else { return nil }
        return (name, item)
    }
    func selected() -> Int? {
        return choices.firstIndex { !(attribute($0.1, "AXMenuItemMarkChar") as? String ?? "").isEmpty }
    }
    guard let index = selected() else { return "无法读取 QQ 音乐当前播放模式" }
    if !advance { return choices[index].0 }
    let next = (index + 1) % choices.count
    guard next != index, AXUIElementPerformAction(choices[next].1, "AXPress" as CFString) == .success
    else { return "QQ 音乐未切换播放模式" }
    return choices[next].0
}

private func playQueueSong(_ id: Int64, in app: NSRunningApplication) -> String {
    guard !app.isTerminated, let bundle = app.bundleURL,
          let url = URL(string: "qqmusicmac://cmd_count==1&&cmd_0==playsong&&id_0==\(id)")
    else { return "QQ 音乐暂时无法接收静默点歌指令" }

    // 只把播放链接交给已运行的 QQ 音乐，后台服务会核对实际播放结果。
    let configuration = NSWorkspace.OpenConfiguration()
    configuration.activates = false
    configuration.addsToRecentItems = false
    configuration.promptsUserIfNeeded = false
    let pid = app.processIdentifier
    let delivered = DispatchSemaphore(value: 0)
    NSWorkspace.shared.open([url], withApplicationAt: bundle, configuration: configuration) { target, error in
        if error == nil && target?.processIdentifier == pid { delivered.signal() }
    }
    return delivered.wait(timeout: .now() + 2) == .success ? "ok" : "QQ 音乐未接收静默点歌指令"
}

struct QQControls: PlayerControls {
    func run(_ command: String, in app: NSRunningApplication, isCurrent: () -> Bool) -> String {
        if command.hasPrefix("queue-play ") {
            guard let songID = Int64(command.dropFirst(11)), songID > 0 else { return "歌曲编号无效" }
            return playQueueSong(songID, in: app)
        }
        guard AXIsProcessTrusted() else { return "在 Mac 菜单中点击「授权播放控制」" }
        var action = command
        var volumeChange: (target: Int, start: Int)?
        if command == "volume" || command.hasPrefix("volume ") {
            guard let level = qqVolume() else { return "无法读取 QQ 音乐音量" }
            if command == "volume" { return String(level) }
            guard let target = Int(command.dropFirst(7)), (0...100).contains(target) else { return "音量无效" }
            if target == level { return String(level) }
            action = target > level ? "louder" : "quieter"
            volumeChange = (target, level)
        }
        if command.hasPrefix("seek "), let seconds = Double(command.dropFirst(5)), seconds.isFinite, seconds >= 0 {
            return seekMusic(to: seconds, app: app, label: "QQ 音乐")
        }
        let element = AXUIElementCreateApplication(app.processIdentifier)
        AXUIElementSetMessagingTimeout(element, 2)
        let isMode = command == "mode" || command == "mode-next"
        let labels = ["mode":["播放模式","Play Mode","Playback Mode"],
                      "louder":["音量加","Volume Up","Increase Volume"], "quieter":["音量减","Volume Down","Decrease Volume"],
                      "next":["下一首","Next","Next Track"], "previous":["上一首","Previous","Previous Track"],
                      "play":["播放","继续播放","Play","Resume"], "pause":["暂停","Pause"]]
        guard let wanted = labels[isMode ? "mode" : action], let raw = attribute(element,"AXMenuBar") else { return "无法读取 QQ 音乐菜单" }
        for top in children(raw as! AXUIElement) {
            guard ["播放控制","Playback","Controls"].contains(attribute(top,"AXTitle") as? String ?? "") else { continue }
            let items = children(top).flatMap(children)
            for item in items where wanted.contains(attribute(item,"AXTitle") as? String ?? "") {
                if isMode { return playbackMode(in: item, advance: command == "mode-next") }
                if let change = volumeChange { return setQQVolume(change.target, from: change.start, using: item) }
                return AXUIElementPerformAction(item,"AXPress" as CFString) == .success ? "ok" : "QQ 音乐未执行该操作"
            }
            if let opposite = ["play":"pause", "pause":"play"][command], let names = labels[opposite],
               items.contains(where: { names.contains(attribute($0,"AXTitle") as? String ?? "") }) { return "ok" }
        }
        return "当前版本的 QQ 音乐未提供对应菜单"
    }
}
