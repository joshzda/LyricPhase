import AppKit
import ApplicationServices
import CryptoKit

// 同名歌曲很常见。只认网易云实际显示的完整标题和向下取整的秒数。
// 标题带译名时，括号中的内容也必须和当前队列中的译名一致。
struct NeteaseRowIndex {
    struct Track {
        let id: String
        let title: String
        let seconds: Int
        let translations: [String]
    }
    struct Label: Hashable {
        let title: String
        let seconds: Int
    }
    private let positions: [Label: Int]

    init(_ tracks: [Track]) {
        let ids = Dictionary(grouping: tracks.indices, by: { tracks[$0].id })
        var found = [Label: Int]()
        for (i, track) in tracks.enumerated() {
            var titles: Set<String> = [track.title]
            for translation in track.translations where !translation.isEmpty {
                titles.insert(track.title + "（" + translation + "）")
            }
            for title in titles {
                let label = Label(title: title, seconds: track.seconds)
                // 冲突标记也参与后续匹配，防止第三条重复项重新变得可点。
                found[label] = found[label] == nil && ids[track.id]?.count == 1 ? i : -1
            }
        }
        positions = found.filter { $0.value >= 0 }
    }

    subscript(label: Label) -> Int? { positions[label] }
}

// 在原生队列里按标题、译名、时长核对真实行。只投递到已匹配的窗口，
// 不使用可能重建曲序的外链，也不移动系统指针或修改窗口的前后台状态。
struct NeteaseQueue {
    private typealias AX = AXUIElement
    private let app: NSRunningApplication
    private let root: AX
    private let window: AX
    private let area: AX
    private let button: AX
    private let destination: NeteaseWindow
    private let foreground: NSRunningApplication

    private func has(_ item: AX, _ name: String) -> Bool {
        (NeteaseUI.attribute(item, "AXDOMClassList") as? [String])?.contains(name) == true
    }

    init?(_ app: NSRunningApplication) {
        guard AXIsProcessTrusted(), !app.isTerminated, !app.isHidden,
              app.bundleIdentifier == PlayerPreference.netease.bundleIdentifier,
              let front = NSWorkspace.shared.frontmostApplication else { return nil }
        let root = AXUIElementCreateApplication(app.processIdentifier)
        AXUIElementSetMessagingTimeout(root, 0.25)
        guard let windows = NeteaseUI.attribute(root, "AXWindows") as? [AX], windows.count == 1,
              let window = windows.first, let bounds = NeteaseUI.bounds(window),
              let destination = NeteaseWindow(frame: bounds, pid: app.processIdentifier),
              let bar = NeteaseUI.bar(in: root),
              let button = NeteaseUI.find(NeteaseUI.children(bar.group), "AXPopUpButton", "playlist") else { return nil }
        self.app = app
        self.foreground = front
        self.root = root
        self.window = window
        self.destination = destination
        self.area = bar.area
        self.button = button
    }

    private func unchanged() -> Bool {
        !app.isTerminated && !app.isHidden && NSWorkspace.shared.frontmostApplication == foreground &&
            NSEvent.pressedMouseButtons == 0 && destination.matches(window)
    }

    private func hit(_ point: CGPoint) -> AX? {
        var item: AX?
        guard destination.frame.contains(point),
              AXUIElementCopyElementAtPosition(root, Float(point.x), Float(point.y), &item) == .success,
              let node = item else { return nil }
        var pid: pid_t = 0
        return AXUIElementGetPid(node, &pid) == .success && pid == app.processIdentifier ? node : nil
    }

    private func panel() -> AX? {
        var level = [area]
        for _ in 0..<4 {
            level = level.flatMap(NeteaseUI.children)
            if level.count > 128 { return nil }
            let panels = level.filter { has($0, "cmd-sidesheet-inner") }
            if panels.isEmpty { continue }
            guard panels.count == 1, let panel = panels.first, NeteaseUI.children(panel).contains(where: { group in
                NeteaseUI.children(group).contains { NeteaseUI.attribute($0, "AXValue") as? String == "播放列表" }
            }) else { return nil }
            return panel
        }
        return nil
    }

    private func viewport(_ panel: AX) -> CGRect? {
        guard let classes = NeteaseUI.attribute(panel, "AXDOMClassList") as? [String],
              !classes.contains(where: { $0.contains("animation-content") }),
              let rect = NeteaseUI.bounds(panel), destination.frame.contains(rect), rect.height > 120, rect.width > 120 else { return nil }
        return rect
    }

    private typealias Track = NeteaseRowIndex.Track
    private static func tracks(_ expected: String) -> [Track]? {
        let url = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(
            "Library/Containers/com.netease.163music/Data/Documents/storage/file_storage/webdata/file/playingList")
        guard let raw = try? Data(contentsOf: url), raw.count <= 33554432,
              let archive = try? PropertyListSerialization.propertyList(from: raw, format: nil) as? [String: Any],
              let objects = archive["$objects"] as? [Any], objects.count > 1, let json = objects[1] as? String,
              let data = try? JSONSerialization.jsonObject(with: Data(json.utf8)) as? [String: Any],
              let rows = data["list"] as? [[String: Any]], !rows.isEmpty, rows.count <= 10000,
              rows.allSatisfy({ $0["displayOrder"] is Int }),
              Set(rows.compactMap { $0["displayOrder"] as? Int }) == Set(rows.indices) else { return nil }
        let tracks: [Track] = rows.sorted { ($0["displayOrder"] as! Int) < ($1["displayOrder"] as! Int) }.compactMap {
            guard let song = $0["track"] as? [String: Any], let title = song["name"] as? String, !title.isEmpty,
                  let ms = song["duration"] as? NSNumber, (1...86400000).contains(ms.doubleValue),
                  let value = song["id"], let id = Int64(String(describing: value)), id > 0,
                  $0["resourceType"] as? String == "track",
                  let resourceID = $0["resourceId"], let trackID = $0["trackId"],
                  String(describing: resourceID) == String(id),
                  String(describing: trackID) == String(id) else { return nil }
            return Track(id: String(id), title: title, seconds: Int(ms.doubleValue / 1000),
                         translations: song["transNames"] as? [String] ?? [])
        }
        guard tracks.count == rows.count else { return nil }
        let sequence = tracks.map(\.id).joined(separator: ",")
        let hash = SHA256.hash(data: Data(sequence.utf8)).map { String(format: "%02x", $0) }.joined()
        return hash == expected ? tracks : nil
    }

    private func identity(_ row: AX) -> NeteaseRowIndex.Label? {
        let nodes = NeteaseUI.children(row)
        guard let label = nodes.first(where: { has($0, "title") }),
              let time = nodes.first(where: { has($0, "playing-list-item-duration") }) else { return nil }
        func text(_ item: AX) -> String {
            NeteaseUI.children(item).compactMap { NeteaseUI.attribute($0, "AXValue") as? String }.joined()
        }
        let name = text(label)
        let parts = text(time).split(separator: ":")
        guard !name.isEmpty, parts.count == 2, let minutes = Int(parts[0]), let seconds = Int(parts[1]),
              (0...1440).contains(minutes), (0..<60).contains(seconds) else { return nil }
        return NeteaseRowIndex.Label(title: name, seconds: minutes * 60 + seconds)
    }

    private struct Row {
        let index: Int
        let element: AX
        let rect: CGRect
        var point: CGPoint { CGPoint(x: rect.minX + 10, y: rect.midY) }
    }

    private func rows(in view: CGRect, index: NeteaseRowIndex) -> [Row] {
        var found = [Row]()
        var y = view.minY + 12
        for _ in 0..<80 {
            if y >= view.maxY { break }
            let point = CGPoint(x: view.minX + 10, y: y)
            y += 24
            guard let row = hit(point), has(row, "tr"), let rect = NeteaseUI.bounds(row),
                  rect.height >= 24, rect.contains(point), abs(rect.minX - view.minX) < 1 else { continue }
            y = max(y, rect.maxY + 2)
            guard let label = identity(row), let i = index[label] else { continue }
            let match = Row(index: i, element: row, rect: rect)
            guard view.contains(match.point), let middle = hit(match.point), CFEqual(middle, row) else { continue }
            if let last = found.last, i <= last.index { return [] }
            found.append(match)
        }
        return found
    }

    private func check(_ row: Row, index: NeteaseRowIndex) -> Bool {
        guard unchanged(), let now = hit(row.point), CFEqual(now, row.element),
              NeteaseUI.bounds(now) == row.rect, let label = identity(now) else { return false }
        return index[label] == row.index
    }

    private func click(_ row: Row, index: NeteaseRowIndex, performIfCurrent: (() -> Bool) -> Bool) -> String {
        guard let group = CGEventField(rawValue: 58) else { return "unavailable" }
        let sequence = Int64.random(in: 1...Int64(Int32.max))
        var events = [CGEvent]()
        for count: Int64 in [1, 2] {
            for kind: CGEventType in [.leftMouseDown, .leftMouseUp] {
                guard let event = destination.event(row.point, kind: kind) else { return "unavailable" }
                event.setIntegerValueField(group, value: sequence)
                event.setIntegerValueField(.mouseEventClickState, value: count)
                events.append(event)
            }
        }
        let sent = performIfCurrent {
            for (i, event) in events.enumerated() {
                if i % 2 == 0 && !check(row, index: index) { return false }
                event.timestamp = DispatchTime.now().uptimeNanoseconds
                event.postToPid(app.processIdentifier)
                if i < 3 { Thread.sleep(forTimeInterval: i == 1 ? 0.055 : 0.023) }
            }
            return true
        }
        // 一旦开始点按就没有安全的第二次投递。
        return sent ? "ok" : "网易云列表位置已变化，已停止点歌"
    }

    func run(_ command: String, performIfCurrent: (() -> Bool) -> Bool) -> String {
        let fields = command.split(separator: " ")
        guard fields.count == 2 || fields.count == 3, fields[1].count == 64,
              let tracks = Self.tracks(String(fields[1])) else { return "网易云队列已变化，请重新选歌" }
        let index = NeteaseRowIndex(tracks)
        if fields[0] == "rows", fields.count == 2 {
            guard let pane = panel(), let view = viewport(pane) else { return "unavailable" }
            let visible = rows(in: view, index: index)
            guard unchanged() else { return "unavailable" }
            return "rows " + visible.map { String($0.index) }.joined(separator: ",")
        }
        guard fields[0] == "direct", fields.count == 3, let goal = Int(fields[2]), tracks.indices.contains(goal) else {
            return "网易云点歌请求无效"
        }
        let initial = panel()
        if initial == nil {
            guard let rect = NeteaseUI.bounds(button), let actual = hit(CGPoint(x: rect.midX, y: rect.midY)),
                  CFEqual(actual, button), performIfCurrent({
                      unchanged() && AXUIElementPerformAction(button, kAXPressAction as CFString) == .success
                  }) else { return "unavailable" }
        }
        // 只收起本次操作临时打开的侧栏，不碰原有面板和窗口。
        defer {
            if initial == nil, let pane = panel(), let parent = NeteaseUI.attribute(pane, "AXParent"),
               CFGetTypeID(parent) == AXUIElementGetTypeID(), has(parent as! AX, "cmd-sidesheet"),
               !has(pane, "cmd-sidesheet-animation-content_hide_right") {
                _ = performIfCurrent {
                    unchanged() && AXUIElementPerformAction(parent as! AX, kAXPressAction as CFString) == .success
                }
            }
        }
        // 完全遮挡时 WebKit 可能不绘制。未发出点按时才返回 unavailable。
        let start = ProcessInfo.processInfo.systemUptime
        var previous: (Int, CGFloat)?
        for _ in 0..<20 {
            guard unchanged(), ProcessInfo.processInfo.systemUptime - start < 2.5 else { break }
            guard let pane = panel(), let view = viewport(pane) else {
                if ProcessInfo.processInfo.systemUptime - start > 0.5 { break }
                Thread.sleep(forTimeInterval: 0.035)
                continue
            }
            let found = rows(in: view, index: index)
            if found.isEmpty && ProcessInfo.processInfo.systemUptime - start < 0.85 {
                Thread.sleep(forTimeInterval: 0.045)
                continue
            }
            if let row = found.first(where: { $0.index == goal }) {
                guard Self.tracks(String(fields[1])) != nil else { return "网易云队列已变化，请重新选歌" }
                return click(row, index: index, performIfCurrent: performIfCurrent)
            }
            guard let anchor = found.dropFirst(found.count / 2).first,
                  previous?.0 != anchor.index || previous?.1 != anchor.rect.midY,
                  let first = found.first, let last = found.last, goal < first.index || goal > last.index else { break }
            let delta = Int32(max(-100000, min(100000, CGFloat(anchor.index - goal) * anchor.rect.height)))
            guard let event = destination.event(anchor.point, scroll: delta), performIfCurrent({
                guard check(anchor, index: index) else { return false }
                event.timestamp = DispatchTime.now().uptimeNanoseconds
                event.postToPid(app.processIdentifier)
                return true
            }) else { break }
            previous = (anchor.index, anchor.rect.midY)
            Thread.sleep(forTimeInterval: 0.22)
        }
        return "unavailable"
    }
}
