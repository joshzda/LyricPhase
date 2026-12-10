import AppKit
import ApplicationServices

struct NeteaseControls: PlayerControls {
    private let label = "网易云音乐"
    private let transport = [
        "play": ["播放", "Play", "Resume"],
        "pause": ["暂停", "Pause"],
        "next": ["下一个", "下一首", "Next", "Next Track"],
        "previous": ["上一个", "上一首", "Previous", "Previous Track"]
    ]
    private let modes = [
        "order": "order", "loop": "repeat", "singleloop": "single", "shuffle": "shuffle",
        "heartbeat": "heart"
    ]

    func run(_ command: String, in app: NSRunningApplication, isCurrent: () -> Bool) -> String {
        guard AXIsProcessTrusted() else { return "在 Mac 菜单中点击「授权播放控制」" }
        if command.hasPrefix("seek "), let seconds = Double(command.dropFirst(5)), seconds.isFinite, seconds >= 0 {
            return seekMusic(to: seconds, app: app, label: label)
        }
        let element = AXUIElementCreateApplication(app.processIdentifier)
        AXUIElementSetMessagingTimeout(element, 0.7)
        if let labels = transport[command] { return pressTransport(command, labels: labels, in: element) }
        guard let bar = playbackBar(in: element) else { return "请在 Mac 上保留网易云音乐主窗口" }
        if command == "bar-state" { return barState(in: bar) }
        if command == "mode" || command == "mode-next" {
            return playbackMode(in: bar, advance: command == "mode-next")
        }
        if command == "volume" || command.hasPrefix("volume ") {
            return volume(command, in: bar, application: element)
        }
        if command.hasPrefix("queue-row ") {
            return playQueueRow(String(command.dropFirst(10)), bar: bar, application: element, isCurrent: isCurrent)
        }
        return "网易云音乐未提供对应操作"
    }

    private func pressTransport(_ command: String, labels: [String], in element: AXUIElement) -> String {
        let items = menuItems(in: element)
        if let item = items.first(where: { labels.contains(title($0)) }) {
            return press(item) ? "ok" : "网易云音乐未执行该操作"
        }
        if let opposite = ["play": "pause", "pause": "play"][command], let names = transport[opposite],
           items.contains(where: { names.contains(title($0)) }) { return "ok" }
        return "当前版本的网易云音乐未提供对应菜单"
    }

    private func menuItems(in element: AXUIElement) -> [AXUIElement] {
        guard let raw = attribute(element, "AXMenuBar"),
              let menu = children(raw as! AXUIElement).first(where: { ["控制", "Controls"].contains(title($0)) })
        else { return [] }
        return children(menu).flatMap(children)
    }

    private func playbackBar(in element: AXUIElement) -> AXUIElement? {
        let windows = attribute(element, "AXWindows") as? [AXUIElement] ?? []
        return find(among: windows, depth: 9) { node in
            hasClass(node, prefix: "should-hide-under-vinyl-mode") && children(node).contains {
                attribute($0, "AXDOMIdentifier") as? String == "btn_pc_minibar_play"
            }
        }
    }

    private func playbackMode(in bar: AXUIElement, advance: Bool) -> String {
        func current() -> (AXUIElement, String)? {
            guard let button = find(among: children(bar), depth: 1, matching: { modes[title($0)] != nil }),
                  let mode = modes[title(button)] else { return nil }
            return (button, mode)
        }
        guard let (button, mode) = current() else { return "无法读取网易云音乐当前播放模式" }
        if !advance { return mode }
        guard press(button) else { return "网易云音乐未切换播放模式" }
        return wait(upTo: 0.8) {
            guard let updated = current()?.1, updated != mode else { return nil }
            return updated
        } ?? "网易云音乐未确认播放模式"
    }

    private func barState(in bar: AXUIElement) -> String {
        let controls = children(bar)
        guard let button = controls.first(where: { attribute($0, "AXDOMIdentifier") as? String == "btn_pc_minibar_play" }),
              ["play", "pause"].contains(title(button)),
              let metadata = find(among: controls, depth: 1, matching: { hasExactClass($0, "marquee-item") }),
              let first = children(metadata).first, role(first) == "AXStaticText",
              let name = attribute(first, "AXValue") as? String, !name.isEmpty
        else { return "{}" }
        let times = controls.filter { role($0) == "AXStaticText" }.compactMap(clockValue)
        guard times.count == 2, times[1] > 0 else { return "{}" }
        let artists = children(metadata).filter { role($0) == "AXLink" }.map(title)
        let snapshot: [String: Any] = [
            "title": name, "artist": artists.joined(separator: " / "), "playing": title(button) == "pause",
            "elapsedTime": times[0], "elapsedTimeNow": times[0], "duration": times[1],
            "supportedCommands": [["id": 24, "enabled": true]]
        ]
        guard let data = try? JSONSerialization.data(withJSONObject: snapshot) else { return "{}" }
        return String(decoding: data, as: UTF8.self)
    }

    private func volume(_ command: String, in bar: AXUIElement, application: AXUIElement) -> String {
        guard let container = children(bar).first(where: { hasClass($0, prefix: "VolumnSlider_") })
        else { return "无法读取网易云音乐音量滑块" }
        let slider = find(among: [container], depth: 5) { role($0) == "AXSlider" }
        func level() -> Int? {
            if let slider = slider, let value = attribute(slider, "AXValue") as? NSNumber,
               let maximum = attribute(slider, "AXMaxValue") as? NSNumber, maximum.doubleValue > 0,
               (0...maximum.doubleValue).contains(value.doubleValue) {
                return Int((value.doubleValue * 100 / maximum.doubleValue).rounded())
            }
            // 鼠标离开时客户端隐藏滑块手柄，填充条仍实时反映应用音量。
            guard let rail = frame(container), rail.width > 0,
                  let fill = children(container).first(where: { hasExactClass($0, "track") }),
                  let filled = frame(fill), (0...rail.width).contains(filled.width)
            else { return nil }
            return Int((100 * filled.width / rail.width).rounded())
        }
        guard var value = level() else { return "无法读取网易云音乐音量" }
        if command == "volume" { return String(value) }
        guard let desired = Int(command.dropFirst(7)), (0...100).contains(desired) else { return "音量无效" }
        if value == desired { return String(value) }
        let increment = desired > value
        let candidates = increment ? ["升高音量", "Increase Volume"] : ["降低音量", "Decrease Volume"]
        let menu = slider == nil ? menuItems(in: application).first(where: { candidates.contains(title($0)) }) : nil
        var step = slider == nil ? 5 : 1
        let deadline = ProcessInfo.processInfo.systemUptime + 4.5
        while increment ? desired > value : desired < value {
            let distance = abs(desired - value)
            if distance * 2 < min(step, increment ? 100 - value : value) { break }
            guard ProcessInfo.processInfo.systemUptime < deadline else { return "网易云音乐音量调整超时" }
            let sent: Bool
            if let slider = slider {
                let action = increment ? "AXIncrement" : "AXDecrement"
                sent = AXUIElementPerformAction(slider, action as CFString) == .success
            } else {
                sent = menu.map(press) ?? false
            }
            guard sent, let changed = wait(upTo: 0.45, interval: 0.012, for: {
                guard let updated = level(), increment ? updated > value : updated < value else { return nil as Int? }
                return updated
            }) else { return "网易云音乐未确认音量调整" }
            step = abs(changed - value)
            value = changed
        }
        return String(value)
    }

    private struct QueueSong: Decodable {
        let title: String
        let artist: String
        let duration: Int

        func matches(_ other: QueueSong) -> Bool {
            return title == other.title && (artist.isEmpty || other.artist.isEmpty || artist == other.artist)
                && (duration == 0 || other.duration == 0 || abs(duration - other.duration) <= 1)
        }
    }

    private struct QueueRequest: Decodable {
        let index: Int
        let songs: [QueueSong?]
    }

    private func playQueueRow(_ payload: String, bar: AXUIElement, application: AXUIElement,
                              isCurrent: () -> Bool) -> String {
        guard let request = try? JSONDecoder().decode(QueueRequest.self, from: Data(payload.utf8)),
              request.songs.indices.contains(request.index), request.songs[request.index] != nil
        else { return "网易云音乐队列行无效" }
        let paneMissing = "请在 Mac 上保留网易云音乐主窗口与播放列表"
        guard let webArea = ancestor(of: bar, matching: { role($0) == "AXWebArea" }),
              let window = ancestor(of: webArea, matching: { role($0) == "AXWindow" }),
              let listButton = children(bar).first(where: { title($0) == "playlist" })
        else { return paneMissing }
        func queuePane() -> AXUIElement? {
            return find(among: children(webArea), depth: 5) { pane in
                hasClass(pane, prefix: "cmd-sidesheet-inner") && children(pane).contains {
                    children($0).contains { attribute($0, "AXValue") as? String == "播放列表" }
                }
            }
        }
        let alreadyOpen = queuePane() != nil
        guard alreadyOpen || press(listButton) else { return paneMissing }
        defer { if !alreadyOpen, queuePane() != nil { _ = press(listButton) } }
        guard wait(upTo: 0.7, for: queuePane) != nil else { return paneMissing }

        // WebKit 在常规辅助功能树里省略了虚拟列表的行，命中可见行后可读取同一容器的其余行。
        func hitRow(at point: CGPoint) -> AXUIElement? {
            var hit: AXUIElement?
            guard AXUIElementCopyElementAtPosition(application, Float(point.x), Float(point.y), &hit) == .success,
                  let hit = hit else { return nil }
            return ancestor(of: hit, matching: { hasExactClass($0, "tr") })
        }
        func realizedRows() -> [AXUIElement] {
            guard let pane = queuePane(), let viewport = frame(pane),
                  viewport.width > 80, viewport.height > 100 else { return [] }
            let x = viewport.minX + 34
            for y in stride(from: viewport.minY + 72, to: viewport.maxY, by: 36) {
                guard let row = hitRow(at: CGPoint(x: x, y: y)), let container = parent(row),
                      hasClass(container, prefix: "ReactVirtualized__Grid__innerScrollContainer")
                else { continue }
                return children(container).filter { hasExactClass($0, "tr") }
            }
            return []
        }

        let deadline = ProcessInfo.processInfo.systemUptime + 4
        var previousStart: Int?
        var previousAnchor: CGPoint?
        while ProcessInfo.processInfo.systemUptime < deadline {
            guard let rows = wait(upTo: 0.45, for: {
                let rows = realizedRows()
                return rows.isEmpty ? nil : rows
            }) else { return "无法读取网易云音乐队列行" }
            let observed = rows.map(queueSong)
            guard rows.count <= request.songs.count else { return "无法读取网易云音乐队列行" }
            // 客户端会给部分标题附加译名。允许附近个别行显示有差异，所选行仍须单独核对。
            var bestScore = min(3, observed.count) - 1
            var bestStart: Int?
            for start in 0...(request.songs.count - rows.count) {
                let score = observed.enumerated().reduce(0) { count, entry in
                    let (offset, actual) = entry
                    guard let actual = actual, let expected = request.songs[start + offset],
                          actual.matches(expected) else { return count }
                    return count + 1
                }
                if score > bestScore {
                    bestStart = start
                    bestScore = score
                } else if score == bestScore {
                    bestStart = nil
                }
            }
            guard let start = bestStart else { return "网易云音乐队列已变更或曲目无法区分" }
            let localIndex = request.index - start
            guard let pane = queuePane(), let viewport = frame(pane) else { return paneMissing }
            var scrollDown = localIndex > 0
            if rows.indices.contains(localIndex) {
                let row = rows[localIndex]
                guard let actual = observed[localIndex], let expected = request.songs[request.index], actual.matches(expected)
                else { return "网易云音乐队列行与 iPad 显示不一致" }
                guard let bounds = frame(row) else { return "无法在网易云音乐窗口中定位队列行" }
                let point = CGPoint(x: viewport.minX + 8, y: bounds.midY)
                if viewport.contains(point), let visible = hitRow(at: point), CFEqual(visible, row) {
                    guard isCurrent() else { return "Mac 上的播放器已切换，请重试" }
                    return postPointer(.doubleClick, at: point, in: window) ? "ok" : "无法将点歌指令交给网易云音乐窗口"
                }
                scrollDown = point.y > viewport.midY
            }
            let anchor = frame(rows[0])?.origin
            guard start != previousStart || anchor != previousAnchor else { break }
            previousStart = start
            previousAnchor = anchor
            guard isCurrent() else { return "Mac 上的播放器已切换，请重试" }
            let point = CGPoint(x: viewport.minX + 40, y: viewport.midY)
            let skipped = max(0, -localIndex, localIndex - rows.count + 1)
            let estimated = CGFloat(skipped) * (frame(rows[0])?.height ?? 0) * 0.55
            let distance = Int32(max(viewport.height * 0.6, min(estimated, 1800)))
            // 定向滚轮让 WebKit 正常结束滚动，并刷新虚拟列表的可点击行。
            guard postPointer(.scroll(scrollDown ? -distance : distance), at: point, in: window) else { break }
            Thread.sleep(forTimeInterval: 0.24)
        }
        return "网易云音乐未定位到选中的队列行"
    }

    private enum PointerAction {
        case doubleClick
        case scroll(Int32)
    }

    private func postPointer(_ action: PointerAction, at point: CGPoint, in window: AXUIElement) -> Bool {
        var pid: pid_t = 0
        guard AXUIElementGetPid(window, &pid) == .success, pid > 0, let bounds = frame(window), bounds.contains(point),
              let windows = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID)
                as? [[String: Any]] else { return false }
        let windowNumbers = windows.compactMap { entry -> Int64? in
            guard entry[kCGWindowOwnerPID as String] as? pid_t == pid,
                  entry[kCGWindowLayer as String] as? Int == 0,
                  let dimensions = entry[kCGWindowBounds as String] as? NSDictionary,
                  let rect = CGRect(dictionaryRepresentation: dimensions), rect == bounds
            else { return nil }
            return entry[kCGWindowNumber as String] as? Int64
        }
        guard windowNumbers.count == 1, let number = windowNumbers.first else { return false }

        // 窗口编号和窗口内坐标用于后台命中，点击组和计数用于触发客户端的双击处理。
        // https://github.com/NSExceptional/winctl#the-oop-click-recipe-and-its-one-caveat
        typealias SetField = @convention(c) (CGEvent, UInt32, Int64) -> Void
        typealias SetWindowPoint = @convention(c) (CGEvent, Double, Double) -> Void
        guard let currentProcess = dlopen(nil, RTLD_LAZY),
              let windowPoint = dlsym(currentProcess, "CGEventSetWindowLocation"),
              let fieldSetter = dlsym(currentProcess, "SLEventSetIntegerValueField") else { return false }
        defer { dlclose(currentProcess) }
        let setField = unsafeBitCast(fieldSetter, to: SetField.self)
        let setWindowPoint = unsafeBitCast(windowPoint, to: SetWindowPoint.self)
        let group = Int64.random(in: 1...Int64(Int32.max))
        let source = CGEventSource(stateID: .hidSystemState)
        func post(_ event: CGEvent, clickCount: Int64) {
            setField(event, 51, number)
            setField(event, 58, group)
            setWindowPoint(event, point.x - bounds.minX, point.y - bounds.minY)
            event.flags = []
            event.setIntegerValueField(.mouseEventSubtype, value: 3)
            event.setIntegerValueField(.eventTargetUnixProcessID, value: Int64(pid))
            event.setIntegerValueField(.mouseEventWindowUnderMousePointer, value: number)
            event.setIntegerValueField(.mouseEventWindowUnderMousePointerThatCanHandleThisEvent, value: number)
            event.setIntegerValueField(.mouseEventClickState, value: clickCount)
            event.timestamp = DispatchTime.now().uptimeNanoseconds
            event.postToPid(pid)
        }
        switch action {
        case let .scroll(distance):
            guard let event = CGEvent(scrollWheelEvent2Source: source, units: .pixel, wheelCount: 1,
                                      wheel1: distance, wheel2: 0, wheel3: 0) else { return false }
            event.location = point
            event.setIntegerValueField(.scrollWheelEventIsContinuous, value: 1)
            post(event, clickCount: 0)
        case .doubleClick:
            let events: [(CGEventType, Int64, TimeInterval)] = [
                (.mouseMoved, 0, 0.022), (.leftMouseDown, 1, 0.028), (.leftMouseUp, 1, 0.080),
                (.leftMouseDown, 2, 0.028), (.leftMouseUp, 2, 0.070)
            ]
            let clicks = events.compactMap { kind, count, interval -> (CGEvent, Int64, TimeInterval)? in
                guard let event = CGEvent(mouseEventSource: source, mouseType: kind, mouseCursorPosition: point, mouseButton: .left)
                else { return nil }
                return (event, count, interval)
            }
            guard clicks.count == events.count else { return false }
            for (click, count, interval) in clicks {
                post(click, clickCount: count)
                Thread.sleep(forTimeInterval: interval)
            }
        }
        return true
    }

    private func queueSong(_ row: AXUIElement) -> QueueSong? {
        let cells = children(row)
        guard let heading = cells.first(where: { hasExactClass($0, "title") }) else { return nil }
        let name = children(heading).first.flatMap { attribute($0, "AXValue") as? String } ?? title(heading)
        guard !name.isEmpty else { return nil }
        let artist = cells.first(where: { hasExactClass($0, "artists") }).map {
            children($0).filter { role($0) == "AXLink" }.map(title).joined(separator: " / ")
        } ?? ""
        let duration = cells.first(where: { hasExactClass($0, "playing-list-item-duration") })
            .flatMap { children($0).first }.flatMap(clockValue) ?? 0
        return QueueSong(title: name, artist: artist, duration: duration)
    }

}

private func title(_ element: AXUIElement) -> String {
    return attribute(element, "AXTitle") as? String ?? ""
}

private func role(_ element: AXUIElement) -> String {
    return attribute(element, "AXRole") as? String ?? ""
}

private func clockValue(_ element: AXUIElement) -> Int? {
    let text = attribute(element, "AXValue") as? String ?? ""
    let fields = text.split(separator: ":")
    guard (2...3).contains(fields.count), fields.allSatisfy({ (1...3).contains($0.count) }),
          fields.compactMap({ Int($0) }).count == fields.count else { return nil }
    return fields.compactMap { Int($0) }.reduce(0) { $0 * 60 + $1 }
}

private func hasExactClass(_ element: AXUIElement, _ name: String) -> Bool {
    return (attribute(element, "AXDOMClassList") as? [String] ?? []).contains(name)
}

private func parent(_ element: AXUIElement) -> AXUIElement? {
    guard let value = attribute(element, "AXParent"), CFGetTypeID(value) == AXUIElementGetTypeID() else { return nil }
    return (value as! AXUIElement)
}

private func ancestor(of element: AXUIElement, matching predicate: (AXUIElement) -> Bool) -> AXUIElement? {
    var current: AXUIElement? = element
    for _ in 0..<14 {
        guard let node = current else { break }
        if predicate(node) { return node }
        current = parent(node)
    }
    return nil
}

private func frame(_ element: AXUIElement) -> CGRect? {
    guard let position = attribute(element, "AXPosition"), CFGetTypeID(position) == AXValueGetTypeID(),
          let size = attribute(element, "AXSize"), CFGetTypeID(size) == AXValueGetTypeID() else { return nil }
    var point = CGPoint.zero
    var dimensions = CGSize.zero
    guard AXValueGetValue(position as! AXValue, .cgPoint, &point),
          AXValueGetValue(size as! AXValue, .cgSize, &dimensions) else { return nil }
    return CGRect(origin: point, size: dimensions)
}

private func hasClass(_ element: AXUIElement, prefix: String) -> Bool {
    let names = attribute(element, "AXDOMClassList") as? [String] ?? []
    return names.contains { $0.hasPrefix(prefix) }
}

private func press(_ element: AXUIElement) -> Bool {
    return AXUIElementPerformAction(element, "AXPress" as CFString) == .success
}

private func find(among roots: [AXUIElement], depth: Int, matching predicate: (AXUIElement) -> Bool) -> AXUIElement? {
    var level = roots
    for _ in 0...depth {
        if let found = level.first(where: predicate) { return found }
        if level.isEmpty { break }
        level = level.flatMap(children)
    }
    return nil
}

private func wait<T>(upTo seconds: TimeInterval, interval: TimeInterval = 0.035, for read: () -> T?) -> T? {
    let deadline = ProcessInfo.processInfo.systemUptime + seconds
    repeat {
        if let value = read() { return value }
        Thread.sleep(forTimeInterval: interval)
    } while ProcessInfo.processInfo.systemUptime < deadline
    return nil
}
