import AppKit
import ApplicationServices

// 仅允许 QQ 的两个设置使用菜单。没有通用菜单名、键盘或鼠标指令入口。
enum QQSetting {
    enum Mode: String, CaseIterable {
        case order, single, shuffle

        var titles: [String] {
            switch self {
            case .order: return ["顺序播放", "Sequential Play", "Play in Order"]
            case .single: return ["单曲循环", "Repeat One", "Repeat Song"]
            case .shuffle: return ["随机播放", "Shuffle", "Shuffle Play"]
            }
        }
    }

    case volume(Int?)
    case mode(Mode?)

    init?(_ command: String) {
        if command == "volume" { self = .volume(nil) }
        else if command == "mode" { self = .mode(nil) }
        else if command.hasPrefix("volume "), let value = Int(command.dropFirst(7)),
                (0...100).contains(value), command == "volume \(value)" { self = .volume(value) }
        else if command.hasPrefix("mode "), let value = Mode(rawValue: String(command.dropFirst(5))) {
            self = .mode(value)
        } else { return nil }
    }

    // QQ 11.11.1 从 volume 读取起点，菜单处理器加减 0.1 后写入播放引擎、滑块和偏好。
    // 尽量让临时起点低于目标。0...9% 只能由减音量菜单到达。
    static func volumePlan(_ target: Int) -> (base: Int, up: Bool)? {
        guard (0...100).contains(target) else { return nil }
        return target >= 10 ? (target - 10, true) : (target + 10, false)
    }

    func run(in app: NSRunningApplication, performIfCurrent: (() -> Bool) -> Bool) -> String {
        guard app.bundleIdentifier == PlayerPreference.qq.bundleIdentifier, !app.isTerminated else {
            return "QQ 音乐未运行"
        }
        guard AXIsProcessTrusted() else { return "请在 Mac 的 LyricPhase 菜单中授权 QQ 音量和播放模式" }
        if case .volume(nil) = self {
            return Self.volumePercent().map(String.init) ?? "无法读取 QQ 音乐音量"
        }
        let deadline = ProcessInfo.processInfo.systemUptime + 4
        let root = AXUIElementCreateApplication(app.processIdentifier)
        AXUIElementSetMessagingTimeout(root, 0.5)
        guard let bar = attribute(root, "AXMenuBar"), CFGetTypeID(bar) == AXUIElementGetTypeID() else {
            return "无法读取 QQ 音乐菜单"
        }
        let headers = children(bar as! AXUIElement)
        guard let playback = item(headers, ["播放控制", "Playback", "Controls"], role: "AXMenuBarItem") else {
            return "未找到 QQ 播放控制菜单"
        }
        let items = menuItems(playback)
        // 只向当前 QQ 进程的叶子菜单项发送 AXPress。绝不展开父菜单。
        func press(_ leaf: AXUIElement, prepare: @escaping () -> Bool = { true }) -> Bool {
            var pid: pid_t = 0
            guard AXUIElementGetPid(leaf, &pid) == .success, pid == app.processIdentifier,
                  attribute(leaf, "AXRole") as? String == "AXMenuItem",
                  attribute(leaf, "AXEnabled") as? Bool == true,
                  !headers.contains(where: { attribute($0, "AXSelected") as? Bool == true }) else { return false }
            var count: CFIndex = 0
            let status = AXUIElementGetAttributeValueCount(leaf, "AXChildren" as CFString, &count)
            guard (status == .success && count == 0) || status == .noValue || status == .attributeUnsupported else { return false }
            guard ProcessInfo.processInfo.systemUptime < deadline else { return false }
            return performIfCurrent { prepare() && AXUIElementPerformAction(leaf, kAXPressAction as CFString) == .success }
        }
        switch self {
        case .mode(let desired):
            guard let submenu = item(items, ["播放模式", "Play Mode", "Playback Mode"]) else {
                return "无法读取 QQ 播放模式"
            }
            func choices() -> [(Mode, AXUIElement)] {
                let entries = menuItems(submenu)
                return Mode.allCases.compactMap { mode in item(entries, mode.titles).map { (mode, $0) } }
            }
            func selected(_ values: [(Mode, AXUIElement)]) -> Mode? {
                let marked = values.filter { !(attribute($0.1, "AXMenuItemMarkChar") as? String ?? "").isEmpty }
                return marked.count == 1 ? marked.first?.0 : nil
            }
            let initial = choices()
            guard let current = selected(initial) else { return "无法确认 QQ 当前播放模式" }
            guard let desired = desired, desired != current else { return current.rawValue }
            guard let leaf = initial.first(where: { $0.0 == desired })?.1, press(leaf) else {
                return "QQ 未执行播放模式切换"
            }
            // QQ 连续切换模式可能延迟更新。等待由 Bridge 完成，不占住 Mac 指令队列。
            return selected(initial) == desired ? desired.rawValue : "pending"
        case .volume(let desired):
            guard let original = Self.volumeValue() else { return "无法读取 QQ 音乐音量" }
            let current = Self.percent(original)
            guard let desired = desired, desired != current else { return String(current) }
            guard let plan = Self.volumePlan(desired) else { return "音量无效" }
            let titles = plan.up ? ["音量加", "Volume Up", "Increase Volume"] : ["音量减", "Volume Down", "Decrease Volume"]
            guard let leaf = item(items, titles) else { return "未找到 QQ 音量菜单项" }
            let base = NSNumber(value: Float(plan.base) / 100)
            var staged = false
            // 菜单校验完成且目标仍匹配后才可暂写。中途失败时不覆盖用户在 QQ 的新调整。
            defer {
                if staged && Self.volumeValue() == base { _ = Self.writeVolume(original) }
            }
            let sent = press(leaf) {
                guard Self.volumeValue() == original else { return false }
                if current == plan.base { return true }
                staged = true
                return Self.writeVolume(base) && Self.volumeValue() == base
            }
            guard sent else { return "QQ 未执行音量调整" }
            let until = min(deadline, ProcessInfo.processInfo.systemUptime + 0.8)
            repeat {
                if let level = Self.volumePercent() {
                    if level == desired { return String(level) }
                    if level != plan.base { break }
                }
                Thread.sleep(forTimeInterval: 0.008)
            } while !app.isTerminated && ProcessInfo.processInfo.systemUptime < until
            return "QQ 未确认目标音量"
        }
    }

    private static let domain = PlayerPreference.qq.bundleIdentifier! as CFString
    private static let key = "volume" as CFString

    private static func volumeValue() -> NSNumber? {
        guard CFPreferencesSynchronize(domain, kCFPreferencesCurrentUser, kCFPreferencesAnyHost),
              let value = CFPreferencesCopyValue(key, domain, kCFPreferencesCurrentUser, kCFPreferencesAnyHost) as? NSNumber,
              (0...1).contains(value.doubleValue) else { return nil }
        return value
    }

    private static func writeVolume(_ value: NSNumber) -> Bool {
        CFPreferencesSetValue(key, value, domain, kCFPreferencesCurrentUser, kCFPreferencesAnyHost)
        return CFPreferencesSynchronize(domain, kCFPreferencesCurrentUser, kCFPreferencesAnyHost)
    }

    private static func percent(_ value: NSNumber) -> Int {
        Int((value.doubleValue * 100).rounded())
    }

    private static func volumePercent() -> Int? {
        volumeValue().map(percent)
    }

    private func attribute(_ e: AXUIElement, _ key: String) -> CFTypeRef? {
        var value: CFTypeRef?
        return AXUIElementCopyAttributeValue(e, key as CFString, &value) == .success ? value : nil
    }

    private func children(_ e: AXUIElement) -> [AXUIElement] {
        attribute(e, "AXChildren") as? [AXUIElement] ?? []
    }

    private func menuItems(_ parent: AXUIElement) -> [AXUIElement] {
        children(parent).filter { attribute($0, "AXRole") as? String == "AXMenu" }.flatMap(children)
    }

    private func item(_ entries: [AXUIElement], _ titles: [String], role: String = "AXMenuItem") -> AXUIElement? {
        let matches = entries.filter {
            titles.contains(attribute($0, "AXTitle") as? String ?? "") && attribute($0, "AXRole") as? String == role
        }
        return matches.count == 1 ? matches.first : nil
    }
}
