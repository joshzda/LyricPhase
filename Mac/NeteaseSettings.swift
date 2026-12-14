import AppKit
import ApplicationServices

// 3.0.15 的模式菜单会继续执行切换全屏。模式和静音只认播放栏的独立按钮。
enum NeteaseSetting: String, CaseIterable {
    case quieter, louder, mute, unmute
    case checkRail = "check-rail", fineDown = "fine-down", fineUp = "fine-up"
    case fromOrder = "advance-order", fromCycle = "advance-cycle"
    case fromSingle = "advance-single", fromShuffle = "advance-shuffle"

    var barTitle: String? {
        switch self {
        case .fromOrder: return "order"
        case .fromCycle: return "loop"
        case .fromSingle: return "singleloop"
        case .fromShuffle: return "shuffle"
        case .mute: return "volume"
        case .unmute: return "mute"
        case .checkRail, .fineDown, .fineUp: return "音量调节"
        case .quieter, .louder: return nil
        }
    }

    func run(in app: NSRunningApplication, performIfCurrent: (() -> Bool) -> Bool) -> String {
        guard app.bundleIdentifier == PlayerPreference.netease.bundleIdentifier, !app.isTerminated else {
            return "网易云音乐未运行"
        }
        guard AXIsProcessTrusted() else { return "请在 Mac 的 LyricPhase 菜单中授权音量、播放模式和点歌" }
        let root = AXUIElementCreateApplication(app.processIdentifier)
        AXUIElementSetMessagingTimeout(root, 0.4)
        let attribute = NeteaseUI.attribute, children = NeteaseUI.children, find = NeteaseUI.find
        if let expected = barTitle {
            guard let bar = NeteaseUI.bar(in: root) else { return "网易云当前没有可确认的后台播放栏" }
            let items = children(bar.group)
            let groups = items.filter { attribute($0, "AXRole") as? String == "AXGroup" }
            if self == .checkRail || self == .fineDown || self == .fineUp {
                let rails = groups.filter { item in
                    let classes = attribute(item, "AXDOMClassList") as? [String] ?? []
                    return classes.contains(where: { $0.hasPrefix("VolumnSlider_") }) &&
                        attribute(item, "AXTitle") as? String == expected
                }
                guard rails.count == 1 else { return "未找到网易云原生音量条" }
                // WebKit 直接返回的 AXWindow 代理和应用窗口不是同一对象，沿父链定位。
                var window = rails[0]
                for _ in 0..<12 {
                    if attribute(window, "AXRole") as? String == "AXWindow" { break }
                    guard let parent = attribute(window, "AXParent"), CFGetTypeID(parent) == AXUIElementGetTypeID()
                        else { return "未找到网易云音量条所在窗口" }
                    window = parent as! AXUIElement
                }
                guard attribute(window, "AXRole") as? String == "AXWindow" else { return "未找到网易云音量条所在窗口" }
                return adjustRail(rails[0], in: window, root: root, app: app, performIfCurrent: performIfCurrent)
            }
            let volume = self == .mute || self == .unmute
            let titles: Set<String> = volume ? ["volume", "mute"] : ["order", "loop", "singleloop", "shuffle"]
            let matches = (items + groups.flatMap(children)).filter {
                titles.contains(attribute($0, "AXTitle") as? String ?? "") && attribute($0, "AXRole") as? String == "AXButton"
            }
            var pid: pid_t = 0
            guard matches.count == 1, let button = matches.first,
                  AXUIElementGetPid(button, &pid) == .success, pid == app.processIdentifier,
                  attribute(button, "AXEnabled") as? Bool == true,
                  attribute(button, "AXTitle") as? String == expected else {
                return volume ? "网易云静音状态已变化或不可用" : "网易云播放模式已变化或不可用"
            }
            let sent = performIfCurrent {
                attribute(button, "AXTitle") as? String == expected &&
                    AXUIElementPerformAction(button, kAXPressAction as CFString) == .success
            }
            return sent ? "ok" : (volume ? "网易云未接受静音切换" : "网易云未接受模式切换")
        }
        guard let bar = attribute(root, "AXMenuBar"), CFGetTypeID(bar) == AXUIElementGetTypeID() else {
            return "无法读取网易云音乐菜单"
        }
        let headers = children(bar as! AXUIElement)
        let title = self == .quieter ? "降低音量" : "升高音量"
        guard let header = find(headers, "AXMenuBarItem", "控制") else { return "未找到网易云控制菜单" }
        let menus = children(header).filter { attribute($0, "AXRole") as? String == "AXMenu" }
        guard menus.count == 1, let leaf = find(children(menus[0]), "AXMenuItem", title),
              attribute(leaf, "AXEnabled") as? Bool == true else { return "网易云暂未开放音量设置" }
        var pid: pid_t = 0
        var count: CFIndex = 0
        let result = AXUIElementGetAttributeValueCount(leaf, "AXChildren" as CFString, &count)
        guard AXUIElementGetPid(leaf, &pid) == .success, pid == app.processIdentifier,
              (result == .success && count == 0) || result == .noValue || result == .attributeUnsupported,
              !headers.contains(where: { attribute($0, "AXSelected") as? Bool == true }) else {
            return "网易云菜单正在使用或不可用"
        }
        let sent = performIfCurrent { AXUIElementPerformAction(leaf, kAXPressAction as CFString) == .success }
        return sent ? "ok" : "网易云未接受设置"
    }

    // 3.0.15 的音量条每次滚动改变 3 个百分点。仅投递给已核实的网易云进程和窗口。
    // 不向系统事件流发布，不移动指针，也不发送按键或点击。遮罩挡住音量条时拒绝投递。
    private func adjustRail(_ rail: AXUIElement, in window: AXUIElement, root: AXUIElement,
                            app: NSRunningApplication, performIfCurrent: (() -> Bool) -> Bool) -> String {
        let bounds = NeteaseUI.bounds
        let pid = app.processIdentifier
        let unavailable = "网易云当前无法精细调节音量"
        var owner: pid_t = 0
        guard !app.isTerminated, AXUIElementGetPid(rail, &owner) == .success, owner == pid,
              let frame = bounds(window), let track = bounds(rail), frame.contains(track),
              track.width > track.height, track.height > 0,
              let destination = NeteaseWindow(frame: frame, pid: pid) else { return unavailable }
        let point = CGPoint(x: track.midX, y: track.midY)
        guard let event = destination.event(point, scroll: self == .fineDown ? -12 : 12) else { return unavailable }
        let sent = performIfCurrent {
            var hit: AXUIElement?
            guard !app.isTerminated, destination.matches(window), bounds(rail) == track,
                  AXUIElementCopyElementAtPosition(root, Float(point.x), Float(point.y), &hit) == .success,
                  let hit = hit, CFEqual(hit, rail) else { return false }
            if self != .checkRail {
                event.timestamp = DispatchTime.now().uptimeNanoseconds
                event.postToPid(pid)
            }
            return true
        }
        return sent ? "ok" : unavailable
    }
}
